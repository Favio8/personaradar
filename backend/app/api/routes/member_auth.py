import secrets
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import (
    MemberPrincipal,
    atomic_incr_with_ttl,
    extract_client_ip,
    require_member,
    session_secret,
)
from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import MemberAccount
from app.db.session import get_db
from app.schemas.member_portal import (
    MemberChangePasswordRequest,
    MemberChatInfo,
    MemberLoginRequest,
    MemberMeResponse,
    MemberSessionResponse,
)
from app.services.member_chats import (
    chats_for_profile,
    profile_for_open_id,
    subscriptions_for_profile,
)
from app.services.member_names import resolve_display_names

router = APIRouter(prefix="/api/member/auth", tags=["member-auth"])
identity_router = APIRouter(prefix="/api/member/auth", tags=["member-auth"])
password_hash = PasswordHash.recommended()
_DUMMY_PASSWORD_HASH = password_hash.hash("persona-radar-member-timing-dummy")
_IP_MAX_ATTEMPTS = 5
_IP_AGGREGATE_MAX_ATTEMPTS = 25
_ACCOUNT_MAX_ATTEMPTS = 10
_CHANGE_PASSWORD_MAX_ATTEMPTS = 5
_RATE_LIMIT_WINDOW_SECONDS = 900


def _client_ip(request: Request) -> str:
    return extract_client_ip(request, get_settings())


def _rate_key(request: Request, username: str) -> str:
    return f"research-radar:member-login:{_client_ip(request)}:{username.casefold()}"


def _ip_aggregate_rate_key(request: Request) -> str:
    return f"research-radar:member-login-ip:{_client_ip(request)}"


def _account_rate_key(username: str) -> str:
    return f"research-radar:member-login-account:{username.casefold()}"


def _change_password_rate_key(account_id: int) -> str:
    return f"research-radar:member-change-pwd:{account_id}"


def _check_rate_limit(request: Request, username: str) -> None:
    try:
        redis = get_redis()
        ip_attempts = redis.get(_rate_key(request, username))
        ip_aggregate = redis.get(_ip_aggregate_rate_key(request))
        account_attempts = redis.get(_account_rate_key(username))
        if (
            (ip_attempts is not None and int(ip_attempts) >= _IP_MAX_ATTEMPTS)
            or (ip_aggregate is not None and int(ip_aggregate) >= _IP_AGGREGATE_MAX_ATTEMPTS)
            or (account_attempts is not None and int(account_attempts) >= _ACCOUNT_MAX_ATTEMPTS)
        ):
            raise HTTPException(
                status_code=429, detail="Too many login attempts; retry in 15 minutes"
            )
    except RedisError:
        return


def _record_failed_login(request: Request, username: str) -> None:
    try:
        redis = get_redis()
        atomic_incr_with_ttl(redis, _rate_key(request, username), _RATE_LIMIT_WINDOW_SECONDS)
        atomic_incr_with_ttl(
            redis, _ip_aggregate_rate_key(request), _RATE_LIMIT_WINDOW_SECONDS
        )
        atomic_incr_with_ttl(redis, _account_rate_key(username), _RATE_LIMIT_WINDOW_SECONDS)
    except RedisError:
        return


def _clear_failed_logins(request: Request, username: str) -> None:
    try:
        get_redis().delete(_rate_key(request, username), _account_rate_key(username))
    except RedisError:
        return


def _issue_session(
    response: Response, session: Session, account: MemberAccount
) -> MemberSessionResponse:
    settings = get_settings()
    csrf_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(hours=settings.admin_session_hours)
    token = jwt.encode(
        {
            "sub": str(account.id),
            "username": account.username,
            "scope": "member",
            "ver": account.token_version,
            "csrf": csrf_token,
            "exp": expires_at,
            "iat": datetime.now(UTC),
        },
        session_secret(),
        algorithm="HS256",
    )
    secure = (
        settings.admin_cookie_secure
        if settings.admin_cookie_secure is not None
        else settings.app_env == "production"
    )
    response.set_cookie(
        "rr_member_session",
        token,
        max_age=settings.admin_session_hours * 3600,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        "rr_member_csrf",
        csrf_token,
        max_age=settings.admin_session_hours * 3600,
        httponly=False,
        secure=secure,
        samesite="strict",
        path="/",
    )
    return MemberSessionResponse(
        username=account.username,
        display_name=_resolved_display_name(session, account),
        csrf_token=csrf_token,
        expires_at=expires_at,
    )


def _resolved_display_name(session: Session, account: MemberAccount) -> str | None:
    """Admin-set name wins; otherwise reuse the Feishu-synced profile name."""
    return resolve_display_names(session, [(account.open_id, account.display_name)]).get(
        account.open_id
    )


def _member_chats(session: Session, open_id: str) -> list[MemberChatInfo]:
    profile = profile_for_open_id(session, open_id)
    if profile is None:
        return []
    subscriptions = {
        subscription.chat_id: subscription
        for subscription in subscriptions_for_profile(session, profile.id)
    }
    return [
        MemberChatInfo(
            chat_id=chat.chat_id,
            chat_name=chat.chat_name,
            member_profile_id=profile.id,
            enabled=(
                profile.enabled
                and subscriptions.get(chat.chat_id) is not None
                and subscriptions[chat.chat_id].enabled
            ),
        )
        for chat in chats_for_profile(session, profile.id)
    ]


@router.post("/login", response_model=MemberSessionResponse)
def login(
    payload: MemberLoginRequest,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_db)],
) -> MemberSessionResponse:
    if get_settings().single_user_mode:
        raise HTTPException(status_code=409, detail="单人工作台无需登录")
    _check_rate_limit(request, payload.username)
    account = session.scalar(
        select(MemberAccount).where(MemberAccount.username == payload.username)
    )
    if account is None or not account.enabled:
        password_hash.verify(payload.password, _DUMMY_PASSWORD_HASH)
        _record_failed_login(request, payload.username)
        raise HTTPException(status_code=401, detail="学号或密码错误")
    if not password_hash.verify(payload.password, account.password_hash):
        _record_failed_login(request, payload.username)
        raise HTTPException(status_code=401, detail="学号或密码错误")

    _clear_failed_logins(request, payload.username)
    account.last_login_at = datetime.now(UTC)
    session.commit()
    return _issue_session(response, session, account)


@identity_router.get("/me", response_model=MemberMeResponse)
def me(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> MemberMeResponse:
    account = session.get(MemberAccount, principal.account_id)
    if account is None:
        raise HTTPException(status_code=401, detail="Member account no longer exists")
    chats = _member_chats(session, account.open_id)
    return MemberMeResponse(
        username=account.username,
        display_name=_resolved_display_name(session, account),
        open_id=account.open_id,
        last_login_at=account.last_login_at,
        chats=chats,
        single_user_mode=get_settings().single_user_mode,
    )


@router.post("/change-password", response_model=MemberSessionResponse)
def change_password(
    payload: MemberChangePasswordRequest,
    response: Response,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> MemberSessionResponse:
    if get_settings().single_user_mode:
        raise HTTPException(status_code=409, detail="单人工作台无需密码")
    pwd_key = _change_password_rate_key(principal.account_id)
    try:
        attempts = get_redis().get(pwd_key)
        if attempts is not None and int(attempts) >= _CHANGE_PASSWORD_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429, detail="Too many password change attempts; retry in 15 minutes"
            )
    except RedisError:
        pass
    account = session.get(MemberAccount, principal.account_id)
    if account is None or not password_hash.verify(
        payload.current_password, account.password_hash
    ):
        with suppress(RedisError):
            atomic_incr_with_ttl(get_redis(), pwd_key, _RATE_LIMIT_WINDOW_SECONDS)
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    with suppress(RedisError):
        get_redis().delete(pwd_key)
    account.password_hash = password_hash.hash(payload.new_password)
    account.token_version += 1
    session.commit()
    return _issue_session(response, session, account)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    if not get_settings().single_user_mode:
        account = session.get(MemberAccount, principal.account_id)
        if account is not None:
            account.token_version += 1
            session.commit()
    response.delete_cookie("rr_member_session", path="/")
    response.delete_cookie("rr_member_csrf", path="/")
