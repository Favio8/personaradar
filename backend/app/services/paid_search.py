"""Provider-isolated paid-search receipts, reservations, and daily budgets."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redis import get_redis
from app.db.models import PaidSearchDailyBudget, PaidSearchReceipt, TopicReport
from app.services.safe_http import UnsafeUrlError, assert_public_http_url, safe_article_url

logger = logging.getLogger(__name__)

TAVILY_URL = "https://api.tavily.com/search"
SHANGHAI = ZoneInfo("Asia/Shanghai")
DEPTH_CREDITS = {"basic": 1, "advanced": 2}


class PaidSearchBlocked(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def shanghai_budget_date(moment: datetime) -> date:
    return moment.astimezone(SHANGHAI).date()


def build_request_hash(
    *,
    query: str,
    topic: str,
    search_depth: str,
    max_results: int,
    topic_kind: str,
    include_raw_content: bool,
) -> str:
    payload = {
        "include_raw_content": include_raw_content,
        "max_results": max_results,
        "query": query.strip(),
        "search_depth": search_depth,
        "topic": topic.strip(),
        "topic_kind": topic_kind,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def read_paid_search_budget(
    session: Session, settings: Settings, moment: datetime | None = None
) -> dict[str, object]:
    now = moment or datetime.now(UTC)
    day = shanghai_budget_date(now)
    tencent = settings.topic_search_mode == "tencent"
    provider = "tencent" if tencent else "tavily"
    row = session.scalar(
        select(PaidSearchDailyBudget).where(
            PaidSearchDailyBudget.provider == provider,
            PaidSearchDailyBudget.budget_date == day,
        )
    )
    limit = settings.topic_tencent_daily_calls if tencent else settings.topic_tavily_daily_credits
    reserved = row.reserved_credits if row else 0
    settled = row.settled_credits if row else 0
    unknown = row.unknown_credits if row else 0
    unlimited = tencent and limit == 0
    remaining = None if unlimited else max(0, limit - reserved - settled - unknown)
    reason = row.blocked_reason if row else None
    if unlimited and reason in {"daily_budget", "budget_zero"}:
        reason = None
    has_key = bool(settings.topic_tavily_api_key.get_secret_value())
    if tencent:
        from app.services.tencent_search import configured

        has_key = configured(settings)
    if not has_key:
        reason = reason or "missing_key"
    elif limit <= 0 and not unlimited:
        reason = reason or "budget_zero"
    return {
        "provider": provider,
        "unit": "calls" if tencent else "credits",
        "date": day.isoformat(),
        "timezone": "Asia/Shanghai",
        "limit": limit,
        "unlimited": unlimited,
        "reserved": reserved,
        "settled": settled,
        "unknown": unknown,
        "remaining": remaining,
        "request_count": row.request_count if row else 0,
        "blocked_reason": reason,
    }


SENT_STATUSES = ("succeeded", "unknown", "expired")
BREAKDOWN_STATUSES = ("succeeded", "unknown", "expired", "failed", "in_flight")


def paid_unit(provider: str) -> str:
    return "calls" if provider == "tencent" else "credits"


def _empty_usage(provider: str) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "provider": provider,
        "unit": paid_unit(provider),
        "used": 0,
        "sent": 0,
        "reused": 0,
    }
    usage.update(dict.fromkeys(BREAKDOWN_STATUSES, 0))
    return usage


def _accumulate(usage: dict[str, Any], status: str, count: int, credits: int, reused: int) -> None:
    """sent/used only cover requests that left the process; failed and in-flight never did."""
    if status in usage:
        usage[status] += count
    if status in SENT_STATUSES:
        usage["sent"] += count
        usage["used"] += credits
    usage["reused"] += reused


def usage_by_report(session: Session, report_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """One grouped query for a page of reports; never returns another report's usage."""
    if not report_ids:
        return {}
    rows = session.execute(
        select(
            PaidSearchReceipt.report_id,
            PaidSearchReceipt.provider,
            PaidSearchReceipt.status,
            func.count(),
            func.coalesce(func.sum(PaidSearchReceipt.actual_credits), 0),
            func.coalesce(func.sum(PaidSearchReceipt.reused_count), 0),
        )
        .where(PaidSearchReceipt.report_id.in_(report_ids))
        .group_by(
            PaidSearchReceipt.report_id,
            PaidSearchReceipt.provider,
            PaidSearchReceipt.status,
        )
    ).all()
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for report_id, provider, status, count, credits, reused in rows:
        by_provider = grouped.setdefault(report_id, {})
        usage = by_provider.setdefault(str(provider), _empty_usage(str(provider)))
        _accumulate(usage, str(status), int(count), int(credits), int(reused))
    return {report_id: list(providers.values()) for report_id, providers in grouped.items()}


def usage_totals(session: Session, *, include_scopes: bool = False) -> dict[str, Any]:
    """All-time counters for the management summary. Local counters, not provider billing."""
    rows = session.execute(
        select(
            PaidSearchReceipt.provider,
            PaidSearchReceipt.status,
            func.count(),
            func.coalesce(func.sum(PaidSearchReceipt.actual_credits), 0),
            func.coalesce(func.sum(PaidSearchReceipt.reused_count), 0),
        ).group_by(PaidSearchReceipt.provider, PaidSearchReceipt.status)
    ).all()
    by_provider: dict[str, dict[str, Any]] = {}
    for provider, status, count, credits, reused in rows:
        usage = by_provider.setdefault(str(provider), _empty_usage(str(provider)))
        _accumulate(usage, str(status), int(count), int(credits), int(reused))
    reports = session.scalar(
        select(func.count(func.distinct(PaidSearchReceipt.report_id))).where(
            PaidSearchReceipt.status.in_(SENT_STATUSES)
        )
    )
    providers = list(by_provider.values())
    totals = {
        "used": sum(item["used"] for item in providers),
        "sent": sum(item["sent"] for item in providers),
        "reused": sum(item["reused"] for item in providers),
        "reports": int(reports or 0),
        "by_provider": providers,
    }
    if include_scopes:
        by_scope: dict[str, dict[str, Any]] = {}
        for kind, provider, status, count, credits, reused in session.execute(
            select(
                PaidSearchReceipt.scope_kind,
                PaidSearchReceipt.provider,
                PaidSearchReceipt.status,
                func.count(),
                func.coalesce(
                    func.sum(
                        func.coalesce(
                            PaidSearchReceipt.actual_credits, PaidSearchReceipt.reserved_credits
                        )
                    ),
                    0,
                ),
                func.coalesce(func.sum(PaidSearchReceipt.reused_count), 0),
            ).group_by(
                PaidSearchReceipt.scope_kind, PaidSearchReceipt.provider, PaidSearchReceipt.status
            )
        ):
            providers_by_scope = by_scope.setdefault(str(kind), {})
            usage = providers_by_scope.setdefault(str(provider), _empty_usage(str(provider)))
            _accumulate(usage, str(status), int(count), int(credits), int(reused))
        totals["by_scope"] = [
            {"scope_kind": kind, "by_provider": list(values.values())}
            for kind, values in by_scope.items()
        ]
    return totals


class PaidSearchService:
    provider = "tavily"

    def __init__(self, session: Session, settings: Settings, redis: Any | None = None) -> None:
        self._session = session
        self._settings = settings
        self._redis = redis

    @property
    def daily_limit(self) -> int:
        return self._settings.topic_tavily_daily_credits

    @property
    def report_limit(self) -> int:
        return self._settings.topic_tavily_max_searches

    def search_tavily_with_receipt(
        self,
        *,
        report_id: str,
        generation: int,
        query: str,
        topic: str,
        topic_kind: str,
        moment: datetime | None = None,
        transport: Any | None = None,
    ) -> dict[str, Any]:
        now = moment or datetime.now(UTC)
        depth = self._settings.topic_tavily_search_depth
        reserved = DEPTH_CREDITS[depth]
        request_hash = build_request_hash(
            query=query,
            topic=topic,
            search_depth=depth,
            max_results=10,
            topic_kind=topic_kind,
            include_raw_content=True,
        )
        existing = self._session.scalar(
            select(PaidSearchReceipt).where(
                PaidSearchReceipt.provider == "tavily",
                PaidSearchReceipt.report_key == report_id,
                PaidSearchReceipt.request_hash == request_hash,
            )
        )
        if existing is not None and existing.status == "succeeded" and existing.response:
            age = now - (existing.finished_at or existing.requested_at)
            if age <= timedelta(hours=24):
                existing.reused_count += 1
                self._session.commit()
                return {
                    "reused": True,
                    "results": _results(existing.response),
                    "receipt_id": existing.id,
                }
            raise PaidSearchBlocked("receipt_expired")
        if existing is not None and existing.status == "in_flight":
            raise PaidSearchBlocked("in_flight")
        if existing is not None and existing.status in {"unknown", "failed", "expired"}:
            raise PaidSearchBlocked(existing.status)
        if not self._settings.topic_tavily_api_key.get_secret_value():
            raise PaidSearchBlocked("missing_key")
        if self._settings.topic_tavily_daily_credits <= 0:
            raise PaidSearchBlocked("budget_zero")
        try:
            self._redis = self._redis or get_redis()
            if self._redis.get("paid-search:tavily:cooldown"):
                raise PaidSearchBlocked("provider_cooldown")
        except PaidSearchBlocked:
            raise
        except Exception:
            raise PaidSearchBlocked("cooldown_unavailable") from None
        receipt = self._reserve(
            report_id, generation, request_hash, query, topic, depth, reserved, now
        )
        if receipt.status == "succeeded":
            return {"reused": True, "results": _results(receipt.response), "receipt_id": receipt.id}
        # A paid request may only leave the process after its reservation is durable.
        self._session.commit()
        body = {
            "query": query,
            "topic": topic_kind,
            "search_depth": depth,
            "auto_parameters": False,
            "include_usage": True,
            "include_answer": False,
            "include_images": False,
            "max_results": 10,
            "include_raw_content": True,
        }
        try:
            assert_public_http_url(TAVILY_URL, resolve=True)
            response = self._post(body, transport)
        except UnsafeUrlError:
            self._release_failed(receipt, "unsafe_url")
            raise PaidSearchBlocked("rejected") from None
        except (httpx.TimeoutException, httpx.TransportError):
            self._mark_unknown(receipt, "transport")
            raise PaidSearchBlocked("unknown") from None
        if response.status_code in {401, 403, 422}:
            self._release_failed(receipt, str(response.status_code))
            raise PaidSearchBlocked("rejected")
        if response.status_code in {429, 432, 433} or response.status_code >= 500:
            from app.services.aihot import parse_retry_after

            until = parse_retry_after(response.headers.get("retry-after"), now)
            delay = max(60, int((until - now).total_seconds()) if until else 60)
            if response.status_code in {432, 433}:
                delay = 86400
            try:
                self._redis.set("paid-search:tavily:cooldown", "1", ex=delay)
            except Exception:
                logger.warning("Failed to record Tavily cooldown key in Redis")
            self._mark_unknown(receipt, str(response.status_code))
            raise PaidSearchBlocked("unknown")
        if response.status_code >= 300:
            self._mark_unknown(receipt, str(response.status_code))
            raise PaidSearchBlocked("unknown")
        try:
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("invalid response")
        except ValueError:
            self._mark_unknown(receipt, "invalid_response")
            raise PaidSearchBlocked("unknown") from None
        usage = payload.get("usage") if isinstance(payload, dict) else None
        actual = reserved
        basis = "estimated"
        if isinstance(usage, dict) and type(usage.get("credits")) is int and usage["credits"] >= 0:
            actual = int(usage["credits"])
            basis = "actual"
        for result in payload.get("results") or []:
            if isinstance(result, dict):
                result["url"] = safe_article_url(str(result.get("url") or "")) or ""
        locked_receipt = self._session.scalar(
            select(PaidSearchReceipt)
            .where(PaidSearchReceipt.id == receipt.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert locked_receipt is not None
        receipt = locked_receipt
        previous_status = receipt.status
        receipt.status = "succeeded"
        receipt.finished_at = datetime.now(UTC)
        receipt.actual_credits = actual
        receipt.cost_basis = basis
        receipt.response = payload
        receipt.provider_request_id = str(payload.get("request_id") or "") or None
        budget = self._lock_budget(receipt.budget_date)
        if previous_status == "unknown":
            budget.unknown_credits = max(0, budget.unknown_credits - reserved)
        else:
            budget.reserved_credits = max(0, budget.reserved_credits - reserved)
        budget.settled_credits += actual
        if actual > reserved:
            budget.blocked_reason = "usage_exceeded_reservation"
        self._session.commit()
        return {"reused": False, "results": _results(payload), "receipt_id": receipt.id}

    def _reserve(
        self,
        report_id: str,
        generation: int,
        request_hash: str,
        query: str,
        topic: str,
        depth: str,
        reserved: int,
        now: datetime,
        *,
        scope_kind: str = "topic_report",
    ) -> PaidSearchReceipt:
        if scope_kind == "topic_report":
            report = self._session.scalar(
                select(TopicReport).where(TopicReport.id == report_id).with_for_update()
            )
            if report is None or report.generation != generation:
                raise PaidSearchBlocked("generation_mismatch")
        else:
            from app.db.models import JobRun
            from app.db.models_paper_insights import PaperReviewTask

            if scope_kind == "paper_review":
                work = self._session.scalar(
                    select(PaperReviewTask)
                    .where(
                        PaperReviewTask.id == report_id,
                        PaperReviewTask.generation == generation,
                        PaperReviewTask.status.in_(["fetching", "reviewing"]),
                    )
                    .with_for_update()
                )
            elif scope_kind == "paper_discovery":
                work = self._session.scalar(
                    select(JobRun)
                    .where(  # type: ignore[assignment]
                        JobRun.id == report_id,
                        JobRun.kind == "paper_discovery",
                        JobRun.status.in_(["pending", "running"]),
                    )
                    .with_for_update()
                )
                if work is not None and generation != 1:
                    raise PaidSearchBlocked("generation_mismatch")
            else:
                raise PaidSearchBlocked("invalid_scope")
            if work is None:
                raise PaidSearchBlocked("generation_mismatch")
        existing = self._session.scalar(
            select(PaidSearchReceipt)
            .where(
                PaidSearchReceipt.provider == self.provider,
                PaidSearchReceipt.report_key == report_id,
                PaidSearchReceipt.scope_kind == scope_kind,
                PaidSearchReceipt.request_hash == request_hash,
            )
            .execution_options(populate_existing=True)
        )
        if existing is not None:
            if (
                existing.status == "succeeded"
                and existing.response
                and now - (existing.finished_at or existing.requested_at) <= timedelta(hours=24)
            ):
                existing.reused_count += 1
                self._session.commit()
                return existing
            raise PaidSearchBlocked(existing.status)
        used = self._session.scalars(
            select(PaidSearchReceipt).where(
                PaidSearchReceipt.provider == self.provider,
                PaidSearchReceipt.report_key == report_id,
                PaidSearchReceipt.scope_kind == scope_kind,
            )
        )
        scope_limit = (
            self.report_limit
            if scope_kind == "topic_report"
            else self._settings.paper_search_tencent_task_calls
        )
        if scope_limit > 0 and len(list(used)) >= scope_limit:
            raise PaidSearchBlocked("report_limit")
        database_now = self._session.scalar(select(func.now()))
        day = shanghai_budget_date(database_now or now)
        budget = self._lock_budget(day, create=True)
        budget.limit_credits = self.daily_limit
        if budget.blocked_reason in {"usage_exceeded_reservation", "provider_limit"}:
            raise PaidSearchBlocked(budget.blocked_reason)
        occupied = budget.settled_credits + budget.reserved_credits + budget.unknown_credits
        if budget.limit_credits > 0 and occupied + reserved > budget.limit_credits:
            budget.blocked_reason = "daily_budget"
            self._session.commit()
            raise PaidSearchBlocked("daily_budget")
        if budget.blocked_reason in {"daily_budget", "budget_zero"}:
            budget.blocked_reason = None
        if scope_kind != "topic_report":
            from app.services.paper_budgets import PaperWorkPaused, reserve_request

            try:
                reserve_request(
                    self._session,
                    "paper_tencent",
                    self._settings.paper_search_tencent_daily_calls,
                    commit=False,
                )
            except PaperWorkPaused:
                raise PaidSearchBlocked("daily_budget") from None
        receipt = PaidSearchReceipt(
            provider=self.provider,
            report_id=report_id if scope_kind == "topic_report" else None,
            report_key=report_id,
            scope_kind=scope_kind,
            scope_id=report_id,
            generation=generation,
            request_hash=request_hash,
            request_summary={
                "query": query,
                "topic": topic,
                "search_depth": depth,
                "max_results": 10,
            },
            status="in_flight",
            requested_at=now,
            budget_date=day,
            reserved_credits=reserved,
        )
        budget.reserved_credits += reserved
        budget.request_count += 1
        self._session.add(receipt)
        self._session.flush()
        return receipt

    def _lock_budget(self, day: Any, create: bool = False) -> PaidSearchDailyBudget:
        if create:
            self._session.execute(
                insert(PaidSearchDailyBudget)
                .values(
                    provider=self.provider,
                    budget_date=day,
                    limit_credits=self.daily_limit,
                )
                .on_conflict_do_nothing(index_elements=["provider", "budget_date"])
            )
        row = self._session.scalar(
            select(PaidSearchDailyBudget)
            .where(
                PaidSearchDailyBudget.provider == self.provider,
                PaidSearchDailyBudget.budget_date == day,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None and create:
            row = PaidSearchDailyBudget(
                provider=self.provider,
                budget_date=day,
                limit_credits=self.daily_limit,
            )
            self._session.add(row)
            self._session.flush()
        if row is None:
            raise PaidSearchBlocked("budget_missing")
        return row

    def _post(self, body: dict[str, Any], transport: Any | None) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._settings.topic_tavily_api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        client = httpx.Client(
            transport=transport, timeout=self._settings.topic_tavily_timeout_seconds
        )
        try:
            return client.post(TAVILY_URL, headers=headers, json=body)
        finally:
            client.close()

    def _release_failed(self, receipt: PaidSearchReceipt, code: str) -> None:
        self._session.refresh(receipt, with_for_update=True)
        if receipt.status not in {"in_flight", "unknown"}:
            return
        previous_status = receipt.status
        budget = self._lock_budget(receipt.budget_date)
        if previous_status == "unknown":
            budget.unknown_credits = max(0, budget.unknown_credits - receipt.reserved_credits)
        else:
            budget.reserved_credits = max(0, budget.reserved_credits - receipt.reserved_credits)
        receipt.status = "failed"
        receipt.error_code = code
        receipt.finished_at = datetime.now(UTC)
        self._session.commit()

    def _mark_unknown(self, receipt: PaidSearchReceipt, code: str) -> None:
        self._session.refresh(receipt, with_for_update=True)
        if receipt.status != "in_flight":
            return
        budget = self._lock_budget(receipt.budget_date)
        budget.reserved_credits = max(0, budget.reserved_credits - receipt.reserved_credits)
        budget.unknown_credits += receipt.reserved_credits
        if code in {"432", "433"}:
            budget.blocked_reason = "provider_limit"
        receipt.status = "unknown"
        receipt.error_code = code
        receipt.finished_at = datetime.now(UTC)
        self._session.commit()


def reconcile_paid_searches(session: Session, now: datetime | None = None) -> int:
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(minutes=2)
    rows = list(
        session.scalars(
            select(PaidSearchReceipt)
            .where(
                PaidSearchReceipt.status == "in_flight",
                PaidSearchReceipt.requested_at < cutoff,
            )
            .with_for_update(skip_locked=True)
        )
    )
    for receipt in rows:
        budget = session.scalar(
            select(PaidSearchDailyBudget)
            .where(
                PaidSearchDailyBudget.provider == receipt.provider,
                PaidSearchDailyBudget.budget_date == receipt.budget_date,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if budget is not None:
            budget.reserved_credits = max(0, budget.reserved_credits - receipt.reserved_credits)
            budget.unknown_credits += receipt.reserved_credits
        receipt.status = "unknown"
        receipt.error_code = "worker_lost"
        receipt.finished_at = moment
    expired = session.scalars(
        select(PaidSearchReceipt)
        .where(
            PaidSearchReceipt.status == "succeeded",
            PaidSearchReceipt.finished_at < moment - timedelta(hours=24),
        )
        .with_for_update(skip_locked=True)
    )
    for receipt in expired:
        receipt.response = None
        receipt.status = "expired"
    return len(rows)


def _results(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not payload:
        return []
    results = payload.get("results")
    return [item for item in results if isinstance(item, dict)] if isinstance(results, list) else []
