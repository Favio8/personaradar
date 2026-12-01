import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, require_admin, session_secret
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


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_key(request: Request, username: str) -> str:
    return f"research-radar:admin-login:{_client_ip(request)}:{username.casefold()}"


def _check_rate_limit(request: Request, username: str) -> None:
    try:
        value = get_redis().get(_rate_key(request, username))
        if value is not None and int(value) >= 5:
            raise HTTPException(
                status_code=429, detail="Too many login attempts; retry in 15 minutes"
            )
    except RedisError:
        return


def _record_failed_login(request: Request, username: str) -> None:
    try:
        redis = get_redis()
        key = _rate_key(request, username)
        attempts = redis.incr(key)
        if attempts == 1:
            redis.expire(key, 900)
    except RedisError:
        return


def _clear_failed_logins(request: Request, username: str) -> None:
    try:
        get_redis().delete(_rate_key(request, username))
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
            session.flush()
    if user is None or not password_hash.verify(payload.password, user.password_hash):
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
    user = session.get(AdminUser, principal.user_id)
    if user is None or not password_hash.verify(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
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
