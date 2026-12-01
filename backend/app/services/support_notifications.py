"""Persistent, receipt-based feedback delivery through the existing bot."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import MemberAccount, MemberProfile
from app.db.models_support import (
    SupportAttachment,
    SupportEntry,
    SupportNotificationDelivery,
    SupportNotificationSettings,
    SupportTicket,
)
from app.schemas.support import NotificationSettingsRequest, SupportError
from app.services.feishu_service import FeishuApiError, FeishuService, FeishuTransportError
from app.services.member_names import resolve_display_names
from app.services.support_auth import SupportActor, audit
from app.services.support_tickets import STATUS_LABELS, TYPE_LABELS, number

EVENT_LABELS = {
    "created": "收到新反馈",
    "comment": "反馈有新回复",
    "transition": "反馈进度更新",
    "assignment": "反馈已受理",
    "forward": "转发反馈",
    "test": "反馈通知测试",
}


def settings_data(session: Session) -> dict[str, Any]:
    row = session.get(SupportNotificationSettings, 1)
    return {
        "enabled": row.enabled if row else False,
        "recipient_open_id": row.recipient_open_id if row else None,
        "recipient_name": row.recipient_name if row else None,
        "revision": row.revision if row else 0,
        "last_test": row.last_test if row else {},
    }


def locked_settings(session: Session) -> SupportNotificationSettings:
    session.execute(
        insert(SupportNotificationSettings)
        .values(id=1, enabled=False, revision=0, last_test={})
        .on_conflict_do_nothing()
    )
    row = session.scalar(
        select(SupportNotificationSettings)
        .where(SupportNotificationSettings.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    return row


def validate_open_id(value: str) -> str:
    if not re.fullmatch(r"ou_[A-Za-z0-9_-]{1,125}", value):
        raise SupportError("invalid_open_id", "请填写当前机器人的用户 open_id（ou_ 开头）", 422)
    return value


def update_settings(
    session: Session, actor: SupportActor, payload: NotificationSettingsRequest
) -> SupportNotificationSettings:
    actor.require_admin()
    target = (
        validate_open_id(payload.recipient_open_id.strip()) if payload.recipient_open_id else None
    )
    if payload.enabled and not target:
        raise SupportError("recipient_required", "启用通知时请选择接收人", 422)
    row = locked_settings(session)
    if row.revision != payload.expected_revision:
        raise SupportError("revision_conflict", "通知设置已更新，请刷新后再保存", 409)
    account = (
        session.scalar(select(MemberAccount).where(MemberAccount.open_id == target))
        if target
        else None
    )
    names = (
        resolve_display_names(session, [(target, account.display_name if account else None)])
        if target
        else {}
    )
    row.enabled, row.recipient_open_id = payload.enabled, target
    row.recipient_name = names.get(target, "手动配置接收人") if target else None
    row.revision += 1
    row.updated_by = actor.key
    audit(
        session,
        actor,
        "support_notification_settings",
        "1",
        {"enabled": row.enabled, "recipient_open_id": target, "revision": row.revision},
    )
    return row


def list_recipients(session: Session) -> list[dict[str, Any]]:
    accounts = list(session.scalars(select(MemberAccount).where(MemberAccount.enabled.is_(True))))
    profiles = list(session.scalars(select(MemberProfile).where(MemberProfile.enabled.is_(True))))
    explicit = {row.open_id: row.display_name for row in accounts}
    account_ids = {row.open_id: row.id for row in accounts}
    ids = list(
        dict.fromkeys([*[row.open_id for row in accounts], *[row.open_id for row in profiles]])
    )
    names = resolve_display_names(session, [(identity, explicit.get(identity)) for identity in ids])
    return sorted(
        [
            {
                "open_id": identity,
                "name": names.get(identity, "未设置姓名"),
                "account_id": account_ids.get(identity),
            }
            for identity in ids
        ],
        key=lambda row: (row["name"], row["open_id"]),
    )


def delivery_data(row: SupportNotificationDelivery) -> dict[str, Any]:
    return {
        "id": row.id,
        "entry_id": row.entry_id,
        "recipient_role": row.recipient_role,
        "status": row.status,
        "recipient_open_id": row.recipient_open_id,
        "config_revision": row.config_revision,
        "request_id": row.request_id,
        "message_id": row.message_id,
        "error_code": row.error_code,
        "error_message": row.error_message,
        "automatic_attempts": row.automatic_attempts,
        "attempts": row.attempts,
        "next_attempt_at": row.next_attempt_at,
        "sent_at": row.sent_at,
        "created_at": row.created_at,
    }


def create_test(session: Session, actor: SupportActor, open_id: str) -> SupportNotificationDelivery:
    actor.require_admin()
    row = SupportNotificationDelivery(
        recipient_role="test", recipient_open_id=validate_open_id(open_id)
    )
    session.add(row)
    session.flush()
    audit(session, actor, "support_notification_test", row.id, {"recipient_open_id": open_id})
    return row


def retry_delivery(
    session: Session, actor: SupportActor, identity: str
) -> SupportNotificationDelivery:
    actor.require_admin()
    row = session.scalar(
        select(SupportNotificationDelivery)
        .where(SupportNotificationDelivery.id == identity)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise SupportError("not_found", "投递记录不存在", 404)
    if row.status == "sent":
        raise SupportError("already_sent", "该事件已有成功回执，可通过转发创建新通知", 409)
    if row.status == "sending" and row.lease_until and row.lease_until > datetime.now(UTC):
        raise SupportError("in_progress", "该投递仍在处理中，请稍后查看回执", 409)
    row.status, row.automatic_attempts, row.next_attempt_at = "pending", 0, None
    row.lease_token, row.lease_until = None, None
    row.error_code, row.error_message = None, None
    audit(session, actor, "support_notification_retry", row.id)
    return row


def build_card(
    ticket: SupportTicket | None,
    entry: SupportEntry | None,
    roles: list[str],
    settings: Settings,
    *,
    attachment_count: int = 0,
) -> dict[str, Any]:
    title = (
        "反馈通知测试"
        if ticket is None
        else f"{number(ticket)} · {EVENT_LABELS.get(entry.kind if entry else '', '反馈进度更新')}"
    )
    elements: list[dict[str, Any]] = []
    if ticket is None:
        content = "这是一条反馈模块验收测试消息，用于确认通知接收账号可达。"
    elif ticket.visibility == "private":
        content = (
            f"私密反馈 {number(ticket)}\n当前状态 {STATUS_LABELS[ticket.status]}\n"
            "请登录后查看获授权的反馈内容。"
        )
    else:
        snippet = (
            entry.body
            if entry and entry.kind not in {"created", "forward"} and entry.body
            else ticket.description
        )[:280]
        content = (
            f"{TYPE_LABELS[ticket.issue_type]} · {ticket.title}\n"
            f"当前状态 {STATUS_LABELS[ticket.status]}\n{snippet}"
            f"\n附件 {attachment_count} 个"
        )
    elements.append({"tag": "div", "text": {"tag": "plain_text", "content": content}})
    if ticket is not None:
        actions = []
        if "reporter" in roles:
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "查看我的反馈"},
                    "url": settings.admin_frontend_url.rstrip("/")
                    + f"/portal/support/{number(ticket)}",
                    "type": "primary",
                }
            )
        if "ops" in roles:
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "后台处理"},
                    "url": f"{settings.admin_frontend_url.rstrip('/')}/support/{number(ticket)}",
                }
            )
        elements.append({"tag": "action", "actions": actions})
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": title}},
        "elements": elements,
    }


def _target(
    session: Session, row: SupportNotificationDelivery, ticket: SupportTicket | None
) -> tuple[str | None, int | None, str]:
    if row.recipient_role == "test":
        return row.recipient_open_id, None, ""
    config = session.scalar(
        select(SupportNotificationSettings)
        .where(SupportNotificationSettings.id == 1)
        .execution_options(populate_existing=True)
    )
    if config is None or not config.enabled:
        return None, config.revision if config else None, "notifications_disabled"
    if row.recipient_role == "ops":
        return config.recipient_open_id, config.revision, "recipient_unconfigured"
    account = (
        session.get(MemberAccount, ticket.reporter_account_id)
        if ticket and ticket.reporter_account_id
        else None
    )
    if account is None or not account.enabled:
        return None, config.revision, "reporter_unavailable"
    return account.open_id, config.revision, ""


def _prepare(
    session: Session, event_id: str, settings: Settings
) -> tuple[list[dict[str, Any]], str]:
    now = datetime.now(UTC)
    entry = session.scalar(
        select(SupportEntry).where(SupportEntry.id == event_id).with_for_update()
    )
    ticket = (
        session.scalar(
            select(SupportTicket)
            .where(SupportTicket.id == entry.ticket_id)
            .execution_options(populate_existing=True)
        )
        if entry
        else None
    )
    query = select(SupportNotificationDelivery)
    query = (
        query.where(SupportNotificationDelivery.entry_id == event_id)
        if entry
        else query.where(
            SupportNotificationDelivery.id == event_id,
            SupportNotificationDelivery.recipient_role == "test",
        )
    )
    rows = list(session.scalars(query.order_by(SupportNotificationDelivery.id).with_for_update()))
    successful: dict[str, tuple[str, datetime | None]] = {}
    for row in rows:
        if row.status == "sent" and row.recipient_open_id and row.message_id:
            successful[row.recipient_open_id] = (row.message_id, row.sent_at)
        for attempt in row.attempts:
            if attempt.get("status") == "sent" and attempt.get("message_id"):
                successful[str(attempt["recipient_open_id"])] = (
                    str(attempt["message_id"]),
                    row.sent_at,
                )
    groups: dict[str, list[SupportNotificationDelivery]] = defaultdict(list)
    for row in rows:
        if row.status == "sending" and row.lease_until and row.lease_until <= now:
            row.status, row.error_code, row.error_message = (
                "unknown",
                "worker_interrupted",
                "发送任务中断，结果待核对",
            )
            row.attempts = [
                {**attempt, "status": "unknown", "error_code": "worker_interrupted"}
                if attempt.get("status") == "sending"
                else attempt
                for attempt in row.attempts
            ]
        if row.status not in {"pending", "retry_wait", "blocked"}:
            continue
        if row.next_attempt_at and row.next_attempt_at > now:
            continue
        target, revision, error = _target(session, row, ticket)
        if not target:
            row.status = "skipped" if error == "reporter_unavailable" else "blocked"
            row.error_code, row.error_message = error, "接收人不可用或通知暂停，请查看通知设置"
            row.next_attempt_at = now + timedelta(minutes=1)
            continue
        row.recipient_open_id, row.config_revision = target, revision
        if target in successful:
            row.status, row.message_id, row.sent_at = "sent", *successful[target]
            row.error_code, row.error_message, row.next_attempt_at = None, None, None
            continue
        groups[target].append(row)
    lease = str(uuid4())
    attachment_count = (
        session.scalar(
            select(func.count())
            .select_from(SupportAttachment)
            .join(SupportEntry, SupportEntry.id == SupportAttachment.entry_id)
            .where(
                SupportAttachment.ticket_id == ticket.id,
                SupportAttachment.deleted_at.is_(None),
                SupportEntry.visibility == "public",
            )
        )
        if ticket
        else 0
    )
    result = []
    for target, group in groups.items():
        request_id = str(uuid5(NAMESPACE_URL, f"research-radar:support:{event_id}:{target}"))
        attempt_id = str(uuid4())
        roles = [row.recipient_role for row in group]
        for row in group:
            row.status, row.lease_token, row.lease_until = (
                "sending",
                lease,
                now + timedelta(minutes=5),
            )
            row.request_id, row.automatic_attempts = request_id, row.automatic_attempts + 1
            row.error_code, row.error_message, row.next_attempt_at = None, None, None
            row.attempts = [
                *row.attempts,
                {
                    "id": attempt_id,
                    "recipient_open_id": target,
                    "config_revision": row.config_revision,
                    "request_id": request_id,
                    "started_at": now.isoformat(),
                    "status": "sending",
                    "visibility": ticket.visibility if ticket else "test",
                },
            ]
        result.append(
            {
                "ids": [row.id for row in group],
                "recipient": target,
                "request_id": request_id,
                "attempt_id": attempt_id,
                "roles": roles,
                "card": build_card(
                    ticket, entry, roles, settings, attachment_count=attachment_count or 0
                ),
            }
        )
    session.commit()
    return result, lease


def _finish(
    session: Session,
    group: dict[str, Any],
    lease: str,
    *,
    message_id: str | None,
    error: Exception | None,
) -> None:
    now = datetime.now(UTC)
    if error is None and message_id:
        state, code, text = "sent", None, None
    elif isinstance(error, FeishuApiError) and not isinstance(error, FeishuTransportError):
        state = "retry_wait" if error.retryable else "failed"
        code, text = "feishu_retryable" if error.retryable else "feishu_rejected", str(error)[:500]
    else:
        state, code, text = "unknown", "transport_unknown", "发送结果尚未确认，请核对后再重试"
    rows = list(
        session.scalars(
            select(SupportNotificationDelivery)
            .where(SupportNotificationDelivery.id.in_(group["ids"]))
            .with_for_update()
        )
    )
    for row in rows:
        attempts = [dict(item) for item in row.attempts]
        for attempt in attempts:
            if attempt.get("id") == group["attempt_id"]:
                attempt.update(
                    status=state,
                    message_id=message_id,
                    error_code=code,
                    finished_at=now.isoformat(),
                )
        row.attempts = attempts
        interrupted_receipt = (
            state == "sent" and row.status == "unknown" and row.error_code == "worker_interrupted"
        )
        if row.lease_token != lease or (row.status != "sending" and not interrupted_receipt):
            continue
        row.status = "failed" if state == "retry_wait" and row.automatic_attempts >= 3 else state
        row.message_id, row.error_code, row.error_message = message_id, code, text
        row.sent_at = now if state == "sent" else None
        row.lease_token, row.lease_until = None, None
        row.next_attempt_at = (
            now + timedelta(seconds=30 if row.automatic_attempts == 1 else 120)
            if row.status == "retry_wait"
            else None
        )
        if row.recipient_role == "test":
            config = locked_settings(session)
            config.last_test = {
                "recipient_open_id": row.recipient_open_id,
                "status": row.status,
                "message_id": message_id,
                "error_code": code,
                "tested_at": now.isoformat(),
            }
    session.commit()


def deliver_event(
    factory: sessionmaker[Session], settings: Settings, event_id: str, *, feishu: Any = None
) -> dict[str, Any]:
    if not settings.support_tickets_enabled:
        return {"status": "disabled", "calls": 0}
    with factory() as session:
        groups, lease = _prepare(session, event_id, settings)
    calls = 0
    for group in groups:
        message_id, error = None, None
        try:
            client = feishu if feishu is not None else FeishuService(settings, max_attempts=1)
            calls += 1
            message_id = client.send_card_to_user(
                group["recipient"], group["card"], request_id=group["request_id"]
            )
        except Exception as exc:
            error = exc
        with factory() as session:
            _finish(session, group, lease, message_id=message_id, error=error)
    return {"status": "processed", "calls": calls, "recipients": len(groups)}


def due_events(session: Session, *, limit: int = 50) -> list[str]:
    now = datetime.now(UTC)
    rows = session.scalars(
        select(SupportNotificationDelivery)
        .where(
            or_(
                (
                    SupportNotificationDelivery.status.in_(["pending", "retry_wait", "blocked"])
                    & (
                        SupportNotificationDelivery.next_attempt_at.is_(None)
                        | (SupportNotificationDelivery.next_attempt_at <= now)
                    )
                ),
                (
                    (SupportNotificationDelivery.status == "sending")
                    & (SupportNotificationDelivery.lease_until <= now)
                ),
            )
        )
        .order_by(SupportNotificationDelivery.created_at)
        .limit(limit)
    )
    return list(dict.fromkeys(row.entry_id or row.id for row in rows))
