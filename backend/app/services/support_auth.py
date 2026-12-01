"""Authentication and object scopes for feedback-only Agent credentials."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import Session

from app.api.security import bearer_scheme, require_admin, require_member
from app.core.config import get_settings
from app.db.models import AdminAuditLog, MemberAccount
from app.db.models_support import SupportAgentToken, SupportTicket
from app.db.session import get_db
from app.schemas.support import AgentTokenCreate, SupportError
from app.services.member_names import resolve_account_names


@dataclass(frozen=True)
class SupportActor:
    kind: Literal["member", "admin", "agent"]
    id: str
    name: str
    account_id: int | None = None
    open_id: str | None = None
    permission: str = "work"
    access_scope: str = "all"
    ticket_ids: tuple[str, ...] = ()
    admin_user_id: int | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    @property
    def internal(self) -> bool:
        return self.kind in {"admin", "agent"}

    def require_work(self) -> None:
        if self.kind == "agent" and self.permission != "work":
            raise SupportError("read_only", "该 Agent 令牌仅允许读取", 403)

    def require_ticket_work(self, ticket: SupportTicket) -> None:
        self.require_work()
        if self.kind == "agent" and ticket.status in {"resolved", "closed"}:
            raise SupportError("ticket_finalized", "已结束工单由提交人或管理员重开后继续处理", 403)

    def require_admin(self) -> None:
        if self.kind != "admin":
            raise SupportError("forbidden", "该操作需要管理员权限", 403)


def ticket_scope(actor: SupportActor) -> ColumnElement[bool]:
    if actor.kind == "member":
        return or_(
            SupportTicket.visibility == "public",
            SupportTicket.reporter_account_id == actor.account_id,
        )
    if actor.kind == "agent" and actor.access_scope == "selected":
        return SupportTicket.id.in_(actor.ticket_ids)
    return SupportTicket.id.is_not(None)


def require_support_actor(
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> SupportActor:
    if request.url.path.startswith("/api/member/"):
        principal = require_member(request, session)
        account = session.get(MemberAccount, principal.account_id)
        assert account is not None
        names = resolve_account_names(session, [account])
        return SupportActor(
            kind="member",
            id=str(account.id),
            account_id=account.id,
            name=names.get(account.open_id) or "成员",
            open_id=account.open_id,
        )
    if request.url.path.startswith("/api/admin/"):
        admin = require_admin(request, credentials, session)
        return SupportActor(
            kind="admin",
            id=str(admin.user_id or admin.username),
            name="管理员",
            admin_user_id=admin.user_id,
        )
    if not get_settings().support_tickets_enabled:
        raise HTTPException(404, "反馈工单功能尚未启用")
    raw = credentials.credentials if credentials else ""
    try:
        identity, _secret = raw.removeprefix("rrfb_").split(".", 1)
        token_id = str(UUID(hex=identity))
    except ValueError as exc:
        raise HTTPException(401, "Agent 令牌无效") from exc
    token = session.get(SupportAgentToken, token_id)
    if (
        not raw.startswith("rrfb_")
        or token is None
        or token.revoked_at is not None
        or token.expires_at <= datetime.now(UTC)
        or not secrets.compare_digest(token.token_hash, hashlib.sha256(raw.encode()).hexdigest())
    ):
        raise HTTPException(401, "Agent 令牌无效、已过期或已撤销")
    token.last_used_at = datetime.now(UTC)
    actor = SupportActor(
        kind="agent",
        id=token.id,
        name=token.name,
        permission=token.permission,
        access_scope=token.access_scope,
        ticket_ids=tuple(token.ticket_ids),
    )
    audit(
        session,
        actor,
        "support_agent_request",
        token.id,
        {"method": request.method, "path": request.url.path[:512]},
    )
    return actor


def audit(
    session: Session,
    actor: SupportActor,
    action: str,
    resource_id: str,
    data: dict[str, object] | None = None,
) -> None:
    session.add(
        AdminAuditLog(
            admin_user_id=actor.admin_user_id,
            actor=actor.name[:128],
            action=action,
            resource_type="support",
            resource_id=resource_id,
            before_data={},
            after_data=data or {},
        )
    )


def token_data(token: SupportAgentToken) -> dict[str, object]:
    return {
        "id": token.id,
        "name": token.name,
        "permission": token.permission,
        "access_scope": token.access_scope,
        "ticket_ids": token.ticket_ids,
        "expires_at": token.expires_at,
        "revoked_at": token.revoked_at,
        "last_used_at": token.last_used_at,
        "created_at": token.created_at,
    }


def create_agent_token(
    session: Session,
    actor: SupportActor,
    payload: AgentTokenCreate,
) -> tuple[SupportAgentToken, str]:
    from app.services.support_tickets import get_ticket

    actor.require_admin()
    ids = [get_ticket(session, actor, key).id for key in payload.ticket_keys]
    if payload.access_scope == "selected" and not ids:
        raise SupportError("ticket_scope_required", "请至少选择一条授权工单", 422)
    identity = uuid4()
    secret = f"rrfb_{identity.hex}.{secrets.token_urlsafe(32)}"
    token = SupportAgentToken(
        id=str(identity),
        name=payload.name,
        permission=payload.permission,
        access_scope=payload.access_scope,
        ticket_ids=list(dict.fromkeys(ids)),
        token_hash=hashlib.sha256(secret.encode()).hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(days=payload.expires_days),
        created_by=actor.key,
    )
    session.add(token)
    session.flush()
    audit(
        session,
        actor,
        "support_agent_token_create",
        token.id,
        {"name": token.name, "permission": token.permission, "access_scope": token.access_scope},
    )
    return token, secret
