import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AdminUser, MemberAccount, MemberProfile
from app.db.session import get_db
from app.services.single_user import LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)

_warned_session_secret_fallback = False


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


def require_admin_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> None:
    expected = get_settings().admin_api_token.get_secret_value()
    provided = credentials.credentials if credentials else ""
    if not expected or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin API token",
            headers={"WWW-Authenticate": "Bearer"},
        )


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
    # Member sessions carry scope="member"; reject them here so a member token
    # can never impersonate an admin whose id happens to collide.
    if payload.get("scope") not in (None, "admin"):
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
