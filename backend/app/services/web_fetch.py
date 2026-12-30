"""Fetch public pages directly, with an optional self-hosted Firecrawl fallback."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
import trafilatura

from app.api.security import atomic_incr_with_ttl
from app.core.config import Settings, get_settings
from app.core.redis import get_redis
from app.services.safe_http import (
    MAX_BODY_BYTES,
    ResponseTooLargeError,
    UnsafeRedirectError,
    UnsafeUrlError,
    UnsafeUrlShapeError,
    assert_public_http_shape,
    fetch_public_http,
)

logger = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; research-radar/0.1)"
BUDGET_TTL_SECONDS = 172800
_MAX_FIRECRAWL_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MiB

FetchProvider = Literal["direct", "firecrawl"]
FetchKind = Literal["html", "pdf", "markdown"]


@dataclass(frozen=True, slots=True)
class FetchedPage:
    url: str
    final_url: str
    provider: FetchProvider
    kind: FetchKind
    body: bytes | None
    text: str
    title: str
    description: str
    author: str
    published: str
    metadata: dict[str, str]
    status_code: int | None
    fallback_reason: str | None
    body_chars: int
    duration_ms: int
    html: str = ""


class FetchError(RuntimeError):
    """A fetch failure with a stable reason and a Chinese user message."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _settings() -> Settings:
    return get_settings()


def extract_html_text(raw: str) -> str:
    try:
        return str(
            trafilatura.extract(raw, include_comments=False, include_tables=True) or ""
        )
    except Exception:  # noqa: BLE001 - extraction failure is a short body, not a crash
        return ""


def _budget_key(settings: Settings, moment: datetime | None = None) -> str:
    current = moment or datetime.now(UTC)
    local = current.astimezone(ZoneInfo(settings.schedule_timezone))
    return f"lab:firecrawl:calls:{local.date().isoformat()}"


def reserve_firecrawl_budget(
    redis_client: Any | None,
    settings: Settings,
    *,
    moment: datetime | None = None,
) -> int:
    if settings.lab_firecrawl_daily_limit <= 0:
        raise FetchError("budget_exhausted", "Firecrawl 每日调用已关闭")
    key = _budget_key(settings, moment)
    if redis_client is None:
        return 1
    try:
        used = atomic_incr_with_ttl(redis_client, key, BUDGET_TTL_SECONDS)
        if used > settings.lab_firecrawl_daily_limit:
            raise FetchError("budget_exhausted", "今日 Firecrawl 调用额度已用完")
        return used
    except FetchError:
        raise
    except Exception:  # noqa: BLE001 - budget is a runaway guard, not a security gate
        logger.warning("Firecrawl budget check failed; allowing call", exc_info=True)
        return 1


def _is_split_horizon_allowed(url: str, settings: Settings) -> bool:
    raw_hosts = (settings.lab_firecrawl_split_horizon_hosts or "").strip()
    if not raw_hosts:
        return False
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").rstrip(".").casefold()
    if not host:
        return False
    for entry in raw_hosts.split(","):
        token = entry.strip().rstrip(".").casefold()
        if not token:
            continue
        if token.startswith("."):
            if host.endswith(token):
                return True
        elif host == token or host.endswith(f".{token}"):
            return True
    return False


def _fetch_direct(url: str, settings: Settings) -> FetchedPage:
    started = time.monotonic()
    # A syntactically unsafe URL must never reach either fetcher.
    try:
        url = assert_public_http_shape(url)
    except UnsafeUrlError as exc:
        raise FetchError("unsafe_url", str(exc)) from exc
    max_pdf_bytes = max(MAX_BODY_BYTES, min(settings.lab_max_upload_mb, 200) * 1024 * 1024)
    try:
        response = fetch_public_http(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf"},
            timeout=float(settings.lab_url_fetch_timeout_seconds),
            max_bytes=max_pdf_bytes,
        )
    except ResponseTooLargeError as exc:
        raise FetchError("unsafe_url", str(exc)) from exc
    except (UnsafeUrlShapeError, UnsafeRedirectError) as exc:
        raise FetchError("unsafe_url", str(exc)) from exc
    except UnsafeUrlError as exc:
        if _is_split_horizon_allowed(url, settings):
            raise FetchError("private_resolution", str(exc)) from exc
        raise FetchError("unsafe_url", str(exc)) from exc
    except httpx.TimeoutException as exc:
        raise FetchError("timeout", "抓取超时") from exc
    except httpx.HTTPStatusError as exc:
        raise FetchError(
            "http_error", f"目标站点返回 HTTP {exc.response.status_code}"
        ) from exc
    except httpx.HTTPError as exc:
        raise FetchError("network_error", "网络连接失败") from exc
    except ValueError as exc:
        raise FetchError("invalid_response", str(exc)) from exc
    duration_ms = int((time.monotonic() - started) * 1000)
    content_type = (response.headers.get("content-type") or "").casefold()
    if response.content[:4] == b"%PDF" or "application/pdf" in content_type:
        return FetchedPage(
            url=url,
            final_url=str(response.url),
            provider="direct",
            kind="pdf",
            body=response.content,
            text="",
            title="",
            description="",
            author="",
            published="",
            metadata={},
            status_code=response.status_code,
            fallback_reason=None,
            body_chars=0,
            duration_ms=duration_ms,
        )
    if len(response.content) > max(MAX_BODY_BYTES, 5 * 1024 * 1024):
        raise FetchError("unsafe_url", "响应内容过大")
    text = extract_html_text(response.text)
    return FetchedPage(
        url=url,
        final_url=str(response.url),
        provider="direct",
        kind="html",
        body=response.content,
        text=text,
        title="",
        description="",
        author="",
        published="",
        metadata={},
        status_code=response.status_code,
        fallback_reason=None,
        body_chars=len(text.strip()),
        duration_ms=duration_ms,
        html=response.text,
    )


def _metadata_status(metadata: dict[str, Any]) -> int | None:
    raw = metadata.get("statusCode")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _fetch_firecrawl(
    url: str, settings: Settings, redis_client: Any | None
) -> FetchedPage:
    try:
        url = assert_public_http_shape(url)
    except UnsafeUrlError as exc:
        raise FetchError("unsafe_url", str(exc)) from exc
    reserve_firecrawl_budget(redis_client, settings)
    started = time.monotonic()
    endpoint = (
        settings.lab_firecrawl_base_url.rstrip("/") + settings.lab_firecrawl_scrape_path
    )
    headers = {"Content-Type": "application/json"}
    api_key = settings.lab_firecrawl_api_key.get_secret_value().strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "url": url,
        "formats": ["markdown"],
        "onlyMainContent": settings.lab_firecrawl_only_main_content,
        "timeout": settings.lab_firecrawl_timeout_seconds * 1000,
    }
    try:
        with (
            httpx.Client(
                trust_env=False,
                timeout=httpx.Timeout(
                    settings.lab_firecrawl_timeout_seconds + 15, connect=5
                ),
            ) as client,
            client.stream("POST", endpoint, json=payload, headers=headers) as response,
        ):
            http_status = response.status_code
            if http_status in {401, 403}:
                reason = "unauthorized" if http_status == 401 else "challenge"
                raise FetchError(reason, f"Firecrawl 拒绝访问（HTTP {http_status}）")
            if http_status == 429:
                raise FetchError("rate_limited", "Firecrawl 触发限流")
            if http_status >= 500:
                raise FetchError("provider_unavailable", "Firecrawl 服务异常")
            if http_status != 200:
                raise FetchError(
                    "provider_error", f"Firecrawl 返回 HTTP {http_status}"
                )
            raw_len = (response.headers.get("content-length") or "").strip()
            if raw_len.isdigit() and int(raw_len) > _MAX_FIRECRAWL_RESPONSE_BYTES:
                raise FetchError("invalid_response", "Firecrawl 响应体过大")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > _MAX_FIRECRAWL_RESPONSE_BYTES:
                    raise FetchError("invalid_response", "Firecrawl 响应体过大")
                chunks.append(chunk)
            raw_body = b"".join(chunks)
    except FetchError:
        raise
    except httpx.TimeoutException as exc:
        raise FetchError("provider_unavailable", "Firecrawl 抓取超时") from exc
    except httpx.HTTPError as exc:
        raise FetchError("provider_unavailable", "Firecrawl 服务不可达") from exc
    try:
        envelope = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise FetchError("invalid_response", "Firecrawl 返回内容不是 JSON") from exc
    if not isinstance(envelope, dict) or envelope.get("success") is not True:
        error = envelope.get("error") if isinstance(envelope, dict) else None
        message = str(error or "未知错误")[:200]
        raise FetchError("provider_error", f"Firecrawl 抓取失败：{message}")
    data = envelope.get("data")
    if not isinstance(data, dict):
        raise FetchError("invalid_response", "Firecrawl 响应缺少 data")
    markdown = data.get("markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        raise FetchError("empty_body", "Firecrawl 未返回正文")
    metadata = data.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    status_code = _metadata_status(metadata)
    if status_code == 403:
        raise FetchError("challenge", "目标站点拒绝 Firecrawl 抓取（HTTP 403）")
    if status_code == 429:
        raise FetchError("rate_limited", "目标站点限流（HTTP 429）")
    meta = {
        str(key): str(value)
        for key, value in metadata.items()
        if value is not None and not isinstance(value, (dict, list))
    }
    duration_ms = int((time.monotonic() - started) * 1000)
    return FetchedPage(
        url=url,
        final_url=str(metadata.get("sourceURL") or url),
        provider="firecrawl",
        kind="markdown",
        body=None,
        text=markdown,
        title=str(metadata.get("title") or ""),
        description=str(metadata.get("description") or ""),
        author=str(metadata.get("author") or ""),
        published=str(
            metadata.get("publishedTime") or metadata.get("published_time") or ""
        ),
        metadata=meta,
        status_code=status_code,
        fallback_reason=None,
        body_chars=len(markdown.strip()),
        duration_ms=duration_ms,
    )


def fetch_page(
    url: str, *, settings: Settings | None = None, redis_client: Any | None = None
) -> FetchedPage:
    settings = settings or _settings()
    if redis_client is None:
        try:
            redis_client = get_redis()
        except Exception:  # noqa: BLE001 - fetch still works without budget tracking
            redis_client = None
    mode = settings.lab_url_fetch_mode
    if mode == "direct":
        return _fetch_direct(url, settings)
    if mode == "firecrawl":
        return _fetch_firecrawl(url, settings, redis_client)

    try:
        direct = _fetch_direct(url, settings)
    except FetchError as direct_error:
        if direct_error.reason == "unsafe_url":
            raise
        try:
            page = _fetch_firecrawl(url, settings, redis_client)
        except FetchError as firecrawl_error:
            raise FetchError(
                firecrawl_error.reason,
                "直接抓取失败："
                f"{direct_error.message}；Firecrawl 失败：{firecrawl_error.message}",
            ) from firecrawl_error
        return replace(page, fallback_reason=f"direct_{direct_error.reason}")

    if direct.kind == "pdf" or direct.body_chars >= settings.lab_firecrawl_min_body_chars:
        return direct
    try:
        page = _fetch_firecrawl(url, settings, redis_client)
    except FetchError as exc:
        return replace(direct, fallback_reason=f"firecrawl_{exc.reason}")
    return replace(page, fallback_reason="direct_short_body")
