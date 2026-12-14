"""Feishu / Lark QR-code PersonalAgent registration and connection helpers."""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from datetime import UTC, datetime
from typing import Any, Literal, cast
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from app.core.config import Settings
from app.core.workspace_settings import FIELDS, save_section, write_workspace_preferences
from app.services.cards import escape_markdown
from app.services.desktop_delivery import (
    SECTION as DELIVERY_SECTION,
)
from app.services.desktop_delivery import (
    read_delivery,
    read_feishu_meta,
    write_feishu_meta,
)
from app.services.feishu_service import (
    FeishuApiError,
    FeishuService,
    FeishuTransportError,
    feishu_error_hint,
    fetch_feishu_bot_info,
)
from app.services.safe_http import (
    ClosedConnectionPeerError,
    UnsafeUrlError,
    assert_public_http_url,
    assert_public_peer,
)
from app.services.single_user_feishu import build_webhook_signature

logger = logging.getLogger(__name__)

FeishuBrand = Literal["feishu", "lark"]

FEISHU_ACCOUNTS_URL = "https://accounts.feishu.cn/oauth/v1/app/registration"
LARK_ACCOUNTS_URL = "https://accounts.larksuite.com/oauth/v1/app/registration"
_ALLOWED_QR_HOSTS = frozenset({"open.feishu.cn", "open.larksuite.com"})
_ALLOWED_WEBHOOK_HOSTS = frozenset({"open.feishu.cn", "open.larksuite.com"})
_WEBHOOK_PATH_PREFIX = "/open-apis/bot/v2/hook/"
_WEBHOOK_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")

FEISHU_OPEN_ID_RE = re.compile(r"^ou_[A-Za-z0-9_-]{1,125}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_SAFE_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

_HTTP_TIMEOUT_SECONDS = 10.0
_MAX_HTTP_RESPONSE_BYTES = 64 * 1024
_MIN_SESSION_TTL = 60
_MAX_SESSION_TTL = 600
_MIN_POLL_INTERVAL = 5
_MAX_POLL_INTERVAL = 60
_TERMINAL_RETENTION_SECONDS = 120
_TERMINAL_STATUSES = frozenset({"succeeded", "denied", "expired", "cancelled", "failed"})

_REDIS_SESSION_PREFIX = "personaradar:feishu_qr:session:"
_REDIS_ACTIVE_KEY = "personaradar:feishu_qr:active"
_COMPARE_AND_DELETE_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""

_WEBHOOK_ERROR_HINTS: dict[str, str] = {
    "19021": "Webhook 签名校验失败，请核对签名密钥（Signing Secret）及本机系统时间。",
    "19022": "Webhook 触发 IP 白名单限制，请检查自定义机器人安全设置。",
    "19024": "Webhook 触发关键词校验限制，请在飞书机器人安全设置中关闭关键词限制或改为签名校验。",
    "9499": "Webhook 请求参数无效，请核对飞书自定义机器人地址是否正确。",
}

_LOCAL_ERROR_CODES = frozenset(
    {"feishu_disabled", "missing_credentials", "invalid_open_id", "invalid_webhook_url"}
)

_STORE_LOCK = threading.Lock()
_MEMORY_SESSIONS: dict[str, tuple[float, dict[str, Any]]] = {}
_MEMORY_ACTIVE_ID: str | None = None

_SESSION_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS: dict[str, threading.Lock] = {}


class FeishuQrError(RuntimeError):
    """Sanitized user-facing error raised by QR registration helpers."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int = 502,
        error_code: str = "qr_error",
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.error_code = error_code


class FeishuQrSessionNotFoundError(FeishuQrError):
    """Raised when a QR session ID does not exist or has expired from storage."""

    def __init__(self, detail: str = "扫码会话不存在或已过期，请重新生成二维码。") -> None:
        super().__init__(detail, status_code=404, error_code="session_not_found")


class FeishuQrProtocolError(FeishuQrError):
    """Raised when upstream Feishu registration returns unexpected data."""

    def __init__(self, detail: str, *, error_code: str = "protocol_error") -> None:
        super().__init__(detail, status_code=502, error_code=error_code)


def _accounts_url(brand: str) -> str:
    return LARK_ACCOUNTS_URL if brand == "lark" else FEISHU_ACCOUNTS_URL


def _normalize_brand(raw: object) -> FeishuBrand | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().casefold()
    if cleaned in {"feishu", "feishu.cn"}:
        return "feishu"
    if cleaned in {"lark", "larksuite", "larksuite.com"}:
        return "lark"
    return None


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


def _coerce_timestamp(now: float | datetime | None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return now.timestamp()
    return float(now)


def _is_printable_ascii_token(value: str) -> bool:
    return bool(value) and all(33 <= ord(ch) <= 126 for ch in value)


def _get_session_lock(session_id: str) -> threading.Lock:
    with _SESSION_LOCKS_GUARD:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            if len(_SESSION_LOCKS) > 128:
                idle_keys = [key for key, item in _SESSION_LOCKS.items() if not item.locked()]
                for key in idle_keys[:64]:
                    _SESSION_LOCKS.pop(key, None)
            lock = threading.Lock()
            _SESSION_LOCKS[session_id] = lock
        return lock


def _get_redis_client() -> Any:
    from app.core.redis import get_redis

    return get_redis(decode_responses=True)


def _prune_memory_sessions(now_ts: float) -> None:
    expired = [sid for sid, (deadline, _) in _MEMORY_SESSIONS.items() if deadline <= now_ts]
    for sid in expired:
        _MEMORY_SESSIONS.pop(sid, None)


def reset_qr_session_store() -> None:
    """Clear in-process QR session storage (for isolated unit tests)."""
    global _MEMORY_ACTIVE_ID
    with _STORE_LOCK:
        _MEMORY_SESSIONS.clear()
        _MEMORY_ACTIVE_ID = None
    with _SESSION_LOCKS_GUARD:
        _SESSION_LOCKS.clear()


def _store_save_session(session: dict[str, Any], *, ttl_seconds: int, now_ts: float) -> None:
    session_id = str(session["session_id"])
    ttl = max(int(ttl_seconds), 60)
    serialized = json.dumps(session, ensure_ascii=False)
    try:
        redis = _get_redis_client()
        redis.set(f"{_REDIS_SESSION_PREFIX}{session_id}", serialized, ex=ttl)
        return
    except Exception:
        logger.debug("Redis unavailable for Feishu QR session save; using in-memory store")
    with _STORE_LOCK:
        _prune_memory_sessions(now_ts)
        _MEMORY_SESSIONS[session_id] = (now_ts + ttl, json.loads(serialized))


def _store_load_session(session_id: str, *, now_ts: float) -> dict[str, Any] | None:
    try:
        redis = _get_redis_client()
        raw = redis.get(f"{_REDIS_SESSION_PREFIX}{session_id}")
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        logger.debug("Redis unavailable for Feishu QR session load; using in-memory store")
    with _STORE_LOCK:
        _prune_memory_sessions(now_ts)
        entry = _MEMORY_SESSIONS.get(session_id)
        if entry is None:
            return None
        return cast(dict[str, Any], json.loads(json.dumps(entry[1])))


def _store_get_active_id() -> str | None:
    try:
        redis = _get_redis_client()
        raw = redis.get(_REDIS_ACTIVE_KEY)
        if raw is None:
            return None
        return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    except Exception:
        logger.debug("Redis unavailable for Feishu QR active pointer read; using in-memory store")
    with _STORE_LOCK:
        return _MEMORY_ACTIVE_ID


def _store_set_active_id(session_id: str, *, ttl_seconds: int) -> str | None:
    """Atomically switch active session pointer and return the previous active ID if any."""
    global _MEMORY_ACTIVE_ID
    ttl = max(int(ttl_seconds), 60)
    try:
        redis = _get_redis_client()
        previous = redis.get(_REDIS_ACTIVE_KEY)
        prev_id = (
            previous.decode("utf-8")
            if isinstance(previous, bytes)
            else str(previous)
            if previous
            else None
        )
        redis.set(_REDIS_ACTIVE_KEY, session_id, ex=ttl)
        return prev_id
    except Exception:
        logger.debug("Redis unavailable for Feishu QR active pointer write; using in-memory store")
    with _STORE_LOCK:
        prev_id = _MEMORY_ACTIVE_ID
        _MEMORY_ACTIVE_ID = session_id
        return prev_id


def _store_clear_active_if_matches(session_id: str) -> None:
    global _MEMORY_ACTIVE_ID
    try:
        redis = _get_redis_client()
        if hasattr(redis, "eval"):
            try:
                redis.eval(_COMPARE_AND_DELETE_LUA, 1, _REDIS_ACTIVE_KEY, session_id)
                return
            except NotImplementedError:
                pass
        raw = redis.get(_REDIS_ACTIVE_KEY)
        current = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw) if raw else None
        if current == session_id:
            redis.delete(_REDIS_ACTIVE_KEY)
        return
    except Exception:
        logger.debug("Redis unavailable for Feishu QR active pointer clear; using in-memory store")
    with _STORE_LOCK:
        if session_id == _MEMORY_ACTIVE_ID:
            _MEMORY_ACTIVE_ID = None


def _read_bounded_bytes(
    response: httpx.Response, *, max_bytes: int = _MAX_HTTP_RESPONSE_BYTES
) -> bytes:
    raw_len = response.headers.get("content-length")
    if raw_len and raw_len.isdigit() and int(raw_len) > max_bytes:
        raise FeishuQrProtocolError("飞书接口响应超出大小限制。", error_code="response_too_large")
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise FeishuQrProtocolError(
                "飞书接口响应超出大小限制。", error_code="response_too_large"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_json_object(raw_bytes: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise FeishuQrProtocolError(
            "飞书接口返回了无法解析的 JSON 响应。", error_code="invalid_json"
        ) from exc
    if not isinstance(parsed, dict):
        raise FeishuQrProtocolError(
            "飞书接口返回了非预期的响应结构。", error_code="invalid_payload"
        )
    return parsed


def _proxy_options(settings: Settings) -> tuple[str | None, bool]:
    proxy = settings.topic_search_proxy.strip() or None
    return proxy, proxy is None


def _post_registration_form(
    url: str,
    form: dict[str, str],
    settings: Settings,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[int, dict[str, Any]]:
    proxy, trust_env = _proxy_options(settings)
    if http_client is None:
        assert_public_http_url(url, resolve=True, proxy_url=proxy, trust_env=trust_env)

    def _run(client: httpx.Client) -> tuple[int, dict[str, Any]]:
        with client.stream(
            "POST",
            url,
            data=form,
            timeout=_HTTP_TIMEOUT_SECONDS,
        ) as resp:
            try:
                assert_public_peer(resp, proxy_url=proxy, trust_env=trust_env)
            except ClosedConnectionPeerError as exc:
                raise UnsafeUrlError("无法验证远端服务器地址，已中止连接。") from exc
            body = _read_bounded_bytes(resp)
            if resp.status_code >= 500 or resp.status_code == 429:
                return resp.status_code, {}
            return resp.status_code, _decode_json_object(body)

    if http_client is not None:
        return _run(http_client)
    with httpx.Client(
        proxy=proxy,
        trust_env=trust_env,
        timeout=_HTTP_TIMEOUT_SECONDS,
        follow_redirects=False,
    ) as client:
        return _run(client)


def _resolve_qr_url(
    verification_uri_complete: str, user_code: str, brand: FeishuBrand
) -> str:
    raw_uri = verification_uri_complete.strip()
    clean_code = user_code.strip()

    if raw_uri:
        if (
            len(raw_uri) > 2048
            or "\\" in raw_uri
            or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_uri)
        ):
            raise FeishuQrProtocolError("飞书返回的扫码链接格式无效。")
        try:
            parts = urlsplit(raw_uri)
            port = parts.port
        except ValueError as exc:
            raise FeishuQrProtocolError("飞书返回的扫码链接格式无效。") from exc
        host = (parts.hostname or "").casefold().rstrip(".")
        if (
            parts.scheme != "https"
            or parts.username is not None
            or parts.password is not None
            or port not in (None, 443)
            or host not in _ALLOWED_QR_HOSTS
        ):
            raise FeishuQrProtocolError("飞书返回的扫码链接域名不在官方允许范围内。")
        target_host = "open.larksuite.com" if brand == "lark" and host == "open.feishu.cn" else host
        final_url = urlunsplit(("https", target_host, parts.path, parts.query, parts.fragment))
    elif clean_code:
        if len(clean_code) > 128 or any(
            ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean_code
        ):
            raise FeishuQrProtocolError("飞书返回的 user_code 格式无效。")
        target_host = "open.larksuite.com" if brand == "lark" else "open.feishu.cn"
        final_url = f"https://{target_host}/page/launcher?user_code={quote(clean_code, safe='')}"
    else:
        raise FeishuQrProtocolError("飞书注册接口未返回扫码链接。")

    # Defense-in-depth validation on the final QR URL.
    final_parts = urlsplit(final_url)
    final_host = (final_parts.hostname or "").casefold().rstrip(".")
    if (
        final_parts.scheme != "https"
        or final_parts.username is not None
        or final_parts.password is not None
        or final_parts.port is not None
        or final_host not in _ALLOWED_QR_HOSTS
    ):
        raise FeishuQrProtocolError("飞书扫码链接校验未通过。")
    return final_url


def _coerce_bounded_int(raw: object, *, default: int, minimum: int, maximum: int) -> int:
    if raw is None or isinstance(raw, bool):
        value = default
    else:
        try:
            value = int(cast(Any, raw))
        except (TypeError, ValueError):
            value = default
    return min(max(value, minimum), maximum)


def _sanitize_oauth_error(error_code: str) -> str:
    clean = error_code.strip()
    if clean and _SAFE_ERROR_CODE_RE.fullmatch(clean):
        return f"飞书授权失败（{clean}），请重新生成二维码后再试。"
    return "飞书授权失败，请重新生成二维码后再试。"


def _terminal_snapshot(session: dict[str, Any]) -> dict[str, Any]:
    cached = session.get("terminal_result")
    if isinstance(cached, dict):
        # Never expose device_code even if somehow mutated externally.
        return {key: val for key, val in cached.items() if key != "device_code"}
    return {
        "session_id": session["session_id"],
        "status": session["status"],
        "brand": session["active_brand"],
        "brand_switched": bool(session.get("brand_switched", False)),
        "detail": str(session.get("detail") or ""),
    }


def _finalize_session(
    session: dict[str, Any],
    *,
    status: str,
    detail: str,
    now_ts: float,
    clear_active: bool = True,
    extra_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    session["device_code"] = ""
    session["status"] = status
    session["detail"] = detail
    result: dict[str, Any] = {
        "session_id": session["session_id"],
        "status": status,
        "brand": session["active_brand"],
        "brand_switched": bool(session.get("brand_switched", False)),
        "detail": detail,
    }
    if extra_result:
        for key, value in extra_result.items():
            if key != "device_code":
                result[key] = value
    session["terminal_result"] = result
    remaining = max(int(session["expires_at"] - now_ts) + 60, _TERMINAL_RETENTION_SECONDS)
    _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)
    if clear_active:
        _store_clear_active_if_matches(str(session["session_id"]))
    return result


def start_qr_session(
    settings: Settings,
    brand: FeishuBrand = "feishu",
    http_client: httpx.Client | None = None,
    *,
    now: float | datetime | None = None,
) -> dict[str, Any]:
    """Start an official Feishu/Lark PersonalAgent QR registration session."""
    if brand not in ("feishu", "lark"):
        raise FeishuQrError("不支持的飞书品牌类型。", status_code=422, error_code="invalid_brand")

    now_ts = _coerce_timestamp(now)

    # Step 1a: action=init on bootstrap accounts.feishu.cn endpoint.
    try:
        init_status, init_data = _post_registration_form(
            FEISHU_ACCOUNTS_URL,
            {"action": "init"},
            settings,
            http_client=http_client,
        )
    except FeishuQrError:
        raise
    except (httpx.HTTPError, UnsafeUrlError) as exc:
        raise FeishuQrError(
            "无法连接飞书授权服务，请检查网络连接或代理配置后重试。",
            status_code=502,
            error_code="network_error",
        ) from exc

    if init_status != 200:
        raise FeishuQrProtocolError(
            f"飞书授权初始化失败（HTTP {init_status}），请稍后重试。",
            error_code="init_failed",
        )
    supported_methods = init_data.get("supported_auth_methods")
    if not isinstance(supported_methods, list) or "client_secret" not in supported_methods:
        raise FeishuQrProtocolError(
            "飞书授权服务当前不支持 client_secret 模式，请改用手动配置。",
            error_code="unsupported_auth_method",
        )

    # Step 1b: action=begin on bootstrap accounts.feishu.cn endpoint.
    try:
        begin_status, begin_data = _post_registration_form(
            FEISHU_ACCOUNTS_URL,
            {
                "action": "begin",
                "archetype": "PersonalAgent",
                "auth_method": "client_secret",
                "request_user_info": "open_id tenant_brand",
            },
            settings,
            http_client=http_client,
        )
    except FeishuQrError:
        raise
    except (httpx.HTTPError, UnsafeUrlError) as exc:
        raise FeishuQrError(
            "无法向飞书申请扫码会话，请检查网络连接或代理配置后重试。",
            status_code=502,
            error_code="network_error",
        ) from exc

    if begin_status != 200:
        raise FeishuQrProtocolError(
            f"飞书注册会话创建失败（HTTP {begin_status}），请稍后重试。",
            error_code="begin_failed",
        )

    raw_device_code = begin_data.get("device_code")
    device_code = raw_device_code.strip() if isinstance(raw_device_code, str) else ""
    if not device_code or len(device_code) > 4096 or not _is_printable_ascii_token(device_code):
        raise FeishuQrProtocolError(
            "飞书注册接口未返回有效的设备授权码。", error_code="missing_device_code"
        )

    raw_user_code = begin_data.get("user_code")
    user_code = raw_user_code.strip() if isinstance(raw_user_code, str) else ""
    raw_verification_uri = begin_data.get("verification_uri_complete")
    verification_uri = (
        raw_verification_uri.strip() if isinstance(raw_verification_uri, str) else ""
    )
    qr_url = _resolve_qr_url(verification_uri, user_code, brand)

    raw_expires = begin_data.get("expires_in")
    if raw_expires is None:
        raw_expires = begin_data.get("expire_in")
    session_ttl = _coerce_bounded_int(
        raw_expires, default=300, minimum=_MIN_SESSION_TTL, maximum=_MAX_SESSION_TTL
    )
    interval = _coerce_bounded_int(
        begin_data.get("interval"),
        default=_MIN_POLL_INTERVAL,
        minimum=_MIN_POLL_INTERVAL,
        maximum=_MAX_POLL_INTERVAL,
    )

    session_id = secrets.token_urlsafe(24)
    expires_at = now_ts + session_ttl
    store_ttl = session_ttl + 60
    session_state: dict[str, Any] = {
        "session_id": session_id,
        "device_code": device_code,
        "user_code": user_code,
        "qr_url": qr_url,
        "requested_brand": brand,
        "active_brand": "feishu",
        "brand_switched": False,
        "cached_open_id": "",
        "interval": interval,
        "next_poll_at": 0.0,
        "expires_at": expires_at,
        "created_at": now_ts,
        "status": "pending",
        "detail": "请使用手机飞书或 Lark 扫描二维码并确认授权。",
    }
    _store_save_session(session_state, ttl_seconds=store_ttl, now_ts=now_ts)
    prev_active_id = _store_set_active_id(session_id, ttl_seconds=store_ttl)

    # Best-effort immediate cancellation of the superseded session without blocking in-flight polls.
    if prev_active_id and prev_active_id != session_id:
        prev_lock = _get_session_lock(prev_active_id)
        if prev_lock.acquire(blocking=False):
            try:
                prev_session = _store_load_session(prev_active_id, now_ts=now_ts)
                if (
                    prev_session is not None
                    and prev_session.get("status") not in _TERMINAL_STATUSES
                ):
                    _finalize_session(
                        prev_session,
                        status="cancelled",
                        detail="已发起新的扫码连接，本次会话已取消。",
                        now_ts=now_ts,
                        clear_active=False,
                    )
            finally:
                prev_lock.release()

    return {
        "session_id": session_id,
        "qr_url": qr_url,
        "user_code": user_code,
        "expires_in": session_ttl,
        "expires_at": _iso_utc(expires_at),
        "interval": interval,
        "brand": brand,
    }


def _persist_qr_feishu_config(
    settings: Settings,
    *,
    brand: FeishuBrand,
    client_id: str,
    client_secret: str,
    recipient_open_id: str,
    now_dt: datetime,
) -> Settings:
    prev_mode = settings.feishu_notification_mode
    candidate = settings.model_copy(
        update={
            "feishu_notification_mode": "app",
            "feishu_domain": brand,
            "feishu_app_id": client_id,
            "feishu_app_secret": SecretStr(client_secret),
            "feishu_recipient_open_id": recipient_open_id,
        }
    )
    values: dict[str, str] = {}
    for field_name in FIELDS["feishu"]:
        val = getattr(candidate, field_name)
        values[field_name] = val.get_secret_value() if isinstance(val, SecretStr) else str(val)
    save_section(candidate, "feishu", values)

    prefs = read_delivery(candidate)
    pref_updates: dict[str, Any] = {
        "feishu_news_since": now_dt,
        "feishu_realtime_since": now_dt,
    }
    if prev_mode == "off":
        pref_updates["paper_feishu"] = True
        pref_updates["news_feishu"] = True
    updated_prefs = prefs.model_copy(update=pref_updates)
    write_workspace_preferences(candidate, DELIVERY_SECTION, updated_prefs.model_dump(mode="json"))
    return candidate


def poll_qr_session(
    settings: Settings,
    session_id: str,
    http_client: httpx.Client | None = None,
    now: float | datetime | None = None,
    *,
    feishu_client: FeishuService | None = None,
) -> dict[str, Any]:
    """Poll an active Feishu/Lark QR registration session once."""
    if not session_id or not _SESSION_ID_RE.fullmatch(session_id):
        raise FeishuQrSessionNotFoundError()

    now_ts = _coerce_timestamp(now)
    lock = _get_session_lock(session_id)
    with lock:
        session = _store_load_session(session_id, now_ts=now_ts)
        if session is None:
            raise FeishuQrSessionNotFoundError()

        if session.get("status") in _TERMINAL_STATUSES:
            return _terminal_snapshot(session)

        if now_ts >= float(session["expires_at"]):
            return _finalize_session(
                session,
                status="expired",
                detail="二维码已过期，请重新生成二维码后再扫码。",
                now_ts=now_ts,
                clear_active=True,
            )

        if _store_get_active_id() != session_id:
            return _finalize_session(
                session,
                status="cancelled",
                detail="已发起新的扫码连接或会话已取消，本次二维码已失效。",
                now_ts=now_ts,
                clear_active=False,
            )

        interval = int(session.get("interval") or _MIN_POLL_INTERVAL)
        next_poll_at = float(session.get("next_poll_at") or 0.0)
        if now_ts < next_poll_at:
            return {
                "session_id": session_id,
                "status": "pending",
                "interval": interval,
                "brand": session["active_brand"],
                "brand_switched": bool(session.get("brand_switched", False)),
                "expires_at": _iso_utc(float(session["expires_at"])),
                "detail": "等待手机飞书扫码确认…",
            }

        device_code = str(session.get("device_code") or "").strip()
        if not device_code:
            return _finalize_session(
                session,
                status="failed",
                detail="扫码会话状态异常，请重新生成二维码。",
                now_ts=now_ts,
                clear_active=True,
            )

        def _transient_pending(detail: str) -> dict[str, Any]:
            bumped = min(interval + 1, _MAX_POLL_INTERVAL)
            session["interval"] = bumped
            session["next_poll_at"] = now_ts + bumped
            session["status"] = "pending"
            session["detail"] = detail
            remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
            _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)
            return {
                "session_id": session_id,
                "status": "pending",
                "interval": bumped,
                "brand": session["active_brand"],
                "brand_switched": bool(session.get("brand_switched", False)),
                "expires_at": _iso_utc(float(session["expires_at"])),
                "detail": detail,
            }

        def _issue_poll(target_brand: FeishuBrand) -> tuple[int, dict[str, Any]] | None:
            return _post_registration_form(
                _accounts_url(target_brand),
                {"action": "poll", "device_code": device_code},
                settings,
                http_client=http_client,
            )

        try:
            poll_result = _issue_poll(cast(FeishuBrand, session["active_brand"]))
        except FeishuQrProtocolError as exc:
            return _finalize_session(
                session,
                status="failed",
                detail=exc.detail,
                now_ts=now_ts,
                clear_active=True,
            )
        except (httpx.HTTPError, UnsafeUrlError):
            return _transient_pending("连接飞书服务暂时波动，正在重试…")

        assert poll_result is not None
        status_code, data = poll_result
        if status_code >= 500:
            return _transient_pending("飞书服务暂时繁忙，正在重试…")
        if status_code == 429:
            bumped = min(interval + 5, _MAX_POLL_INTERVAL)
            session["interval"] = bumped
            session["next_poll_at"] = now_ts + bumped
            session["status"] = "pending"
            remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
            _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)
            return {
                "session_id": session_id,
                "status": "slow_down",
                "interval": bumped,
                "brand": session["active_brand"],
                "brand_switched": bool(session.get("brand_switched", False)),
                "expires_at": _iso_utc(float(session["expires_at"])),
                "detail": "轮询频率偏高，已自动放慢重试间隔，请继续等待确认…",
            }
        if status_code not in (200, 400):
            return _finalize_session(
                session,
                status="failed",
                detail=f"飞书授权轮询返回异常状态（HTTP {status_code}），请重新扫码连接。",
                now_ts=now_ts,
                clear_active=True,
            )

        # Cache open_id whenever user_info provides one.
        raw_user_info = data.get("user_info")
        user_info: dict[str, Any] = raw_user_info if isinstance(raw_user_info, dict) else {}
        raw_open_id = user_info.get("open_id")
        if isinstance(raw_open_id, str) and raw_open_id.strip():
            session["cached_open_id"] = raw_open_id.strip()

        has_credentials = bool(
            isinstance(data.get("client_id"), str)
            and data["client_id"].strip()
            and isinstance(data.get("client_secret"), str)
            and data["client_secret"].strip()
        )

        # Cross-brand Lark discovery: switch to accounts.larksuite.com and poll once immediately.
        if (
            not has_credentials
            and not session.get("brand_switched")
            and _normalize_brand(user_info.get("tenant_brand")) == "lark"
            and session["active_brand"] != "lark"
        ):
            session["active_brand"] = "lark"
            session["brand_switched"] = True
            remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
            _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)

            try:
                follow_result = _issue_poll("lark")
            except FeishuQrProtocolError as exc:
                return _finalize_session(
                    session,
                    status="failed",
                    detail=exc.detail,
                    now_ts=now_ts,
                    clear_active=True,
                )
            except (httpx.HTTPError, UnsafeUrlError):
                return _transient_pending("已切换到国际版 Lark 域名，网络连接波动，正在重试…")

            assert follow_result is not None
            status_code, data = follow_result
            if status_code >= 500:
                return _transient_pending("国际版 Lark 服务暂时繁忙，正在重试…")
            if status_code == 429:
                bumped = min(interval + 5, _MAX_POLL_INTERVAL)
                session["interval"] = bumped
                session["next_poll_at"] = now_ts + bumped
                session["status"] = "pending"
                remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
                _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)
                return {
                    "session_id": session_id,
                    "status": "slow_down",
                    "interval": bumped,
                    "brand": session["active_brand"],
                    "brand_switched": True,
                    "expires_at": _iso_utc(float(session["expires_at"])),
                    "detail": "已切换到国际版 Lark，轮询频率偏高，已自动放慢重试间隔…",
                }
            if status_code not in (200, 400):
                return _finalize_session(
                    session,
                    status="failed",
                    detail=f"Lark 授权轮询返回异常状态（HTTP {status_code}），请重新扫码连接。",
                    now_ts=now_ts,
                    clear_active=True,
                )
            raw_follow_user_info = data.get("user_info")
            user_info = (
                raw_follow_user_info if isinstance(raw_follow_user_info, dict) else {}
            )
            follow_open_id = user_info.get("open_id")
            if isinstance(follow_open_id, str) and follow_open_id.strip():
                session["cached_open_id"] = follow_open_id.strip()
            has_credentials = bool(
                isinstance(data.get("client_id"), str)
                and data["client_id"].strip()
                and isinstance(data.get("client_secret"), str)
                and data["client_secret"].strip()
            )

        if has_credentials:
            client_id = str(data["client_id"]).strip()
            client_secret = str(data["client_secret"]).strip()
            active_brand = cast(FeishuBrand, session["active_brand"])

            # Fail closed on contradictory final tenant_brand.
            raw_final_brand = user_info.get("tenant_brand")
            if raw_final_brand is not None and (
                not isinstance(raw_final_brand, str) or raw_final_brand.strip() != ""
            ):
                final_brand = _normalize_brand(raw_final_brand)
                if final_brand is None or final_brand != active_brand:
                    return _finalize_session(
                        session,
                        status="failed",
                        detail=(
                            "飞书/Lark 租户品牌与当前授权域名不一致，"
                            "已拒绝写入凭据，请重新扫码连接。"
                        ),
                        now_ts=now_ts,
                        clear_active=True,
                    )

            if not _is_printable_ascii_token(client_id) or not _is_printable_ascii_token(
                client_secret
            ):
                return _finalize_session(
                    session,
                    status="failed",
                    detail="飞书返回的应用凭据格式异常，已拒绝写入配置。",
                    now_ts=now_ts,
                    clear_active=True,
                )

            final_open_id = (
                user_info["open_id"].strip()
                if isinstance(user_info.get("open_id"), str) and user_info["open_id"].strip()
                else str(session.get("cached_open_id") or "").strip()
            )
            if not final_open_id:
                return _finalize_session(
                    session,
                    status="failed",
                    detail=(
                        "授权已通过但未获取到您的飞书 open_id，"
                        "未能完成自动绑定，请重试或改用手动配置。"
                    ),
                    now_ts=now_ts,
                    clear_active=True,
                )
            if not FEISHU_OPEN_ID_RE.fullmatch(final_open_id):
                return _finalize_session(
                    session,
                    status="failed",
                    detail="飞书返回的接收人 open_id 格式无效，已中止写入配置。",
                    now_ts=now_ts,
                    clear_active=True,
                )

            if _store_get_active_id() != session_id:
                return _finalize_session(
                    session,
                    status="cancelled",
                    detail="已发起新的扫码连接，本次授权结果已忽略。",
                    now_ts=now_ts,
                    clear_active=False,
                )

            # Wipe device_code immediately before downstream verification so it cannot be replayed.
            session["device_code"] = ""
            remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
            _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)

            proxy, _ = _proxy_options(settings)
            try:
                bot_info = fetch_feishu_bot_info(
                    client_id,
                    client_secret,
                    domain=active_brand,
                    proxy=proxy,
                    http_client=http_client,
                )
            except FeishuApiError as exc:
                return _finalize_session(
                    session,
                    status="failed",
                    detail=format_feishu_error(
                        exc, fallback="扫码获取的飞书凭据校验失败，请重新扫码连接。"
                    ),
                    now_ts=now_ts,
                    clear_active=True,
                )

            # Re-verify session is still active after the outbound verification call.
            if _store_get_active_id() != session_id:
                return _finalize_session(
                    session,
                    status="cancelled",
                    detail="已发起新的扫码连接，本次授权结果已忽略。",
                    now_ts=now_ts,
                    clear_active=False,
                )

            bot_name = str(bot_info.get("bot_name") or "").strip()
            now_dt = datetime.fromtimestamp(now_ts, tz=UTC)
            candidate = _persist_qr_feishu_config(
                settings,
                brand=active_brand,
                client_id=client_id,
                client_secret=client_secret,
                recipient_open_id=final_open_id,
                now_dt=now_dt,
            )

            # Best-effort welcome verification card; failure still preserves credentials.
            welcome_sent = False
            welcome_detail = ""
            try:
                welcome_card = build_feishu_test_card(bot_name=bot_name, welcome=True)
                service = feishu_client or FeishuService(candidate, max_attempts=2)
                service.send_card_to_user(final_open_id, welcome_card)
                welcome_sent = True
                welcome_detail = "已向您的飞书发送欢迎测试卡片，请在飞书中查收。"
            except FeishuApiError as exc:
                welcome_sent = False
                welcome_detail = format_feishu_error(
                    exc,
                    fallback="已保存飞书凭据，但欢迎测试卡片发送失败，请稍后点击「发送测试消息」重试。",
                )
            except Exception:
                logger.warning("Failed to send Feishu QR welcome card", exc_info=True)
                welcome_sent = False
                welcome_detail = (
                    "已保存飞书凭据，但欢迎测试卡片暂时发送失败，请稍后点击「发送测试消息」重试。"
                )

            prev_meta = read_feishu_meta(candidate)
            updated_meta = prev_meta.model_copy(
                update={
                    "auth_source": "qr",
                    "bot_name": bot_name,
                    "connected_at": now_dt,
                    "last_test_at": now_dt,
                    "last_test_ok": welcome_sent,
                    "last_test_detail": welcome_detail,
                }
            )
            write_feishu_meta(candidate, updated_meta)

            from app.api.routes.workspace_settings import public_settings

            safe_settings = public_settings(candidate)
            return _finalize_session(
                session,
                status="succeeded",
                detail="飞书扫码连接成功！" if welcome_sent else welcome_detail,
                now_ts=now_ts,
                clear_active=True,
                extra_result={
                    "welcome_sent": welcome_sent,
                    "welcome_detail": welcome_detail,
                    "bot_name": bot_name,
                    "recipient_open_id": final_open_id,
                    "settings": safe_settings,
                },
            )

        # Handle OAuth polling states / error codes.
        raw_error = data.get("error")
        err = raw_error.strip().casefold() if isinstance(raw_error, str) else ""

        if not err or err == "authorization_pending":
            session["next_poll_at"] = now_ts + interval
            session["status"] = "pending"
            detail = (
                "检测到国际版 Lark 账号，正在等待手机端确认…"
                if session.get("brand_switched")
                else "等待手机飞书扫码确认…"
            )
            session["detail"] = detail
            remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
            _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)
            return {
                "session_id": session_id,
                "status": "pending",
                "interval": interval,
                "brand": session["active_brand"],
                "brand_switched": bool(session.get("brand_switched", False)),
                "expires_at": _iso_utc(float(session["expires_at"])),
                "detail": detail,
            }

        if err == "slow_down":
            bumped = min(interval + 5, _MAX_POLL_INTERVAL)
            session["interval"] = bumped
            session["next_poll_at"] = now_ts + bumped
            session["status"] = "pending"
            detail = "轮询频率偏高，已自动放慢重试间隔，请继续等待确认…"
            session["detail"] = detail
            remaining = max(int(float(session["expires_at"]) - now_ts) + 60, 60)
            _store_save_session(session, ttl_seconds=remaining, now_ts=now_ts)
            return {
                "session_id": session_id,
                "status": "slow_down",
                "interval": bumped,
                "brand": session["active_brand"],
                "brand_switched": bool(session.get("brand_switched", False)),
                "expires_at": _iso_utc(float(session["expires_at"])),
                "detail": detail,
            }

        if err == "access_denied":
            return _finalize_session(
                session,
                status="denied",
                detail="您已在手机端取消或拒绝本次飞书授权。",
                now_ts=now_ts,
                clear_active=True,
            )

        if err in {"expired_token", "invalid_grant"}:
            return _finalize_session(
                session,
                status="expired",
                detail="二维码授权已过期，请重新生成二维码后再扫码。",
                now_ts=now_ts,
                clear_active=True,
            )

        return _finalize_session(
            session,
            status="failed",
            detail=_sanitize_oauth_error(err),
            now_ts=now_ts,
            clear_active=True,
        )


def cancel_qr_session(
    session_id: str, *, now: float | datetime | None = None
) -> dict[str, Any]:
    """Cancel a pending QR registration session and wipe its device_code."""
    now_ts = _coerce_timestamp(now)
    if not session_id or not _SESSION_ID_RE.fullmatch(session_id):
        return {
            "session_id": session_id,
            "status": "cancelled",
            "detail": "已取消飞书扫码连接。",
        }
    lock = _get_session_lock(session_id)
    with lock:
        session = _store_load_session(session_id, now_ts=now_ts)
        _store_clear_active_if_matches(session_id)
        if session is None:
            return {
                "session_id": session_id,
                "status": "cancelled",
                "detail": "已取消飞书扫码连接。",
            }
        if session.get("status") == "succeeded":
            return _terminal_snapshot(session)
        return _finalize_session(
            session,
            status="cancelled",
            detail="已取消飞书扫码连接。",
            now_ts=now_ts,
            clear_active=True,
        )


def validate_feishu_webhook_url(
    url: str,
    *,
    resolve: bool = True,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> str:
    """Validate that a webhook URL is a safe official Feishu/Lark HTTPS hook."""
    clean = (url or "").strip()
    if not clean:
        raise UnsafeUrlError("请填写飞书自定义机器人 Webhook 地址。")
    # Shape & IP-literal / userinfo / control-character validation first.
    checked = assert_public_http_url(
        clean, resolve=False, proxy_url=proxy_url, trust_env=trust_env
    )
    try:
        parts = urlsplit(checked)
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrlError("飞书 Webhook 地址格式无效。") from exc

    if parts.scheme != "https":
        raise UnsafeUrlError("飞书 Webhook 地址必须使用 HTTPS。")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrlError("飞书 Webhook 地址不允许包含用户名或密码。")
    if port not in (None, 443):
        raise UnsafeUrlError("飞书 Webhook 地址不支持自定义端口。")
    host = (parts.hostname or "").casefold().rstrip(".")
    if host not in _ALLOWED_WEBHOOK_HOSTS:
        raise UnsafeUrlError(
            "飞书 Webhook 地址域名仅支持 open.feishu.cn 或 open.larksuite.com。"
        )
    if parts.query or parts.fragment:
        raise UnsafeUrlError("飞书 Webhook 地址不允许包含查询参数或锚点。")
    if not parts.path.startswith(_WEBHOOK_PATH_PREFIX):
        raise UnsafeUrlError(
            "飞书 Webhook 路径必须以 /open-apis/bot/v2/hook/ 开头。"
        )
    hook_token = parts.path[len(_WEBHOOK_PATH_PREFIX) :]
    if not hook_token or not _WEBHOOK_TOKEN_RE.fullmatch(hook_token):
        raise UnsafeUrlError("飞书 Webhook 地址缺少有效的机器人 Hook 标识。")

    if resolve:
        assert_public_http_url(
            checked, resolve=True, proxy_url=proxy_url, trust_env=trust_env
        )
    return checked


def build_feishu_test_card(*, bot_name: str = "", welcome: bool = False) -> dict[str, object]:
    """Build a Chinese interactive card for welcome or test verification."""
    title = "PersonaRadar 飞书已连接" if welcome else "PersonaRadar 飞书测试消息"
    clean_bot = bot_name.strip()
    bot_line = f"机器人：{escape_markdown(clean_bot)}\n" if clean_bot else ""
    body = (
        f"{bot_line}已完成扫码绑定，后续每日论文精选与订阅资讯将推送到这里。"
        if welcome
        else f"{bot_line}这是一条来自 PersonaRadar 的测试消息，说明当前飞书推送配置正常。"
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "green" if welcome else "blue",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": [
            {"tag": "markdown", "content": body},
        ],
    }


def format_feishu_error(
    exc: Exception,
    *,
    fallback: str = "飞书接口拒绝了请求，请检查机器人配置与权限。",
) -> str:
    """Translate Feishu/Webhook exceptions into safe Chinese hints without leaking secrets."""
    if isinstance(exc, UnsafeUrlError):
        return str(exc)
    if isinstance(exc, FeishuQrError):
        return exc.detail
    if isinstance(exc, FeishuApiError):
        code = (exc.error_code or "").strip()
        if code in _LOCAL_ERROR_CODES:
            return str(exc)
        if code == "transport_error":
            return "连接飞书服务器超时或网络异常，请检查网络连接或代理设置后重试。"
        if code == "response_too_large":
            return "飞书接口返回内容超出大小限制，请稍后重试。"
        if code in _WEBHOOK_ERROR_HINTS:
            return _WEBHOOK_ERROR_HINTS[code]
        return feishu_error_hint(code or None, fallback=fallback)
    return fallback


def send_feishu_test_message(
    settings: Settings,
    *,
    welcome: bool = False,
    bot_name: str = "",
    http_client: httpx.Client | None = None,
    feishu_client: FeishuService | None = None,
) -> dict[str, Any]:
    """Send a Feishu verification card in app or webhook mode."""
    mode = settings.feishu_notification_mode
    if mode == "off":
        raise FeishuApiError(
            "飞书推送当前为关闭状态，请先配置应用模式或 Webhook 模式。",
            error_code="feishu_disabled",
        )

    proxy, trust_env = _proxy_options(settings)

    if mode == "app":
        app_id = settings.feishu_app_id.strip()
        app_secret = settings.feishu_app_secret.get_secret_value().strip()
        recipient_open_id = settings.feishu_recipient_open_id.strip()
        if not app_id or not app_secret:
            raise FeishuApiError(
                "请先填写有效的飞书 App ID 与 App Secret。",
                error_code="missing_credentials",
            )
        if not FEISHU_OPEN_ID_RE.fullmatch(recipient_open_id):
            raise FeishuApiError(
                "请填写有效的飞书接收人 open_id（以 ou_ 开头）。",
                error_code="invalid_open_id",
            )

        resolved_bot_name = bot_name.strip()
        if not resolved_bot_name and (feishu_client is None or http_client is not None):
            info = fetch_feishu_bot_info(
                app_id,
                app_secret,
                domain=settings.feishu_domain,
                proxy=proxy,
                http_client=http_client,
            )
            resolved_bot_name = str(info.get("bot_name") or "").strip()

        card = build_feishu_test_card(bot_name=resolved_bot_name, welcome=welcome)
        service = feishu_client or FeishuService(settings, max_attempts=2)
        message_id = service.send_card_to_user(recipient_open_id, card)
        return {
            "ok": True,
            "mode": "app",
            "bot_name": resolved_bot_name,
            "message_id": str(message_id or ""),
            "detail": (
                "已发送欢迎测试卡片，请在飞书中查收。"
                if welcome
                else "已向您的飞书发送测试卡片，请在飞书中查收。"
            ),
        }

    # Webhook mode
    url = validate_feishu_webhook_url(
        settings.feishu_webhook_url,
        resolve=http_client is None,
        proxy_url=proxy,
        trust_env=trust_env,
    )
    card = build_feishu_test_card(bot_name=bot_name, welcome=welcome)
    payload: dict[str, object] = {"msg_type": "interactive", "card": card}
    secret = settings.feishu_webhook_signing_secret.get_secret_value().strip()
    if secret:
        timestamp = int(time.time())
        payload["timestamp"] = str(timestamp)
        payload["sign"] = build_webhook_signature(timestamp, secret)

    def _send_webhook(client: httpx.Client) -> tuple[int, dict[str, Any]]:
        with client.stream(
            "POST",
            url,
            json=payload,
            timeout=_HTTP_TIMEOUT_SECONDS,
        ) as stream_resp:
            try:
                assert_public_peer(stream_resp, proxy_url=proxy, trust_env=trust_env)
            except ClosedConnectionPeerError as exc:
                raise UnsafeUrlError("无法验证飞书 Webhook 远端服务器地址，已中止连接。") from exc
            body = _read_bounded_bytes(stream_resp)
            parsed = _decode_json_object(body) if body else {}
            return stream_resp.status_code, parsed

    try:
        if http_client is not None:
            status_code, receipt = _send_webhook(http_client)
        else:
            with httpx.Client(
                proxy=proxy,
                trust_env=trust_env,
                timeout=_HTTP_TIMEOUT_SECONDS,
                follow_redirects=False,
            ) as client:
                status_code, receipt = _send_webhook(client)
    except UnsafeUrlError:
        raise
    except FeishuQrProtocolError as exc:
        raise FeishuApiError(exc.detail, error_code=exc.error_code) from exc
    except httpx.HTTPError as exc:
        raise FeishuTransportError(
            f"Feishu webhook request failed: {type(exc).__name__}", retryable=True
        ) from None

    if status_code != 200:
        raise FeishuApiError(
            f"Webhook HTTP {status_code}", error_code=str(status_code)
        )
    code = receipt.get("code", receipt.get("StatusCode"))
    if type(code) is not int or code != 0:
        code_str = str(code) if code is not None else "webhook_rejected"
        raise FeishuApiError(f"Webhook rejected card: {code_str}", error_code=code_str)

    return {
        "ok": True,
        "mode": "webhook",
        "bot_name": "",
        "message_id": "",
        "detail": "已通过自定义机器人 Webhook 发送测试消息，请在飞书群中查收。",
    }
