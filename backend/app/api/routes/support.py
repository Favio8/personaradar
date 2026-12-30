"""Role-scoped feedback routes shared by the member and admin applications."""

import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.db.models_support import SupportAgentToken, SupportEntry, SupportNotificationDelivery
from app.db.session import get_db
from app.schemas.support import (
    AgentTokenCreate,
    AgentWorklog,
    AssignmentRequest,
    EntryCreate,
    NotificationSettingsRequest,
    NotificationTestRequest,
    SupportError,
    TicketContext,
    TicketCreate,
    TicketPatch,
    TicketTransition,
    UploadSessionRequest,
    VersionedRequest,
    VisibilityChange,
)
from app.services import support_files, support_notifications, support_tickets
from app.services.support_auth import (
    SupportActor,
    audit,
    create_agent_token,
    require_support_actor,
    token_data,
)
from app.services.support_exports import context_package, export_package

logger = logging.getLogger(__name__)
Actor = Annotated[SupportActor, Depends(require_support_actor)]
Database = Annotated[Session, Depends(get_db)]
Result = TypeVar("Result")


def ensure_enabled() -> None:
    if not get_settings().support_tickets_enabled:
        raise SupportError("feature_disabled", "反馈工单功能尚未启用", 404)


def schedule_events(identities: list[str]) -> None:
    if not identities:
        return
    from app.workers.support_tasks import send_support_event

    for identity in identities:
        try:
            send_support_event.delay(identity)
        except Exception as exc:
            logger.warning("Feedback event remains in durable outbox: %s", type(exc).__name__)


def finish(
    session: Session, data: Result, *, ticket_id: str | None = None, event_id: str | None = None
) -> Result:
    try:
        session.flush()
        identities = (
            list(
                session.scalars(
                    select(SupportNotificationDelivery.entry_id).where(
                        SupportNotificationDelivery.ticket_id == ticket_id,
                        SupportNotificationDelivery.status == "pending",
                    )
                )
            )
            if ticket_id
            else []
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise SupportError("concurrent_request", "数据已被其他请求更新，请刷新后再试", 409) from exc
    events = [identity for identity in identities if identity]
    if event_id:
        events.append(event_id)
    schedule_events(list(dict.fromkeys(events)))
    return data


def detail(session: Session, actor: SupportActor, identity: str) -> dict[str, Any]:
    session.flush()
    ticket = support_tickets.get_ticket(session, actor, identity)
    return support_tickets.ticket_data(session, actor, ticket, detail=True)


def build_router(scope: Literal["member", "admin", "agent"]) -> APIRouter:
    router = APIRouter(prefix=f"/api/{scope}/support", tags=[f"{scope}-support"])
    active = APIRouter(dependencies=[Depends(ensure_enabled)])

    @router.get("/meta")
    def meta(actor: Actor, session: Database) -> dict[str, Any]:
        config = get_settings()
        if actor.kind == "agent":
            session.commit()
        return {
            "enabled": config.support_tickets_enabled,
            "release": config.app_release,
            "max_file_mb": config.support_max_file_mb,
            "max_ticket_mb": config.support_max_ticket_mb,
            "max_files": config.support_max_files_per_entry,
            "extensions": support_files.ALLOWED_EXTENSIONS,
            "statuses": support_tickets.STATUS_LABELS,
            "types": support_tickets.TYPE_LABELS,
            "modules": support_tickets.MODULE_LABELS,
            "actor": {"kind": actor.kind, "name": actor.name, "permission": actor.permission},
        }

    @active.get("/tickets")
    def list_items(
        actor: Actor,
        session: Database,
        view: Literal["public", "mine", "all"] = "public",
        q: str = Query("", max_length=200),
        status: str | None = None,
        issue_type: str | None = None,
        module: str | None = None,
        priority: str | None = None,
        reporter_id: int | None = Query(None, ge=1, le=2**63 - 1),
        handler_key: str | None = Query(None, max_length=160),
        page: int = Query(1, ge=1, le=1_000_000),
        page_size: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        if status and status not in {*support_tickets.STATUS_LABELS, "open"}:
            raise SupportError("status", "反馈状态无效", 422)
        return finish(
            session,
            support_tickets.list_tickets(
                session,
                actor,
                view=view,
                q=q,
                status=status,
                issue_type=issue_type,
                module=module,
                priority=priority,
                reporter_id=reporter_id,
                handler_key=handler_key,
                page=page,
                page_size=page_size,
            ),
        )

    @active.get("/tickets/{ticket_key}")
    def read_item(ticket_key: str, actor: Actor, session: Database) -> dict[str, Any]:
        return finish(session, detail(session, actor, ticket_key))

    @active.post("/upload-sessions", status_code=201)
    def new_upload(
        payload: UploadSessionRequest, actor: Actor, session: Database
    ) -> dict[str, Any]:
        row = support_files.create_upload_session(session, actor, payload, get_settings())
        return finish(session, {"id": row.id, "expires_at": row.expires_at})

    @active.post("/upload-sessions/{session_id}/files", status_code=201)
    async def upload(
        session_id: str, request: Request, actor: Actor, session: Database
    ) -> dict[str, Any]:
        actor.require_work()
        await run_in_threadpool(support_files.load_upload_session, session, actor, session_id)
        limit = get_settings().support_max_file_mb * 1024 * 1024
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > limit:
                raise SupportError("file_too_large", "附件超过单文件大小限制", 413)
            body.extend(part)
        name = unquote(request.headers.get("x-filename", "attachment"), encoding="utf-8")

        def persist() -> dict[str, Any]:
            row = support_files.save_upload(
                session, actor, session_id, name, bytes(body), get_settings()
            )
            return finish(session, support_files.attachment_data(row))

        return await run_in_threadpool(persist)

    @active.get("/files/{file_id}")
    def read_file(
        file_id: str,
        actor: Actor,
        session: Database,
        mode: Literal["preview", "download"] = "download",
    ) -> Response:
        row = support_files.load_attachment(session, actor, file_id)
        key = row.preview_key if mode == "preview" else row.storage_key
        if not key:
            raise SupportError("no_preview", "该附件提供原文件下载", 404)
        path = support_files.storage_path(get_settings(), key)
        if not path.is_file():
            raise SupportError("file_missing", "附件文件缺失，请管理员核对存储", 404)
        session.commit()
        headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        if mode == "download":
            headers["Content-Disposition"] = (
                f"attachment; filename*=UTF-8''{quote(row.original_name)}"
            )
        return FileResponse(
            path, media_type="image/png" if mode == "preview" else row.mime, headers=headers
        )

    @active.delete("/files/{file_id}")
    def delete_file(file_id: str, actor: Actor, session: Database) -> dict[str, Any]:
        actor.require_work()
        row = support_files.load_attachment(session, actor, file_id)
        if actor.kind != "admin" and row.owner_key != actor.key:
            raise SupportError("forbidden", "请选择自己上传的附件", 403)
        ticket = (
            support_tickets.get_ticket(session, actor, row.ticket_id, lock=True)
            if row.ticket_id
            else None
        )
        if ticket is None:
            support_files.load_upload_session(session, actor, row.upload_session_id, lock=True)
        session.refresh(row, with_for_update=True)
        if row.deleted_at is not None:
            raise SupportError("file_not_found", "附件已移除", 404)
        visibility = "public"
        if ticket:
            actor.require_ticket_work(ticket)
            entry = session.get(SupportEntry, row.entry_id) if row.entry_id else None
            visibility = entry.visibility if entry else "internal"
        row.deleted_at = datetime.now(UTC)
        if ticket:
            support_tickets.touch(ticket, public=visibility == "public")
            support_tickets.add_entry(
                session,
                ticket,
                actor,
                kind="attachment_removed",
                body="移除了附件",
                visibility=visibility,
            )
        audit(session, actor, "support_attachment_remove", row.id)
        return finish(session, {"deleted": True})

    @active.post("/tickets/{ticket_key}/entries", status_code=201)
    def reply(
        ticket_key: str, payload: EntryCreate, actor: Actor, session: Database
    ) -> dict[str, Any]:
        ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
        support_tickets.add_comment(session, actor, ticket, payload, get_settings())
        return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

    @active.post("/tickets/{ticket_key}/transitions")
    def change_status(
        ticket_key: str, payload: TicketTransition, actor: Actor, session: Database
    ) -> dict[str, Any]:
        ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
        support_tickets.transition(session, actor, ticket, payload)
        return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

    if scope != "agent":

        @active.post("/context-preview")
        def preview_context(
            payload: TicketContext, actor: Actor, session: Database
        ) -> dict[str, Any]:
            return finish(
                session, support_tickets.validate_context(session, actor, payload, get_settings())
            )

        @active.post("/tickets", status_code=201)
        def create(payload: TicketCreate, actor: Actor, session: Database) -> dict[str, Any]:
            ticket = support_tickets.create_ticket(session, actor, payload, get_settings())
            return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

        @active.patch("/tickets/{ticket_key}")
        def edit(
            ticket_key: str, payload: TicketPatch, actor: Actor, session: Database
        ) -> dict[str, Any]:
            ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
            support_tickets.patch_ticket(session, actor, ticket, payload)
            return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

        @active.post("/tickets/{ticket_key}/visibility")
        def visibility(
            ticket_key: str, payload: VisibilityChange, actor: Actor, session: Database
        ) -> dict[str, Any]:
            ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
            support_tickets.change_visibility(session, actor, ticket, payload)
            return finish(session, detail(session, actor, ticket.id))

    if scope != "member":

        @active.post("/tickets/{ticket_key}/claim")
        def claim(
            ticket_key: str, payload: VersionedRequest, actor: Actor, session: Database
        ) -> dict[str, Any]:
            ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
            support_tickets.claim(
                session, actor, ticket, payload.expected_revision, payload.idempotency_key
            )
            return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

        @active.post("/tickets/{ticket_key}/worklogs", status_code=201)
        def worklog(
            ticket_key: str, payload: AgentWorklog, actor: Actor, session: Database
        ) -> dict[str, Any]:
            ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
            support_tickets.write_worklog(session, actor, ticket, payload, get_settings())
            return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

        @active.get("/tickets/{ticket_key}/context")
        def read_context(ticket_key: str, actor: Actor, session: Database) -> dict[str, Any]:
            ticket = support_tickets.get_ticket(session, actor, ticket_key)
            return finish(session, context_package(session, actor, ticket, get_settings()))

        @active.get("/tickets/{ticket_key}/export")
        def export(
            ticket_key: str,
            actor: Actor,
            session: Database,
            format: Literal["markdown", "json", "zip"] = "markdown",
        ) -> Response:
            ticket = support_tickets.get_ticket(session, actor, ticket_key)
            body, mime, filename = export_package(session, actor, ticket, get_settings(), format)
            session.commit()
            return Response(
                body,
                media_type=mime,
                headers={
                    "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )

    if scope == "admin":

        @active.get("/stats")
        def stats(actor: Actor, session: Database) -> dict[str, int]:
            return finish(session, support_tickets.support_stats(session, actor))

        @active.get("/recipients")
        def recipients(actor: Actor, session: Database) -> list[dict[str, Any]]:
            actor.require_admin()
            return finish(session, support_notifications.list_recipients(session))

        @active.get("/settings")
        def settings(actor: Actor, session: Database) -> dict[str, Any]:
            actor.require_admin()
            return finish(session, support_notifications.settings_data(session))

        @active.put("/settings")
        def save_settings(
            payload: NotificationSettingsRequest, actor: Actor, session: Database
        ) -> dict[str, Any]:
            support_notifications.update_settings(session, actor, payload)
            session.flush()
            return finish(session, support_notifications.settings_data(session))

        @active.post("/settings/test-message", status_code=202)
        def test_message(
            payload: NotificationTestRequest, actor: Actor, session: Database
        ) -> dict[str, Any]:
            row = support_notifications.create_test(session, actor, payload.recipient_open_id)
            return finish(session, support_notifications.delivery_data(row), event_id=row.id)

        @active.get("/deliveries")
        def deliveries(
            actor: Actor,
            session: Database,
            ticket_key: str | None = None,
            page: int = Query(1, ge=1, le=1_000_000),
            page_size: int = Query(20, ge=1, le=100),
        ) -> dict[str, Any]:
            actor.require_admin()
            query = select(SupportNotificationDelivery)
            if ticket_key:
                ticket = support_tickets.get_ticket(session, actor, ticket_key)
                query = query.where(SupportNotificationDelivery.ticket_id == ticket.id)
            total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
            rows = session.scalars(
                query.order_by(SupportNotificationDelivery.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return finish(
                session,
                {
                    "items": [support_notifications.delivery_data(row) for row in rows],
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                },
            )

        @active.get("/deliveries/{identity}")
        def delivery(identity: str, actor: Actor, session: Database) -> dict[str, Any]:
            actor.require_admin()
            row = session.get(SupportNotificationDelivery, identity)
            if row is None:
                raise SupportError("not_found", "投递记录不存在", 404)
            return finish(session, support_notifications.delivery_data(row))

        @active.post("/deliveries/{identity}/retry", status_code=202)
        def retry(identity: str, actor: Actor, session: Database) -> dict[str, Any]:
            row = support_notifications.retry_delivery(session, actor, identity)
            return finish(
                session, support_notifications.delivery_data(row), event_id=row.entry_id or row.id
            )

        @active.post("/tickets/{ticket_key}/forward", status_code=202)
        def forward(
            ticket_key: str, payload: VersionedRequest, actor: Actor, session: Database
        ) -> dict[str, Any]:
            actor.require_admin()
            ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
            digest = support_tickets.request_hash(
                "forward", {"ticket_id": ticket.id, **payload.model_dump()}
            )
            if (
                support_tickets.replay(session, actor, ticket, payload.idempotency_key, digest)
                is None
            ):
                support_tickets.check_revision(ticket, payload.expected_revision)
                support_tickets.add_entry(
                    session,
                    ticket,
                    actor,
                    kind="forward",
                    visibility="internal",
                    body="转发给当前通知接收人",
                    key=payload.idempotency_key,
                    digest=digest,
                )
                support_tickets.touch(ticket, public=False)
            return finish(session, detail(session, actor, ticket.id), ticket_id=ticket.id)

        @active.post("/tickets/{ticket_key}/assignment")
        def assignment(
            ticket_key: str, payload: AssignmentRequest, actor: Actor, session: Database
        ) -> dict[str, Any]:
            ticket = support_tickets.get_ticket(session, actor, ticket_key, lock=True)
            support_tickets.assign(session, actor, ticket, payload)
            return finish(session, detail(session, actor, ticket.id))

        @active.get("/agent-tokens")
        def tokens(actor: Actor, session: Database) -> list[dict[str, Any]]:
            actor.require_admin()
            rows = session.scalars(
                select(SupportAgentToken).order_by(SupportAgentToken.created_at.desc())
            )
            return finish(session, [token_data(row) for row in rows])

        @active.post("/agent-tokens", status_code=201)
        def new_token(payload: AgentTokenCreate, actor: Actor, session: Database) -> dict[str, Any]:
            row, raw = create_agent_token(session, actor, payload)
            return finish(session, {**token_data(row), "token": raw})

        @active.post("/agent-tokens/{identity}/revoke")
        def revoke_token(identity: str, actor: Actor, session: Database) -> dict[str, Any]:
            actor.require_admin()
            row = session.get(SupportAgentToken, identity)
            if row is None:
                raise SupportError("not_found", "令牌不存在", 404)
            row.revoked_at = datetime.now(UTC)
            audit(session, actor, "support_agent_token_revoke", row.id)
            return finish(session, token_data(row))

    router.include_router(active)
    return router
