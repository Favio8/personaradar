"""Transactional ticket lifecycle and one object permission policy."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, MemberPrincipal
from app.core.config import Settings, get_settings
from app.db.models import MemberProfile, MemberRecommendation, Paper
from app.db.models_support import (
    SupportAgentToken,
    SupportAttachment,
    SupportEntry,
    SupportNotificationDelivery,
    SupportTicket,
)
from app.schemas.support import (
    AgentWorklog,
    AssignmentRequest,
    EntryCreate,
    ResourceRef,
    SupportError,
    TicketContext,
    TicketCreate,
    TicketPatch,
    TicketTransition,
    VisibilityChange,
)
from app.services.support_auth import SupportActor, audit, ticket_scope

STATUS_LABELS = {
    "pending": "待处理",
    "processing": "处理中",
    "needs_info": "待补充",
    "pending_verification": "待验收",
    "resolved": "已解决",
    "closed": "已关闭",
}
TYPE_LABELS = {"bug": "问题反馈", "suggestion": "改进建议", "other": "其他"}
MODULE_LABELS = {
    "papers": "论文推荐",
    "topics": "主题查找",
    "directions": "研究方向",
    "materials": "课题组资料",
    "news": "资讯",
    "account": "账号与登录",
    "other": "其他",
}
OPEN_STATUSES = ("pending", "processing", "needs_info", "pending_verification")
TRANSITIONS = {
    "pending": {"processing", "needs_info", "closed"},
    "processing": {"pending", "needs_info", "pending_verification", "closed"},
    "needs_info": {"pending", "processing", "closed"},
    "pending_verification": {"processing", "needs_info", "resolved", "closed"},
    "resolved": {"pending"},
    "closed": {"pending"},
}


def request_hash(operation: str, data: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps([operation, data], sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def number(ticket: SupportTicket) -> str:
    return f"FB-{ticket.number:06d}"


def get_ticket(
    session: Session, actor: SupportActor, key: str, *, lock: bool = False
) -> SupportTicket:
    query = select(SupportTicket).where(ticket_scope(actor))
    match = re.fullmatch(r"FB-(\d{1,19})", key.upper())
    if match:
        value = int(match.group(1))
        if value > 2**63 - 1:
            raise SupportError("not_found", "反馈不存在或你无权查看", 404)
        query = query.where(SupportTicket.number == value)
    else:
        try:
            identity = str(UUID(key))
        except ValueError as exc:
            raise SupportError("not_found", "反馈不存在或你无权查看", 404) from exc
        query = query.where(SupportTicket.id == identity)
    if lock:
        query = query.with_for_update(of=SupportTicket)
    ticket = session.scalar(query.execution_options(populate_existing=True))
    if ticket is None:
        raise SupportError("not_found", "反馈不存在或你无权查看", 404)
    return ticket


def is_reporter(actor: SupportActor, ticket: SupportTicket) -> bool:
    return actor.kind == "member" and actor.account_id == ticket.reporter_account_id


def check_revision(ticket: SupportTicket, revision: int) -> None:
    if ticket.revision != revision:
        raise SupportError(
            "revision_conflict",
            "反馈已更新，请刷新后再提交",
            409,
            current_revision=ticket.revision,
            current_status=ticket.status,
            current_handler=ticket.handler_name,
        )


def allowed_transitions(actor: SupportActor, ticket: SupportTicket) -> list[str]:
    if actor.kind == "agent" and ticket.status in {"resolved", "closed"}:
        return []
    if actor.kind == "agent" and (actor.permission != "work" or ticket.handler_key != actor.key):
        return []
    allowed = set(TRANSITIONS[ticket.status])
    if actor.kind == "agent":
        allowed -= {"resolved", "closed"}
    elif actor.kind == "member":
        if not is_reporter(actor, ticket):
            return []
        allowed &= {"closed", "resolved"}
        if ticket.status in {"resolved", "closed", "needs_info"}:
            allowed.add("pending")
        if ticket.status == "pending_verification":
            allowed.add("processing")
    return sorted(allowed)


def can_publish(actor: SupportActor, ticket: SupportTicket) -> bool:
    return is_reporter(actor, ticket) or (actor.kind == "admin" and ticket.creator_key == actor.key)


def touch(ticket: SupportTicket, *, public: bool = True) -> None:
    ticket.revision += 1
    ticket.updated_at = datetime.now(UTC)
    if public:
        ticket.public_updated_at = ticket.updated_at


def public_resolution(ticket: SupportTicket) -> dict[str, Any]:
    return {
        key: ticket.resolution.get(key)
        for key in ["public_summary", "verification_steps", "release_status"]
    }


def replay(
    session: Session,
    actor: SupportActor,
    ticket: SupportTicket,
    key: str,
    digest: str,
) -> SupportEntry | None:
    existing = session.scalar(
        select(SupportEntry).where(
            SupportEntry.actor_key == actor.key,
            SupportEntry.idempotency_key == key,
        )
    )
    if existing is not None and (
        existing.ticket_id != ticket.id or existing.request_hash != digest
    ):
        raise SupportError("idempotency_conflict", "该请求编号已用于其他内容，请重新提交", 409)
    return existing


def add_entry(
    session: Session,
    ticket: SupportTicket,
    actor: SupportActor,
    *,
    kind: str,
    body: str = "",
    visibility: str = "public",
    data: dict[str, Any] | None = None,
    key: str | None = None,
    digest: str | None = None,
) -> SupportEntry:
    entry = SupportEntry(
        ticket_id=ticket.id,
        actor_key=actor.key,
        actor_name=actor.name,
        kind=kind,
        body=body,
        visibility=visibility,
        data=data or {},
        idempotency_key=key,
        request_hash=digest,
    )
    session.add(entry)
    session.flush()
    if actor.kind == "admin":
        audit(session, actor, f"support_{kind}", ticket.id)
    queue_notifications(session, ticket, entry, actor)
    return entry


def queue_notifications(
    session: Session, ticket: SupportTicket, entry: SupportEntry, actor: SupportActor
) -> None:
    roles: set[str] = set()
    if entry.kind in {"created", "forward"}:
        roles.add("ops")
    if entry.kind == "comment" and entry.visibility == "public":
        if actor.kind == "member":
            roles.add("ops")
        if not is_reporter(actor, ticket):
            roles.add("reporter")
    if entry.kind in {"transition", "assignment"}:
        target = entry.data.get("to")
        if target in {"processing", "needs_info", "pending_verification", "resolved", "closed"}:
            roles.add("reporter")
        if target == "pending" or (target == "pending_verification" and actor.kind == "agent"):
            roles.add("ops")
    if ticket.reporter_account_id is None:
        roles.discard("reporter")
    for role in sorted(roles):
        session.add(
            SupportNotificationDelivery(ticket_id=ticket.id, entry_id=entry.id, recipient_role=role)
        )
    session.flush()


def validate_context(
    session: Session, actor: SupportActor, payload: TicketContext, settings: Settings
) -> dict[str, Any]:
    from app.services.lab_directions import load_direction, load_for_member
    from app.services.topics import get_report

    value = payload.model_dump(mode="json")
    path = urlsplit(payload.page_path)
    if path.scheme or path.netloc or (payload.page_path and not path.path.startswith("/")):
        raise SupportError("bad_page_path", "页面路径需要为站内路径", 422)
    value["page_path"] = path.path
    value["backend_release"] = settings.app_release
    value["resource_refs"] = []
    for ref in payload.resource_refs:
        label = ""
        if ref.kind in {"paper", "recommendation"}:
            from app.services.material_candidates import paper_readable

            try:
                identity = int(ref.id)
            except ValueError as exc:
                raise SupportError("bad_reference", "关联编号无效", 422) from exc
            if not 0 < identity <= 2**63 - 1:
                raise SupportError("bad_reference", "关联编号无效", 422)
            if ref.kind == "paper":
                row = session.get(Paper, identity)
            else:
                record = session.get(MemberRecommendation, identity)
                if record is not None and actor.kind == "member":
                    profile = session.get(MemberProfile, record.member_profile_id)
                    if profile is None or profile.open_id != actor.open_id:
                        raise SupportError("bad_reference", "关联论文或推荐不存在", 404)
                row = session.get(Paper, record.paper_id) if record is not None else None
            if row is None or not paper_readable(session, row, actor.account_id):
                raise SupportError("bad_reference", "关联论文或推荐不存在", 404)
            label = row.title
        elif ref.kind == "topic":
            principal = (
                MemberPrincipal(actor.account_id, "", actor.open_id or "")
                if actor.account_id is not None
                else AdminPrincipal(None, actor.name)
            )
            label = get_report(session, principal, ref.id).topic
        else:
            from app.services.lab_directions import LabDirectionError

            try:
                identity = int(ref.id)
            except ValueError as exc:
                raise SupportError("bad_reference", "关联方向编号无效", 422) from exc
            if not 0 < identity <= 2**63 - 1:
                raise SupportError("bad_reference", "关联方向编号无效", 422)
            try:
                direction = (
                    load_for_member(session, actor.account_id, identity)
                    if actor.account_id is not None
                    else load_direction(session, identity)
                )
            except LabDirectionError as exc:
                raise SupportError("bad_reference", "关联方向不存在", 404) from exc
            label = direction.name
        value["resource_refs"].append({**ref.model_dump(), "label": label[:255]})
    return value


def visible_context(session: Session, actor: SupportActor, ticket: SupportTicket) -> dict[str, Any]:
    context = dict(ticket.context)
    if actor.internal:
        return context
    refs = []
    for ref in context.get("resource_refs", []):
        # A public ticket never grants access to an associated private report
        # or another member's recommendation. Recheck at every read.
        try:
            preview = validate_context(
                session,
                actor,
                TicketContext(
                    resource_refs=[
                        ResourceRef.model_validate({"kind": ref["kind"], "id": ref["id"]})
                    ]
                ),
                get_settings(),
            )
        except (HTTPException, SupportError, ValueError, KeyError):
            continue
        refs.extend(preview["resource_refs"])
    context["resource_refs"] = refs
    return context


def create_ticket(
    session: Session, actor: SupportActor, payload: TicketCreate, settings: Settings
) -> SupportTicket:
    from app.services.support_files import bind_files, load_upload_session

    actor.require_work()
    if actor.kind == "agent":
        raise SupportError("forbidden", "Agent 通过已有工单参与处理", 403)
    upload = load_upload_session(
        session, actor, payload.upload_session_id, lock=True, allow_consumed=True
    )
    digest = request_hash("create_ticket", payload.model_dump(mode="json"))
    if upload.result_ticket_id is not None:
        if upload.request_hash != digest:
            raise SupportError("idempotency_conflict", "该提交编号已用于其他内容", 409)
        return get_ticket(session, actor, upload.result_ticket_id)
    if upload.purpose != "ticket" or upload.ticket_id is not None:
        raise SupportError("wrong_upload_session", "请选择本次反馈的上传会话", 422)
    context = validate_context(session, actor, payload.context, settings)
    ticket = SupportTicket(
        reporter_account_id=actor.account_id,
        reporter_name=actor.name,
        creator_key=actor.key,
        title=payload.title,
        description=payload.description,
        issue_type=payload.issue_type,
        module=payload.module,
        visibility=payload.visibility,
        reproduction=payload.reproduction,
        expected_result=payload.expected_result,
        actual_result=payload.actual_result,
        context=context,
    )
    session.add(ticket)
    session.flush()
    entry = add_entry(session, ticket, actor, kind="created", body="提交了反馈")
    bind_files(session, actor, upload, ticket, entry, payload.attachment_ids, settings)
    upload.result_ticket_id = ticket.id
    upload.result_entry_id = entry.id
    upload.request_hash = digest
    session.flush()
    return ticket


def add_comment(
    session: Session,
    actor: SupportActor,
    ticket: SupportTicket,
    payload: EntryCreate,
    settings: Settings,
) -> SupportEntry:
    from app.services.support_files import bind_files, load_upload_session

    actor.require_work()
    digest = request_hash("comment", {"ticket_id": ticket.id, **payload.model_dump(mode="json")})
    previous = replay(session, actor, ticket, payload.idempotency_key, digest)
    if previous is not None:
        return previous
    actor.require_ticket_work(ticket)
    check_revision(ticket, payload.expected_revision)
    if ticket.status == "closed":
        raise SupportError("closed", "请重开工单后继续补充", 409)
    if payload.visibility == "internal" and not actor.internal:
        raise SupportError("forbidden", "内部记录需要处理权限", 403)
    if payload.resume_processing and (
        not is_reporter(actor, ticket)
        or ticket.status != "needs_info"
        or payload.visibility != "public"
    ):
        raise SupportError("invalid_resume", "仅提交人可补充资料并继续处理", 409)
    entry = add_entry(
        session,
        ticket,
        actor,
        kind="comment",
        body=payload.body,
        visibility=payload.visibility,
        key=payload.idempotency_key,
        digest=digest,
        data={"resumed": payload.resume_processing},
    )
    if payload.upload_session_id:
        upload = load_upload_session(session, actor, payload.upload_session_id, lock=True)
        bind_files(session, actor, upload, ticket, entry, payload.attachment_ids, settings)
        upload.result_entry_id, upload.request_hash = entry.id, digest
    elif payload.attachment_ids:
        raise SupportError("upload_session_required", "附件需要对应上传会话", 422)
    if payload.resume_processing:
        ticket.status = "pending"
    touch(ticket, public=payload.visibility == "public")
    session.flush()
    return entry


def patch_ticket(
    session: Session, actor: SupportActor, ticket: SupportTicket, payload: TicketPatch
) -> SupportEntry:
    actor.require_work()
    digest = request_hash("edit", {"ticket_id": ticket.id, **payload.model_dump(mode="json")})
    previous = replay(session, actor, ticket, payload.idempotency_key, digest)
    if previous is not None:
        return previous
    if actor.kind != "admin" and not (is_reporter(actor, ticket) and ticket.status == "pending"):
        raise SupportError("forbidden", "当前阶段请通过补充记录提供新材料", 403)
    if payload.priority is not None and actor.kind != "admin":
        raise SupportError("forbidden", "优先级由管理员维护", 403)
    check_revision(ticket, payload.expected_revision)
    changes = payload.model_dump(
        exclude={"idempotency_key", "expected_revision"}, exclude_none=True
    )
    if not changes:
        raise SupportError("empty_patch", "请填写修改内容", 422)
    before = {key: getattr(ticket, key) for key in changes}
    for key, value in changes.items():
        setattr(ticket, key, value)
    touch(ticket)
    return add_entry(
        session,
        ticket,
        actor,
        kind="edit",
        body="更新了反馈内容",
        data={"fields": list(changes), "before": before, "after": changes},
        key=payload.idempotency_key,
        digest=digest,
    )


def transition(
    session: Session, actor: SupportActor, ticket: SupportTicket, payload: TicketTransition
) -> SupportEntry:
    actor.require_work()
    digest = request_hash("transition", {"ticket_id": ticket.id, **payload.model_dump(mode="json")})
    previous = replay(session, actor, ticket, payload.idempotency_key, digest)
    if previous is not None:
        return previous
    check_revision(ticket, payload.expected_revision)
    if payload.status not in allowed_transitions(actor, ticket):
        raise SupportError("invalid_transition", "当前身份或工单阶段不支持该操作", 403)
    if payload.status in {"closed", "needs_info", "pending"} and not payload.reason:
        raise SupportError("reason_required", "请填写处理、关闭或重开原因", 422)
    if (
        ticket.status == "pending_verification"
        and payload.status == "processing"
        and not payload.reason
    ):
        raise SupportError("reason_required", "请说明验收发现的问题", 422)
    if payload.status == "pending_verification":
        if (
            not payload.public_summary
            or not payload.verification_steps
            or not payload.release_status
        ):
            raise SupportError("resolution_required", "请填写处理说明、验收方法和发布状态", 422)
        ticket.resolution = {
            "public_summary": payload.public_summary,
            "verification_steps": payload.verification_steps,
            "release_status": payload.release_status,
        }
    if payload.duplicate_ticket_key:
        if payload.status != "closed":
            raise SupportError("invalid_duplicate", "关联重复反馈时需要关闭当前反馈", 422)
        target = get_ticket(session, actor, payload.duplicate_ticket_key)
        if target.id == ticket.id:
            raise SupportError("invalid_duplicate", "请选择其他反馈作为重复目标", 422)
        ticket.duplicate_ticket_id = target.id
    before = ticket.status
    ticket.status = payload.status
    if payload.status == "closed":
        ticket.close_reason = payload.reason
    if payload.status == "processing" and ticket.handler_key is None:
        ticket.handler_key, ticket.handler_name = actor.key, actor.name
    touch(ticket)
    body = payload.public_summary if payload.status == "pending_verification" else payload.reason
    return add_entry(
        session,
        ticket,
        actor,
        kind="transition",
        body=body or STATUS_LABELS[payload.status],
        data={
            "from": before,
            "to": payload.status,
            "reason": payload.reason,
            "resolution": public_resolution(ticket),
        },
        key=payload.idempotency_key,
        digest=digest,
    )


def change_visibility(
    session: Session, actor: SupportActor, ticket: SupportTicket, payload: VisibilityChange
) -> SupportEntry:
    digest = request_hash("visibility", {"ticket_id": ticket.id, **payload.model_dump(mode="json")})
    previous = replay(session, actor, ticket, payload.idempotency_key, digest)
    if previous is not None:
        return previous
    if actor.kind == "agent" or not (actor.kind == "admin" or is_reporter(actor, ticket)):
        raise SupportError("forbidden", "仅提交人或管理员可调整可见范围", 403)
    if (
        ticket.visibility == "private"
        and payload.visibility == "public"
        and not can_publish(actor, ticket)
    ):
        raise SupportError("reporter_confirmation_required", "私密改公开需要原提交人确认", 403)
    if actor.kind == "admin" and not payload.reason:
        raise SupportError("reason_required", "请记录修改可见范围的原因", 422)
    check_revision(ticket, payload.expected_revision)
    before = ticket.visibility
    ticket.visibility = payload.visibility
    touch(ticket)
    return add_entry(
        session,
        ticket,
        actor,
        kind="visibility",
        body="调整了反馈可见范围",
        data={"from": before, "to": ticket.visibility, "reason": payload.reason},
        key=payload.idempotency_key,
        digest=digest,
    )


def claim(
    session: Session, actor: SupportActor, ticket: SupportTicket, revision: int, key: str
) -> SupportEntry:
    actor.require_work()
    if not actor.internal:
        raise SupportError("forbidden", "领取需要管理员或 Agent 处理权限", 403)
    digest = request_hash("claim", {"ticket_id": ticket.id, "expected_revision": revision})
    previous = replay(session, actor, ticket, key, digest)
    if previous is not None:
        return previous
    check_revision(ticket, revision)
    if ticket.handler_key and ticket.handler_key != actor.key:
        raise SupportError(
            "already_claimed",
            "该反馈已有处理者，请由管理员转派",
            409,
            current_revision=ticket.revision,
            current_status=ticket.status,
            current_handler=ticket.handler_name,
        )
    if ticket.status not in {"pending", "processing", "needs_info"}:
        raise SupportError("invalid_transition", "当前阶段无法领取，请先重开或退回处理", 409)
    before = ticket.status
    ticket.handler_key, ticket.handler_name, ticket.status = actor.key, actor.name, "processing"
    touch(ticket)
    return add_entry(
        session,
        ticket,
        actor,
        kind="assignment",
        body="已领取并开始处理",
        data={"from": before, "to": "processing", "handler_name": actor.name},
        key=key,
        digest=digest,
    )


def assign(
    session: Session, actor: SupportActor, ticket: SupportTicket, payload: AssignmentRequest
) -> SupportEntry:
    actor.require_admin()
    digest = request_hash("assign", {"ticket_id": ticket.id, **payload.model_dump(mode="json")})
    previous = replay(session, actor, ticket, payload.idempotency_key, digest)
    if previous is not None:
        return previous
    check_revision(ticket, payload.expected_revision)
    if ticket.status in {"resolved", "closed"}:
        raise SupportError("invalid_transition", "请重开工单后转派", 409)
    new_key, new_name = actor.key, actor.name
    old_agent_id = (
        ticket.handler_key.removeprefix("agent:")
        if ticket.handler_key and ticket.handler_key.startswith("agent:")
        else None
    )
    lock_ids = sorted(
        {tid for tid in (payload.agent_token_id, old_agent_id) if isinstance(tid, str) and tid}
    )
    locked_tokens = (
        {
            tok.id: tok
            for tok in session.scalars(
                select(SupportAgentToken)
                .where(SupportAgentToken.id.in_(lock_ids))
                .order_by(SupportAgentToken.id)
                .with_for_update()
            )
        }
        if lock_ids
        else {}
    )
    if payload.agent_token_id:
        agent = locked_tokens.get(payload.agent_token_id)
        if (
            agent is None
            or agent.revoked_at is not None
            or agent.expires_at <= datetime.now(UTC)
            or agent.permission != "work"
        ):
            raise SupportError("invalid_agent", "请选择有效的处理令牌", 422)
        if agent.access_scope == "selected":
            agent.ticket_ids = list(dict.fromkeys([*agent.ticket_ids, ticket.id]))
        new_key, new_name = f"agent:{agent.id}", agent.name
    if old_agent_id and ticket.handler_key != new_key:
        old = locked_tokens.get(old_agent_id)
        if old is not None and old.access_scope == "selected":
            old.ticket_ids = [identity for identity in old.ticket_ids if identity != ticket.id]
    before = ticket.handler_key
    ticket.handler_key, ticket.handler_name = new_key, new_name
    touch(ticket)
    audit(session, actor, "support_assignment", ticket.id, {"handler": new_name})
    return add_entry(
        session,
        ticket,
        actor,
        kind="assignment",
        body="调整了反馈处理者",
        data={"previous_handler": before, "handler_name": new_name, "reason": payload.reason},
        key=payload.idempotency_key,
        digest=digest,
    )


def write_worklog(
    session: Session,
    actor: SupportActor,
    ticket: SupportTicket,
    payload: AgentWorklog,
    settings: Settings,
) -> SupportEntry:
    from app.services.support_files import bind_files, load_upload_session

    actor.require_work()
    if not actor.internal:
        raise SupportError("forbidden", "处理记录需要处理权限", 403)
    digest = request_hash("worklog", {"ticket_id": ticket.id, **payload.model_dump(mode="json")})
    previous = replay(session, actor, ticket, payload.idempotency_key, digest)
    if previous is not None:
        return previous
    check_revision(ticket, payload.expected_revision)
    if actor.kind == "agent" and ticket.handler_key != actor.key:
        raise SupportError("claim_required", "请先领取反馈，或由管理员转派", 409)
    if ticket.status in {"resolved", "closed"}:
        raise SupportError("invalid_transition", "请先重开反馈", 409)
    if payload.next_status == "pending_verification" and (
        not payload.public_summary or not payload.public_verification or not payload.verification
    ):
        raise SupportError("resolution_required", "请填写公开处理说明、验收方法和实际验证结果", 422)
    if payload.next_status == "needs_info" and not payload.public_summary:
        raise SupportError("question_required", "请填写需要提交人补充的信息", 422)
    if (
        payload.next_status is not None
        and payload.next_status != ticket.status
        and payload.next_status not in allowed_transitions(actor, ticket)
    ):
        raise SupportError("invalid_transition", "当前阶段不支持该处理结果", 409)
    entry = add_entry(
        session,
        ticket,
        actor,
        kind="worklog",
        body=payload.summary,
        visibility="internal",
        data=payload.model_dump(mode="json", exclude={"idempotency_key", "expected_revision"}),
        key=payload.idempotency_key,
        digest=digest,
    )
    if payload.upload_session_id:
        upload = load_upload_session(session, actor, payload.upload_session_id, lock=True)
        bind_files(session, actor, upload, ticket, entry, payload.attachment_ids, settings)
        upload.result_entry_id, upload.request_hash = entry.id, digest
    elif payload.attachment_ids:
        raise SupportError("upload_session_required", "附件需要对应上传会话", 422)
    touch(ticket, public=payload.next_status is not None)
    if payload.next_status is not None:
        before = ticket.status
        ticket.status = payload.next_status
        if payload.next_status == "pending_verification":
            ticket.resolution = {
                "public_summary": payload.public_summary,
                "verification_steps": payload.public_verification,
                "release_status": payload.release_status,
                "worklog_id": entry.id,
            }
        add_entry(
            session,
            ticket,
            actor,
            kind="transition",
            body=payload.public_summary or STATUS_LABELS[ticket.status],
            data={"from": before, "to": ticket.status, "resolution": public_resolution(ticket)},
        )
    session.flush()
    return entry


def entry_data(entry: SupportEntry, actor: SupportActor) -> dict[str, Any]:
    data = dict(entry.data)
    if not actor.internal:
        keys = {"from", "to", "reason", "handler_name", "fields", "resumed", "resolution"}
        data = {key: value for key, value in data.items() if key in keys}
    return {
        "id": entry.id,
        "kind": entry.kind,
        "visibility": entry.visibility,
        "actor_name": entry.actor_name,
        "actor_kind": entry.actor_key.split(":", 1)[0],
        "body": entry.body,
        "data": data,
        "created_at": entry.created_at,
    }


def ticket_data(
    session: Session, actor: SupportActor, ticket: SupportTicket, *, detail: bool = False
) -> dict[str, Any]:
    from app.services.support_files import attachment_data

    entries_query = select(SupportEntry).where(SupportEntry.ticket_id == ticket.id)
    if not actor.internal:
        entries_query = entries_query.where(SupportEntry.visibility == "public")
    count = session.scalar(select(func.count()).select_from(entries_query.subquery())) or 0
    comment_count = (
        session.scalar(
            select(func.count()).select_from(
                entries_query.where(SupportEntry.kind == "comment").subquery()
            )
        )
        or 0
    )
    can_edit = actor.kind == "admin" or (is_reporter(actor, ticket) and ticket.status == "pending")
    writable = actor.kind != "agent" or (
        actor.permission == "work" and ticket.status in OPEN_STATUSES
    )
    item: dict[str, Any] = {
        "id": ticket.id,
        "ticket_no": number(ticket),
        "title": ticket.title,
        "issue_type": ticket.issue_type,
        "module": ticket.module,
        "visibility": ticket.visibility,
        "status": ticket.status,
        "priority": ticket.priority,
        "revision": ticket.revision,
        "reporter_name": ticket.reporter_name
        if ticket.reporter_account_id is not None or ticket.creator_key.startswith("admin:")
        else "已注销成员",
        "handler_name": ticket.handler_name,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at if actor.internal else ticket.public_updated_at,
        "reply_count": comment_count,
        "entry_count": count,
        "permissions": {
            "edit": can_edit,
            "reply": writable and ticket.status != "closed",
            "internal": actor.internal,
            "claim": actor.internal
            and writable
            and ticket.handler_key in {None, actor.key}
            and ticket.status in {"pending", "processing", "needs_info"},
            "worklog": actor.internal
            and writable
            and (actor.kind == "admin" or ticket.handler_key == actor.key)
            and ticket.status not in {"resolved", "closed"},
            "visibility": actor.kind == "admin" or is_reporter(actor, ticket),
            "publish": can_publish(actor, ticket),
            "assign": actor.kind == "admin",
            "transitions": allowed_transitions(actor, ticket),
            "export": actor.internal,
        },
    }
    if actor.internal or is_reporter(actor, ticket):
        deliveries = list(
            session.scalars(
                select(SupportNotificationDelivery).where(
                    SupportNotificationDelivery.ticket_id == ticket.id
                )
            )
        )
        item["notification_statuses"] = {
            state: sum(row.status == state for row in deliveries)
            for state in sorted({row.status for row in deliveries})
        }
    if detail:
        entries = list(
            session.scalars(entries_query.order_by(SupportEntry.created_at, SupportEntry.id))
        )
        files_query = select(SupportAttachment).where(
            SupportAttachment.ticket_id == ticket.id,
            SupportAttachment.deleted_at.is_(None),
            SupportAttachment.entry_id.in_([entry.id for entry in entries]),
        )
        item.update(
            description=ticket.description,
            reproduction=ticket.reproduction,
            expected_result=ticket.expected_result,
            actual_result=ticket.actual_result,
            context=visible_context(session, actor, ticket),
            resolution=ticket.resolution if actor.internal else public_resolution(ticket),
            close_reason=ticket.close_reason,
            entries=[entry_data(entry, actor) for entry in entries],
            attachments=[
                attachment_data(row)
                for row in session.scalars(files_query.order_by(SupportAttachment.created_at))
            ],
        )
        if ticket.duplicate_ticket_id:
            target = session.scalar(
                select(SupportTicket).where(
                    SupportTicket.id == ticket.duplicate_ticket_id, ticket_scope(actor)
                )
            )
            if target is not None:
                item["duplicate"] = {"ticket_no": number(target), "title": target.title}
    return item


def list_tickets(
    session: Session,
    actor: SupportActor,
    *,
    view: str,
    q: str = "",
    status: str | None = None,
    issue_type: str | None = None,
    module: str | None = None,
    priority: str | None = None,
    reporter_id: int | None = None,
    handler_key: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    query = select(SupportTicket).where(ticket_scope(actor))
    if actor.kind == "member":
        if view == "mine":
            query = query.where(SupportTicket.reporter_account_id == actor.account_id)
        else:
            query = query.where(SupportTicket.visibility == "public")
    if status == "open":
        query = query.where(SupportTicket.status.in_(OPEN_STATUSES))
    elif status:
        query = query.where(SupportTicket.status == status)
    for column, value in [
        (SupportTicket.issue_type, issue_type),
        (SupportTicket.module, module),
        (SupportTicket.priority, priority),
    ]:
        if value:
            query = query.where(column == value)
    if reporter_id is not None and actor.internal:
        query = query.where(SupportTicket.reporter_account_id == reporter_id)
    if handler_key and actor.internal:
        escaped_handler = handler_key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(
            or_(
                SupportTicket.handler_key == handler_key,
                SupportTicket.handler_name.ilike(f"%{escaped_handler}%", escape="\\"),
            )
        )
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses: list[ColumnElement[bool]] = [
            SupportTicket.title.ilike(f"%{escaped}%", escape="\\"),
            SupportTicket.description.ilike(f"%{escaped}%", escape="\\"),
        ]
        match = re.fullmatch(r"FB-0*(\d{1,18})", q.upper())
        if match:
            clauses.append(SupportTicket.number == int(match.group(1)))
        query = query.where(or_(*clauses))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = (
        SupportTicket.public_updated_at.desc()
        if actor.kind == "member"
        else SupportTicket.priority.asc()
    )
    rows = session.scalars(
        query.order_by(order, SupportTicket.updated_at.desc(), SupportTicket.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return {
        "items": [ticket_data(session, actor, row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def support_stats(session: Session, actor: SupportActor) -> dict[str, int]:
    actor.require_admin()
    result = {
        state: int(value)
        for state, value in session.execute(
            select(SupportTicket.status, func.count()).group_by(SupportTicket.status)
        )
    }
    result["notification_errors"] = int(
        session.scalar(
            select(func.count(func.distinct(SupportNotificationDelivery.ticket_id))).where(
                SupportNotificationDelivery.status.in_(["failed", "unknown", "blocked"])
            )
        )
        or 0
    )
    return result
