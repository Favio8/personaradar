"""Night silence helpers and deferred push queue."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import FeishuChat, NightQueue

logger = logging.getLogger(__name__)

DEFAULT_NIGHT_START = "22:00"
DEFAULT_NIGHT_END = "08:00"
DEFAULT_MIN_INTERVAL_MINUTES = 5

PUSH_MODE_GROUP = "group"
PUSH_MODE_DIRECT = "direct"


def push_mode(chat: FeishuChat | None) -> str:
    """Delivery mode from push_config: group card (default) or direct messages."""
    if chat is None:
        return PUSH_MODE_GROUP
    config = chat.push_config or {}
    raw = str(config.get("push_mode") or PUSH_MODE_GROUP).strip().lower()
    return PUSH_MODE_DIRECT if raw == PUSH_MODE_DIRECT else PUSH_MODE_GROUP


def news_push_mode(chat: FeishuChat | None) -> str:
    """News delivery mode, stored separately from paper ``push_mode``."""
    if chat is None:
        return PUSH_MODE_GROUP
    config = chat.push_config or {}
    raw = str(config.get("news_push_mode") or PUSH_MODE_GROUP).strip().lower()
    return PUSH_MODE_DIRECT if raw == PUSH_MODE_DIRECT else PUSH_MODE_GROUP


def realtime_enabled_for_chat(chat: FeishuChat | None) -> bool:
    """Daytime realtime push gate from push_config; missing key defaults to enabled."""
    if chat is None:
        return True
    config = chat.push_config or {}
    return config.get("realtime_enabled", True) is not False


def _night_config(chat: FeishuChat) -> dict[str, object]:
    config = chat.push_config or {}
    night = config.get("night_silence")
    if not isinstance(night, dict):
        night = {}
    return night


def min_interval_seconds(chat: FeishuChat | None) -> int:
    if chat is None:
        return DEFAULT_MIN_INTERVAL_MINUTES * 60
    config = chat.push_config or {}
    raw = config.get("min_interval_minutes", DEFAULT_MIN_INTERVAL_MINUTES)
    try:
        minutes = int(str(raw))
    except (TypeError, ValueError):
        minutes = DEFAULT_MIN_INTERVAL_MINUTES
    return max(minutes, 1) * 60


def _parse_hhmm(value: object, default: str) -> tuple[int, int]:
    text = str(value or default)
    try:
        hour_s, minute_s = text.split(":", 1)
        return int(hour_s), int(minute_s)
    except (TypeError, ValueError):
        hour_s, minute_s = default.split(":")
        return int(hour_s), int(minute_s)


def _chat_tz(chat: FeishuChat) -> ZoneInfo:
    name = chat.timezone or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def is_night(chat: FeishuChat, *, now: datetime | None = None) -> bool:
    """True when local time is inside the chat's night silence window."""
    night = _night_config(chat)
    if night.get("enabled", True) is False:
        return False

    tz = _chat_tz(chat)
    current = now.astimezone(tz) if now is not None else datetime.now(tz)
    start_h, start_m = _parse_hhmm(night.get("start"), DEFAULT_NIGHT_START)
    end_h, end_m = _parse_hhmm(night.get("end"), DEFAULT_NIGHT_END)

    cur = current.hour * 60 + current.minute
    start = start_h * 60 + start_m
    end = end_h * 60 + end_m
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    # Cross-midnight, e.g. 22:00–08:00
    return cur >= start or cur < end


def next_silence_end(chat: FeishuChat, *, now: datetime | None = None) -> datetime:
    """UTC timestamp when night silence ends (next end boundary)."""
    night = _night_config(chat)
    tz = _chat_tz(chat)
    current = now.astimezone(tz) if now is not None else datetime.now(tz)
    end_h, end_m = _parse_hhmm(night.get("end"), DEFAULT_NIGHT_END)
    scheduled = current.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
    if scheduled <= current:
        scheduled += timedelta(days=1)
    return scheduled.astimezone(UTC)


class NightQueueService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_chat(self, chat_id: str) -> FeishuChat | None:
        return self.session.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))

    def enqueue(
        self,
        chat_id: str,
        job_id: str | None,
        message_type: str = "daily_digest",
        payload: dict[str, object] | None = None,
    ) -> NightQueue:
        chat = self.get_chat(chat_id)
        if chat is None:
            raise ValueError(f"chat not found: {chat_id}")

        # Dedupe: one pending entry per job+chat
        if job_id:
            existing = self.session.scalar(
                select(NightQueue).where(
                    NightQueue.chat_id == chat_id,
                    NightQueue.job_id == job_id,
                    NightQueue.sent_at.is_(None),
                )
            )
            if existing is not None:
                return existing

        entry = NightQueue(
            chat_id=chat_id,
            job_id=job_id,
            message_type=message_type,
            payload=payload or {},
            scheduled_at=next_silence_end(chat),
        )
        self.session.add(entry)
        self.session.flush()
        return entry

    def dequeue_due(self, *, limit: int = 20) -> list[NightQueue]:
        now = datetime.now(UTC)
        return list(
            self.session.scalars(
                select(NightQueue)
                .where(
                    NightQueue.scheduled_at <= now,
                    NightQueue.sent_at.is_(None),
                )
                .order_by(NightQueue.scheduled_at.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )

    def mark_sent(self, entry_id: int) -> None:
        entry = self.session.get(NightQueue, entry_id)
        if entry is not None:
            entry.sent_at = datetime.now(UTC)
            self.session.flush()
