"""Tencent WSA SearchPro, with durable per-report paid request receipts."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.redis import get_redis
from app.services.paid_search import PaidSearchBlocked, PaidSearchService, build_request_hash
from app.services.safe_http import safe_article_url
from app.services.topic_search_runtime import SearchRuntime, SourceFailure, retry_after_seconds
from app.services.topic_sources import plain_text

SEARCH_URL = "https://api.wsa.cloud.tencent.com/SearchPro"
PROVIDER = "tencent"
MESSAGES = {
    "missing_key": "腾讯搜索未配置，请填写后端完整的服务 API KEY 后重试",
    "budget_zero": "腾讯搜索新增调用已关闭",
    "daily_budget": "今日腾讯搜索调用已达到系统设置的上限",
    "report_limit": "本次调研已达到腾讯搜索调用上限，使用已取得资料继续",
    "credentials": "腾讯搜索认证失败，请检查服务 API KEY 是否正确或已被删除",
    "service_unavailable": "腾讯搜索服务未开通或当前套餐不支持请求参数",
    "provider_limit": "腾讯搜索账户额度不足或服务受限，请检查控制台",
    "provider_cooldown": "腾讯搜索暂时限流，冷却结束后的新请求将再次尝试",
    "cooldown_unavailable": "共享检索调度不可用，已暂停新增腾讯请求",
    "capacity": "本次检索时间或并发等待预算已用完，使用已取得资料继续",
    "unknown": "腾讯搜索响应未确认，为避免重复扣费未自动重发",
    "in_flight": "腾讯搜索请求正在执行，未重复发出",
    "failed": "该腾讯搜索请求曾失败，未重复发出",
    "expired": "该腾讯搜索回执已过期，未自动重复付费检索",
    "generation_mismatch": "调研已重试或终止，旧检索任务已停止",
}


def configured(settings: Settings) -> bool:
    value = settings.topic_tencent_api_key.get_secret_value().strip()
    return bool(
        value.startswith("sk-")
        and not any(
            marker in value.lower()
            for marker in ("your_", "your-", "replace_", "填入", "占位", "<", "*", "…", "...")
        )
    )


def diagnostic(reason: str) -> str:
    return MESSAGES.get(reason, "腾讯搜索请求暂不可用，使用其他有效资料继续")


def request_parameters(query: str, kind: str) -> dict[str, Any]:
    body: dict[str, Any] = {"Query": query, "Mode": 0}
    if kind == "news":
        body["Industry"] = "news"
    elif kind == "academic":
        body["Industry"] = "acad"
    return body


class TencentSearchError(Exception):
    """Safe error metadata; provider messages can echo credentials."""

    def __init__(self, code: str, request_id: str = "", retry_after: int = 0):
        self.code = code
        self.request_id = request_id
        self.retry_after = retry_after
        super().__init__(code)


def api_key_search(
    settings: Settings,
    body: dict[str, Any],
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    if not configured(settings):
        raise PaidSearchBlocked("missing_key")
    api_key = settings.topic_tencent_api_key.get_secret_value().strip()
    deadline = time.monotonic() + settings.topic_tencent_timeout_seconds
    with (
        httpx.Client(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=settings.topic_tencent_timeout_seconds,
        ) as client,
        client.stream(
            "POST",
            SEARCH_URL,
            json=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json; charset=utf-8",
            },
        ) as response,
    ):
        data = bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > 2 * 1024 * 1024 or time.monotonic() > deadline:
                raise ValueError("response exceeds size or time budget")
        delay = retry_after_seconds(response.headers.get("Retry-After"))
        try:
            envelope = json.loads(data)
        except ValueError:
            envelope = None
        payload = envelope.get("Response") if isinstance(envelope, dict) else None
        if payload is None and isinstance(envelope, dict) and "Error" in envelope:
            payload = envelope
        request_id = str(payload.get("RequestId") or "")[:128] if isinstance(payload, dict) else ""
        status_codes = {
            401: "UnauthorizedOperation",
            403: "UnauthorizedOperation",
            404: "ResourceNotFound",
            429: "RequestLimitExceeded",
        }
        if response.status_code in status_codes:
            raise TencentSearchError(status_codes[response.status_code], request_id, delay)
        if response.status_code != 200:
            raise TencentSearchError("ServerNetworkError", retry_after=delay)
        if not isinstance(payload, dict):
            raise ValueError("invalid response envelope")
        error = payload.get("Error")
        if error:
            code = (
                str(error.get("Code") or "provider_error")
                if isinstance(error, dict)
                else "provider_error"
            )
            raise TencentSearchError(code, str(payload.get("RequestId") or "")[:128], delay)
        return payload


def parse_response(payload: dict[str, Any]) -> dict[str, Any]:
    pages = payload.get("Pages")
    if not isinstance(pages, list):
        raise ValueError("invalid Tencent response")
    results: list[dict[str, Any]] = []
    partial = False
    for raw in pages[:50]:
        try:
            item = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(item, dict):
                raise ValueError("invalid page")
            url = safe_article_url(str(item.get("url") or ""))
            title = plain_text(str(item.get("title") or ""))[:500]
            if not url or not title:
                raise ValueError("invalid page")
            results.append(
                {
                    "title": title,
                    "url": url,
                    "content": plain_text(str(item.get("content") or item.get("passage") or ""))[
                        :6000
                    ],
                    "published_at": str(item.get("date") or "")[:100] or None,
                    "publisher": str(item.get("site") or "")[:200],
                }
            )
        except (ValueError, TypeError):
            partial = True
    return {
        "results": results,
        "partial": partial,
        "request_id": str(payload.get("RequestId") or "")[:128],
        "version": str(payload.get("Version") or "")[:32],
    }


class TencentSearchService(PaidSearchService):
    provider = PROVIDER

    @property
    def daily_limit(self) -> int:
        return self._settings.topic_tencent_daily_calls

    @property
    def report_limit(self) -> int:
        return self._settings.topic_tencent_max_searches

    def search(
        self,
        *,
        report_id: str | None = None,
        scope_id: str | None = None,
        scope_kind: str = "topic_report",
        generation: int,
        query: str,
        topic: str,
        kind: str,
        runtime: SearchRuntime,
    ) -> dict[str, Any]:
        if not configured(self._settings):
            raise PaidSearchBlocked("missing_key")
        scope_key = scope_id or report_id
        if not scope_key:
            raise PaidSearchBlocked("invalid_scope")
        try:
            self._redis = self._redis or get_redis()
            if self._redis.get("paid-search:tencent:cooldown"):
                raise PaidSearchBlocked("provider_cooldown")
        except PaidSearchBlocked:
            raise
        except Exception:
            raise PaidSearchBlocked("cooldown_unavailable") from None
        body = request_parameters(query, kind)
        request_hash = build_request_hash(
            query=query,
            topic=topic,
            search_depth="tencent-service-apikey-searchpro",
            max_results=10,
            topic_kind=kind,
            include_raw_content=False,
        )
        receipt = self._reserve(
            scope_key,
            generation,
            request_hash,
            query,
            topic,
            "tencent-standard",
            1,
            datetime.now(UTC),
            scope_kind=scope_kind,
        )
        if receipt.status == "succeeded":
            return {
                **(receipt.response or {}),
                "reused": True,
                "receipt_id": receipt.id,
                "fetched_at": (receipt.finished_at or receipt.requested_at).isoformat(),
            }
        receipt.request_summary = {
            **body,
            "action": "SearchPro",
            "endpoint": SEARCH_URL,
            "auth": "service_api_key",
        }
        self._session.commit()
        try:
            with runtime.source_slot(PROVIDER):
                try:
                    timeout = min(
                        self._settings.topic_tencent_timeout_seconds,
                        max(1, int(runtime.remaining())),
                    )
                    request_settings = self._settings.model_copy(
                        update={"topic_tencent_timeout_seconds": timeout}
                    )
                    payload = parse_response(api_key_search(request_settings, body))
                except TencentSearchError as exc:
                    code = str(exc.code or "")
                    code = code if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", code) else "provider_error"
                    receipt.provider_request_id = str(exc.request_id or "")[:128] or None
                    self._session.flush()
                    if code.startswith(("AuthFailure", "UnauthorizedOperation")):
                        self._release_failed(receipt, code)
                        raise PaidSearchBlocked("credentials") from None
                    if code.startswith(
                        ("InvalidParameter", "UnsupportedOperation", "ResourceNotFound")
                    ):
                        self._release_failed(receipt, code)
                        raise PaidSearchBlocked("service_unavailable") from None
                    if code.startswith("RequestLimitExceeded"):
                        self._redis.set(
                            "paid-search:tencent:cooldown", "1", ex=exc.retry_after or 60
                        )
                        self._release_failed(receipt, code)
                        raise PaidSearchBlocked("provider_cooldown") from None
                    if code.startswith(("LimitExceeded", "ResourceUnavailable")):
                        self._redis.set("paid-search:tencent:cooldown", "1", ex=300)
                        self._release_failed(receipt, code)
                        raise PaidSearchBlocked("provider_limit") from None
                    self._mark_unknown(receipt, code)
                    raise PaidSearchBlocked("unknown") from None
                except Exception:
                    self._mark_unknown(receipt, "response_unconfirmed")
                    raise PaidSearchBlocked("unknown") from None
        except (SourceFailure, RedisError):
            self._release_failed(receipt, "admission_unavailable")
            raise PaidSearchBlocked("capacity") from None
        self._session.refresh(receipt, with_for_update=True)
        budget = self._lock_budget(receipt.budget_date)
        if receipt.status == "unknown":
            budget.unknown_credits = max(0, budget.unknown_credits - 1)
        else:
            budget.reserved_credits = max(0, budget.reserved_credits - 1)
        budget.settled_credits += 1
        receipt.status = "succeeded"
        receipt.finished_at = datetime.now(UTC)
        receipt.actual_credits = 1
        receipt.cost_basis = "estimated"
        receipt.provider_request_id = payload["request_id"] or None
        receipt.response = payload
        self._session.commit()
        return {
            **payload,
            "reused": False,
            "receipt_id": receipt.id,
            "fetched_at": receipt.finished_at.isoformat(),
        }

    def _release_failed(self, receipt: Any, code: str) -> None:
        # Reconciliation can mark a reserved request unknown while it waits for admission.
        self._session.refresh(receipt, with_for_update=True)
        budget = self._lock_budget(receipt.budget_date)
        if receipt.status == "unknown":
            budget.unknown_credits = max(0, budget.unknown_credits - receipt.reserved_credits)
        else:
            budget.reserved_credits = max(0, budget.reserved_credits - receipt.reserved_credits)
        receipt.status = "failed"
        receipt.error_code = code
        receipt.finished_at = datetime.now(UTC)
        self._session.commit()
