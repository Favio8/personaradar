"""Server-owned previews and durable, idempotent hot-card receipts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal
from app.core.config import Settings
from app.core.redis import get_redis
from app.db.models import (
    AdminAuditLog,
    FeishuChat,
    HotDelivery,
    HotRankingSnapshot,
    MemberAccount,
    NewsItem,
)
from app.services.cards import escape_markdown, markdown_link
from app.services.hot_projection import (
    checkpoint_map,
    coverage_complete,
    group_observations,
    input_version,
    load_observations,
    visible_hot_scope,
)
from app.services.hot_rankings import _aware, compute_event_heat, rank_events
from app.services.topics import Principal, actor_key, target_options


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def card_hash(card: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(card, sort_keys=True, default=str).encode()).hexdigest()


def _target_scope(session: Session, target_type: str, target_id: str) -> list[int]:
    options = target_options(session)
    allowed = options["chats" if target_type == "chat" else "users"]
    if not any(row["id"] == target_id for row in allowed):
        raise HTTPException(409, "接收群或成员已停用，请重新预览")
    return visible_hot_scope(session, target_id if target_type == "user" else None)


def approval_version(
    session: Session,
    owner_key: str,
    target_type: str,
    target_id: str,
    approved: list[int],
    settings: Settings,
) -> str:
    sender = (
        visible_hot_scope(session, owner_key.removeprefix("member:"))
        if owner_key.startswith("member:")
        else visible_hot_scope(session)
    )
    target = _target_scope(session, target_type, target_id)
    if owner_key.startswith("member:"):
        enabled = session.scalar(
            select(MemberAccount.id).where(
                MemberAccount.open_id == owner_key.removeprefix("member:"),
                MemberAccount.enabled.is_(True),
            )
        )
        if enabled is None:
            raise HTTPException(409, "发送账号已停用")
    rows = load_observations(
        session,
        sorted(set(sender) & set(target)),
        datetime.now(UTC),
        item_ids=approved,
        settings=settings,
    )
    if {r.item_id for r in rows} != set(approved):
        raise HTTPException(409, "来源或订阅已改变，请重新预览")
    items = session.execute(
        select(NewsItem.id, NewsItem.content_hash, NewsItem.event_fact_id)
        .where(NewsItem.id.in_(approved))
        .order_by(NewsItem.id)
    ).all()
    return card_hash(
        {
            "items": list(map(tuple, items)),
            "sender": sender,
            "target": target,
            "aliases": settings.hot_publisher_aliases,
        }
    )


def build_card(
    entries: list[dict[str, Any]],
    reports: dict[str, list[Any]],
    settings: Settings,
    now: datetime,
    target_type: str,
) -> dict[str, Any]:
    elements: list[dict[str, Any]] = []
    for entry in entries[:5]:
        event = str(entry["event_id"])
        rows = reports[event]
        lines = [
            f"**{entry['rank']}. {escape_markdown(str(entry['title']))}**",
            f"热度 {entry['heat_index']} · {entry['source_count']} 个来源 · "
            + (
                f"六小时变化 {entry['trend_pct']}%"
                if entry.get("trend_pct") is not None
                else "历史不足，暂不比较"
            ),
            escape_markdown(str(entry["summary"])),
        ]
        for report in rows[:3]:
            label = "AIHOT" if report.provider == "aihot" else report.source_name
            lines.append(markdown_link(label, report.url))
            if report.original_url:
                lines.append(markdown_link("原文", report.original_url))
        url = f"{settings.admin_frontend_url.rstrip('/')}/portal/hot/events/{event}"
        lines.append(markdown_link("查看事件详情", url))
        elements.append({"tag": "markdown", "content": "\n".join(lines)})
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": (
                        f"{'群官方源热点' if target_type == 'chat' else '个人订阅热点'} · "
                        f"计算时间 {now.astimezone(ZoneInfo('Asia/Shanghai')).isoformat()}；"
                        "48小时窗口，24小时半衰期。"
                    ),
                }
            ],
        }
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"tag": "plain_text", "content": "Research Radar 热点榜"},
        },
        "elements": elements,
    }


def preview_hot_delivery(
    session: Session,
    principal: Principal,
    *,
    snapshot_id: str,
    event_ids: list[str],
    targets: list[dict[str, str]],
    settings: Settings,
    redis: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    if not settings.hot_ranking_enabled:
        raise HTTPException(409, "热点榜已停用")
    redis = redis or get_redis()
    owner = actor_key(principal)
    sender = visible_hot_scope(
        session, principal.open_id if isinstance(principal, MemberPrincipal) else None
    )
    snapshot = session.get(HotRankingSnapshot, snapshot_id)
    if (
        snapshot is None
        or set(snapshot.feed_ids) != set(sender)
        or snapshot.input_version != input_version(session, sender, settings)
        or now - _aware(snapshot.computed_at)
        > timedelta(minutes=settings.hot_ranking_stale_minutes)
    ):
        raise HTTPException(409, "榜单或订阅已变化，请刷新后重新预览")
    allowed_events = {str(row["event_id"]) for row in snapshot.entries}
    if not set(event_ids) <= allowed_events:
        raise HTTPException(409, "只能发送当前榜单中已选择的事件")
    payloads = []
    seen = set()
    for target in targets:
        kind, target_id = target["target_type"], target["target_id"]
        if (kind, target_id) in seen:
            continue
        seen.add((kind, target_id))
        if isinstance(principal, MemberPrincipal) and (
            kind != "user" or target_id != principal.open_id
        ):
            raise HTTPException(403, "学生只能私发给自己")
        feeds = sorted(set(sender) & set(_target_scope(session, kind, target_id)))
        rows = load_observations(
            session, feeds, now, str(snapshot.filter.get("category") or "all"), settings=settings
        )
        grouped = {
            key: values for key, values in group_observations(rows).items() if key in event_ids
        }
        comparable = coverage_complete(checkpoint_map(session, feeds, settings, now), feeds, now)
        entries = rank_events(
            grouped,
            now,
            comparable=comparable,
            limit=5,
            previous={
                event: compute_event_heat(values, now - timedelta(hours=6))
                for event, values in grouped.items()
            }
            if comparable
            else None,
        )
        if not entries:
            raise HTTPException(409, "该接收范围内没有至少两个来源的已选事件，不能发送")
        included = {str(row["event_id"]) for row in entries}
        approved = sorted({r.item_id for key in included for r in grouped[key]})
        version = approval_version(session, owner, kind, target_id, approved, settings)
        card = build_card(entries, grouped, settings, now, kind)
        payloads.append(
            {
                "target_type": kind,
                "target_id": target_id,
                "event_ids": sorted(included),
                "approved_item_ids": approved,
                "source_version": version,
                "card": card,
                "card_hash": card_hash(card),
                "entries": entries,
                "excluded_event_ids": sorted(set(event_ids) - included),
            }
        )
    token = str(uuid4())
    preview = {
        "owner_key": owner,
        "snapshot_id": snapshot_id,
        "targets": payloads,
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
    }
    try:
        redis.set(f"hot:preview:{token_hash(token)}", json.dumps(preview), ex=600)
    except Exception:
        raise HTTPException(503, "预览服务暂不可用") from None
    return {
        "preview_token": token,
        "expires_at": preview["expires_at"],
        "targets": [
            {
                "target_type": t["target_type"],
                "target_id": t["target_id"],
                "card": t["card"],
                "entries": t["entries"],
                "excluded_event_ids": t["excluded_event_ids"],
            }
            for t in payloads
        ],
    }


def create_hot_deliveries(
    session: Session,
    *,
    owner_key: str,
    client_request_id: str,
    preview_token: str,
    settings: Settings,
    redis: Any = None,
) -> list[HotDelivery]:
    if not settings.hot_ranking_enabled:
        raise HTTPException(409, "热点榜已停用")
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(72919042)"))
    existing = list(
        session.scalars(
            select(HotDelivery).where(
                HotDelivery.owner_key == owner_key,
                HotDelivery.client_request_id == client_request_id,
            )
        )
    )
    if existing:
        if any(row.preview_token_hash != token_hash(preview_token) for row in existing):
            raise HTTPException(409, "幂等请求编号已用于另一份预览")
        return existing
    consumed = session.scalar(
        select(HotDelivery.id)
        .where(HotDelivery.preview_token_hash == token_hash(preview_token))
        .limit(1)
    )
    if consumed:
        raise HTTPException(409, "预览已用于发送，请勿更换幂等请求编号")
    redis = redis or get_redis()
    try:
        raw = redis.get(f"hot:preview:{token_hash(preview_token)}")
    except Exception:
        raise HTTPException(503, "预览服务暂不可用") from None
    if not raw:
        raise HTTPException(409, "预览已过期，请重新预览")
    preview = json.loads(raw)
    if preview["owner_key"] != owner_key:
        raise HTTPException(403, "不能使用他人的发送预览")
    rows = []
    for target in preview["targets"]:
        version = approval_version(
            session,
            owner_key,
            target["target_type"],
            target["target_id"],
            target["approved_item_ids"],
            settings,
        )
        if version != target["source_version"] or card_hash(target["card"]) != target["card_hash"]:
            raise HTTPException(409, "内容已变化，请重新预览")
        row = HotDelivery(
            owner_key=owner_key,
            client_request_id=client_request_id,
            preview_token_hash=token_hash(preview_token),
            target_type=target["target_type"],
            target_id=target["target_id"],
            event_ids=target["event_ids"],
            approved_item_ids=target["approved_item_ids"],
            card_snapshot=target["card"],
            source_version=version,
            status="queued",
        )
        session.add(row)
        rows.append(row)
    session.flush()
    return rows


def deliver_hot_card(
    session: Session,
    delivery_id: str,
    settings: Settings,
    *,
    client: Any = None,
    limiter: Any = None,
    now: datetime | None = None,
) -> str:
    from app.services.feishu_service import FeishuApiError, FeishuService, FeishuTransportError
    from app.services.night_queue import is_night, min_interval_seconds, next_silence_end
    from app.services.rate_limiter import SlidingWindowLimiter

    now = now or datetime.now(UTC)
    row = session.scalar(select(HotDelivery).where(HotDelivery.id == delivery_id).with_for_update())
    if row is None:
        return "missing"
    if row.status not in {"queued", "deferred"}:
        return row.status
    if row.next_attempt_at and _aware(row.next_attempt_at) > now:
        return row.status
    try:
        if not settings.hot_ranking_enabled:
            raise HTTPException(409, "热点榜已停用")
        version = approval_version(
            session, row.owner_key, row.target_type, row.target_id, row.approved_item_ids, settings
        )
        if version != row.source_version:
            raise HTTPException(409, "内容已变化，请重新预览")
    except HTTPException as exc:
        row.status, row.error = "cancelled", str(exc.detail)
        session.commit()
        return row.status
    chat = (
        session.scalar(select(FeishuChat).where(FeishuChat.chat_id == row.target_id))
        if row.target_type == "chat"
        else None
    )
    if chat is not None and is_night(chat, now=now):
        row.status, row.next_attempt_at, row.error = (
            "deferred",
            next_silence_end(chat, now=now),
            "群静默时段",
        )
        session.commit()
        return row.status
    try:
        limiter = limiter or SlidingWindowLimiter(get_redis())
        allowed, wait = limiter.allow(
            f"hot:{row.target_type}:{row.target_id}", window=min_interval_seconds(chat)
        )
    except Exception:
        allowed, wait = False, 60
    if not allowed:
        row.status, row.next_attempt_at, row.error = (
            "deferred",
            now + timedelta(seconds=wait),
            "发送限流，稍后继续",
        )
        session.commit()
        return row.status
    row.status, row.error = "sending", None
    row.attempts += 1
    session.add(
        AdminAuditLog(
            actor=row.owner_key,
            action="hot_send_attempt",
            resource_type="hot_delivery",
            resource_id=row.id,
            after_data={"attempt": row.attempts, "target_type": row.target_type},
        )
    )
    card, target_id, target_type = dict(row.card_snapshot), row.target_id, row.target_type
    session.commit()
    try:
        client = client or FeishuService(settings, max_attempts=1)
        message_id = (
            client.send_card(target_id, card, request_id=delivery_id)
            if target_type == "chat"
            else client.send_card_to_user(target_id, card, request_id=delivery_id)
        )
        row.status, row.message_id = ("sent" if message_id else "unknown"), message_id
        if not message_id:
            row.error = "未取得发送收据，需核验，不自动重发"
    except FeishuTransportError:
        row.status, row.error = "unknown", "发送结果未知，需核验飞书收据，不自动重发"
    except FeishuApiError as exc:
        row.status, row.error = "failed", "飞书明确拒绝，请检查机器人权限后重试"
        if getattr(exc, "retryable", False) and row.attempts < 3:
            row.status, row.error = "deferred", "飞书明确限流，稍后以相同发送标识重试"
            row.next_attempt_at = now + timedelta(seconds=60 * row.attempts)
    except Exception:
        row.status, row.error = "unknown", "发送结果未知，需核验飞书收据，不自动重发"
    session.add(
        AdminAuditLog(
            actor=row.owner_key,
            action="hot_send_result",
            resource_type="hot_delivery",
            resource_id=row.id,
            after_data={
                "attempt": row.attempts,
                "status": row.status,
                "message_id": row.message_id,
            },
        )
    )
    session.commit()
    return row.status
