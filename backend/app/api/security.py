import ipaddress
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import AdminUser, MemberAccount, MemberProfile
from app.db.session import get_db
from app.services.single_user import LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)

_warned_session_secret_fallback = False

_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_ATOMIC_INCR_WITH_TTL_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) == -1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


def _parse_ip(raw: str) -> _IPAddress | None:
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned:
        return None
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


@lru_cache(maxsize=32)
def _trusted_proxy_networks(raw: str) -> tuple[_IPNetwork, ...]:
    networks: list[_IPNetwork] = []
    for entry in raw.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid trusted proxy entry: %r", token)
    return tuple(networks)


def _is_trusted_proxy(addr: _IPAddress, networks: tuple[_IPNetwork, ...]) -> bool:
    return any(addr in network for network in networks)


def sanitize_ip_address(raw: str | None) -> str | None:
    """Normalize and bound an IP string so audit-log writes never overflow String(64)."""
    if raw is None:
        return None
    cleaned = "".join(ch for ch in raw.strip() if ch.isprintable() and not ch.isspace())
    if not cleaned:
        return None
    return cleaned[:64]


def is_trusted_proxy_request(request: Request, settings: Settings | None = None) -> bool:
    """Return True when the direct peer IP belongs to ``settings.trusted_proxies``."""
    active_settings = settings if settings is not None else get_settings()
    peer_raw = request.client.host if request.client and request.client.host else ""
    peer_ip = _parse_ip(peer_raw)
    networks = _trusted_proxy_networks(active_settings.trusted_proxies)
    return bool(peer_ip is not None and networks and _is_trusted_proxy(peer_ip, networks))


def extract_client_ip(request: Request, settings: Settings | None = None) -> str:
    """Resolve the client IP, honoring X-Forwarded-For only from configured trusted proxies."""
    active_settings = settings if settings is not None else get_settings()
    peer_raw = request.client.host if request.client and request.client.host else ""
    peer_ip = _parse_ip(peer_raw)
    networks = _trusted_proxy_networks(active_settings.trusted_proxies)

    if peer_ip is not None and networks and _is_trusted_proxy(peer_ip, networks):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            for hop in reversed(forwarded.split(",")):
                hop_ip = _parse_ip(hop)
                if hop_ip is None:
                    continue
                if not _is_trusted_proxy(hop_ip, networks):
                    return str(hop_ip)[:64]

    if peer_ip is not None:
        return str(peer_ip)[:64]
    return sanitize_ip_address(peer_raw) or "unknown"


def atomic_incr_with_ttl(redis: Any, key: str, ttl_seconds: int) -> int:
    """Atomically increment a Redis counter and guarantee a TTL via Lua.

    Falls back to ``incr`` + ``expire`` only when a minimal unit-test stub does
    not implement ``eval``.
    """
    eval_fn = getattr(redis, "eval", None)
    if callable(eval_fn):
        try:
            return int(eval_fn(_ATOMIC_INCR_WITH_TTL_LUA, 1, key, ttl_seconds))
        except NotImplementedError:
            pass
    count = int(redis.incr(key))
    if count == 1:
        redis.expire(key, ttl_seconds)
    return count


@dataclass(frozen=True, slots=True)
class AdminPrincipal:
    user_id: int | None
    username: str


@dataclass(frozen=True, slots=True)
class MemberPrincipal:
    account_id: int
    username: str
    open_id: str


def session_secret() -> str:
    """Resolve the JWT signing secret for admin sessions.

    Falling back to ``admin_api_token`` keeps development usable, but means a
    leaked API token could forge sessions, so we warn (once) instead of failing
    silently. Production is already forced to set a dedicated secret by the
    settings validator.
    """
    global _warned_session_secret_fallback
    settings = get_settings()
    secret = settings.admin_session_secret.get_secret_value()
    if secret:
        return secret
    if not _warned_session_secret_fallback:
        logger.warning(
            "ADMIN_SESSION_SECRET is not set; falling back to ADMIN_API_TOKEN for "
            "session signing. Configure a dedicated ADMIN_SESSION_SECRET so a leaked "
            "API token cannot be used to forge admin sessions."
        )
        _warned_session_secret_fallback = True
    return settings.admin_api_token.get_secret_value()


def _session_secret() -> str:
    return session_secret()


def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: Annotated[Session, Depends(get_db)],
) -> AdminPrincipal:
    settings = get_settings()
    if credentials and secrets.compare_digest(
        credentials.credentials, settings.admin_api_token.get_secret_value()
    ):
        return AdminPrincipal(user_id=None, username="api-token")

    token = request.cookies.get("rr_session", "")
    try:
        payload = jwt.decode(token, _session_secret(), algorithms=["HS256"])
        user_id = int(payload["sub"])
        token_version = int(payload["ver"])
        expires_at = datetime.fromtimestamp(int(payload["exp"]), UTC)
    except (KeyError, TypeError, ValueError, jwt.PyJWTError) as exc:
        raise HTTPException(status_code=401, detail="Admin session is invalid") from exc
    # Require explicit admin scope so member or unscoped tokens can never
    # impersonate an admin whose id happens to collide.
    if payload.get("scope") != "admin":
        raise HTTPException(status_code=401, detail="Admin session is invalid")
    if expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=401, detail="Admin session has expired")

    user = session.get(AdminUser, user_id)
    if user is None or user.token_version != token_version:
        raise HTTPException(status_code=401, detail="Admin session is no longer valid")

    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        cookie_csrf = request.cookies.get("rr_csrf", "")
        header_csrf = request.headers.get("X-CSRF-Token", "")
        token_csrf = str(payload.get("csrf", ""))
        if not (
            cookie_csrf
            and secrets.compare_digest(cookie_csrf, header_csrf)
            and secrets.compare_digest(cookie_csrf, token_csrf)
        ):
            raise HTTPException(status_code=403, detail="CSRF validation failed")
    return AdminPrincipal(user_id=user.id, username=user.username)


def require_member(
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> MemberPrincipal:
    if get_settings().single_user_mode:
        account = session.scalar(
            select(MemberAccount)
            .join(MemberProfile, MemberProfile.open_id == MemberAccount.open_id)
            .where(MemberAccount.open_id == LOCAL_SCHOLAR, MemberAccount.enabled.is_(True))
        )
        if account is None:
            raise HTTPException(status_code=503, detail="Local scholar is unavailable")
        return MemberPrincipal(account.id, account.username, account.open_id)

    token = request.cookies.get("rr_member_session", "")
    try:
        payload = jwt.decode(token, _session_secret(), algorithms=["HS256"])
        account_id = int(payload["sub"])
        token_version = int(payload["ver"])
        expires_at = datetime.fromtimestamp(int(payload["exp"]), UTC)
    except (KeyError, TypeError, ValueError, jwt.PyJWTError) as exc:
        raise HTTPException(status_code=401, detail="Member session is invalid") from exc
    if payload.get("scope") != "member":
        raise HTTPException(status_code=401, detail="Member session is invalid")
    if expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=401, detail="Member session has expired")

    account = session.get(MemberAccount, account_id)
    if account is None or not account.enabled or account.token_version != token_version:
        raise HTTPException(status_code=401, detail="Member session is no longer valid")

    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        cookie_csrf = request.cookies.get("rr_member_csrf", "")
        header_csrf = request.headers.get("X-CSRF-Token", "")
        token_csrf = str(payload.get("csrf", ""))
        if not (
            cookie_csrf
            and secrets.compare_digest(cookie_csrf, header_csrf)
            and secrets.compare_digest(cookie_csrf, token_csrf)
        ):
            raise HTTPException(status_code=403, detail="CSRF validation failed")
    return MemberPrincipal(
        account_id=account.id, username=account.username, open_id=account.open_id
    )
