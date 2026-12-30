import secrets
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.security import (
    AdminPrincipal,
    atomic_incr_with_ttl,
    extract_client_ip,
    require_admin,
    session_secret,
)
from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import AdminUser
from app.db.session import get_db
from app.schemas.admin import (
    AdminMeResponse,
    AdminSessionResponse,
    ChangePasswordRequest,
    LoginRequest,
)
from app.services.admin_audit import record_audit

router = APIRouter(prefix="/api/admin/auth", tags=["admin-auth"])
password_hash = PasswordHash.recommended()
_DUMMY_PASSWORD_HASH = password_hash.hash("persona-radar-admin-timing-dummy")
_IP_MAX_ATTEMPTS = 5
_IP_AGGREGATE_MAX_ATTEMPTS = 25
_ACCOUNT_MAX_ATTEMPTS = 10
_CHANGE_PASSWORD_MAX_ATTEMPTS = 5
_RATE_LIMIT_WINDOW_SECONDS = 900


def _client_ip(request: Request) -> str:
    return extract_client_ip(request, get_settings())


def _rate_key(request: Request, username: str) -> str:
    return f"research-radar:admin-login:{_client_ip(request)}:{username.casefold()}"


def _ip_aggregate_rate_key(request: Request) -> str:
    return f"research-radar:admin-login-ip:{_client_ip(request)}"


def _account_rate_key(username: str) -> str:
    return f"research-radar:admin-login-account:{username.casefold()}"


def _change_password_rate_key(user_id: int) -> str:
    return f"research-radar:admin-change-pwd:{user_id}"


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


def _issue_session(response: Response, user: AdminUser) -> AdminSessionResponse:
    settings = get_settings()
    csrf_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(hours=settings.admin_session_hours)
    token = jwt.encode(
        {
            "sub": str(user.id),
            "username": user.username,
            "scope": "admin",
            "ver": user.token_version,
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
        "rr_session",
        token,
        max_age=settings.admin_session_hours * 3600,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        "rr_csrf",
        csrf_token,
        max_age=settings.admin_session_hours * 3600,
        httponly=False,
        secure=secure,
        samesite="strict",
        path="/",
    )
    return AdminSessionResponse(
        username=user.username,
        csrf_token=csrf_token,
        expires_at=expires_at,
    )


@router.post("/login", response_model=AdminSessionResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_db)],
) -> AdminSessionResponse:
    _check_rate_limit(request, payload.username)
    user = session.scalar(select(AdminUser).where(AdminUser.username == payload.username))
    if user is None and session.scalar(select(func.count(AdminUser.id))) == 0:
        settings = get_settings()
        if secrets.compare_digest(
            payload.username, settings.admin_username
        ) and secrets.compare_digest(
            payload.password, settings.admin_initial_password.get_secret_value()
        ):
            user = AdminUser(
                username=payload.username, password_hash=password_hash.hash(payload.password)
            )
            session.add(user)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                user = session.scalar(
                    select(AdminUser).where(AdminUser.username == payload.username)
                )
    if user is None:
        password_hash.verify(payload.password, _DUMMY_PASSWORD_HASH)
        _record_failed_login(request, payload.username)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    if not password_hash.verify(payload.password, user.password_hash):
        _record_failed_login(request, payload.username)
        raise HTTPException(status_code=401, detail="Invalid username or password")

    _clear_failed_logins(request, payload.username)
    user.last_login_at = datetime.now(UTC)
    principal = AdminPrincipal(user_id=user.id, username=user.username)
    record_audit(
        session,
        principal,
        "login",
        "admin_session",
        user.id,
        ip_address=_client_ip(request),
    )
    session.commit()
    return _issue_session(response, user)


@router.get("/me", response_model=AdminMeResponse)
def me(
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> AdminMeResponse:
    if principal.user_id is None:
        return AdminMeResponse(username=principal.username, last_login_at=None)
    user = session.get(AdminUser, principal.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Admin user no longer exists")
    return AdminMeResponse(username=user.username, last_login_at=user.last_login_at)


@router.post("/change-password", response_model=AdminSessionResponse)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> AdminSessionResponse:
    if principal.user_id is None:
        raise HTTPException(status_code=403, detail="API token cannot change the admin password")
    pwd_key = _change_password_rate_key(principal.user_id)
    try:
        attempts = get_redis().get(pwd_key)
        if attempts is not None and int(attempts) >= _CHANGE_PASSWORD_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429, detail="Too many password change attempts; retry in 15 minutes"
            )
    except RedisError:
        pass
    user = session.get(AdminUser, principal.user_id)
    if user is None or not password_hash.verify(payload.current_password, user.password_hash):
        with suppress(RedisError):
            atomic_incr_with_ttl(get_redis(), pwd_key, _RATE_LIMIT_WINDOW_SECONDS)
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    with suppress(RedisError):
        get_redis().delete(pwd_key)
    user.password_hash = password_hash.hash(payload.new_password)
    user.token_version += 1
    record_audit(
        session,
        principal,
        "change_password",
        "admin_user",
        user.id,
        ip_address=_client_ip(request),
    )
    session.commit()
    return _issue_session(response, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    if principal.user_id is not None:
        user = session.get(AdminUser, principal.user_id)
        if user is not None:
            user.token_version += 1
    record_audit(
        session,
        principal,
        "logout",
        "admin_session",
        principal.user_id,
        ip_address=_client_ip(request),
    )
    session.commit()
    response.delete_cookie("rr_session", path="/")
    response.delete_cookie("rr_csrf", path="/")
