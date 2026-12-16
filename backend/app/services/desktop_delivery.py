"""Personal desktop delivery preferences and a durable local inbox."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field, ValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import DesktopNotice, NewsFeed

logger = logging.getLogger(__name__)
SECTION = "desktop_delivery"
FEISHU_META_SECTION = "feishu_meta"
DAILY_FEED = "https://aidaily.fyi/zh/feed.xml"
PRESET_FEEDS = {"https://aihot.news/feed.xml", DAILY_FEED}


class ArchiveRule(BaseModel):
    direction_id: int = Field(gt=0)
    collection_key: str = Field(min_length=1, max_length=64)
    library_id: str = Field(min_length=1, max_length=64)
    mode: Literal["local", "web"]


class DeliveryInput(BaseModel):
    news_enabled: bool = False
    news_time: str = Field(default="10:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    realtime: bool = False
    audience: Literal["profile", "subscriptions", "followed_topics"] = "subscriptions"
    paper_desktop: bool = False
    news_desktop: bool = False
    paper_feishu: bool = True
    manual_scan_feishu: bool = False
    news_feishu: bool = True
    realtime_feishu: bool = False
    reminder_style: Literal["system", "overlay"] = "overlay"
    paper_directions: list[int] = Field(default_factory=list, max_length=20)
    paper_history_days: Literal[0, 3, 7, 14, 30] = 7
    archive_rule: ArchiveRule | None = None


class DeliveryPreferences(DeliveryInput):
    news_enabled_since: AwareDatetime | None = None
    realtime_since: AwareDatetime | None = None
    feishu_news_since: AwareDatetime | None = None
    feishu_realtime_since: AwareDatetime | None = None


class FeishuConnectionMeta(BaseModel):
    """Non-secret display and delivery observability metadata for personal Feishu."""

    auth_source: Literal["none", "qr", "manual_app", "webhook"] = "none"
    bot_name: str = ""
    connected_at: AwareDatetime | None = None
    last_test_at: AwareDatetime | None = None
    last_test_ok: bool | None = None
    last_test_detail: str = ""
    last_delivery_at: AwareDatetime | None = None
    last_delivery_kind: str = ""
    last_delivery_status: str = ""
    last_delivery_error_code: str = ""
    last_delivery_message_id: str = ""


def read_feishu_meta(settings: Settings) -> FeishuConnectionMeta:
    from app.core.workspace_settings import read_workspace_preferences

    raw = read_workspace_preferences(settings, FEISHU_META_SECTION)
    if not raw:
        return FeishuConnectionMeta()
    try:
        return FeishuConnectionMeta.model_validate(raw)
    except ValidationError:
        logger.warning("Feishu connection metadata could not be validated")
        return FeishuConnectionMeta()


def write_feishu_meta(settings: Settings, meta: FeishuConnectionMeta) -> FeishuConnectionMeta:
    from app.core.workspace_settings import write_workspace_preferences

    write_workspace_preferences(settings, FEISHU_META_SECTION, meta.model_dump(mode="json"))
    return meta


def record_feishu_delivery_status(
    settings: Settings,
    *,
    kind: str,
    status: str,
    error_code: str = "",
    message_id: str = "",
    at: datetime | None = None,
) -> None:
    if not settings.single_user_mode:
        return
    try:
        from app.core.workspace_settings import update_workspace_preferences

        def _mutate(raw: dict[str, object]) -> dict[str, object]:
            try:
                current = (
                    FeishuConnectionMeta.model_validate(raw) if raw else FeishuConnectionMeta()
                )
            except ValidationError:
                current = FeishuConnectionMeta()
            updated = current.model_copy(
                update={
                    "last_delivery_at": at or datetime.now(UTC),
                    "last_delivery_kind": kind[:32],
                    "last_delivery_status": status[:32],
                    "last_delivery_error_code": error_code[:64],
                    "last_delivery_message_id": message_id[:128],
                }
            )
            return updated.model_dump(mode="json")

        update_workspace_preferences(settings, FEISHU_META_SECTION, _mutate)
    except Exception:
        logger.warning("Could not persist Feishu delivery receipt metadata", exc_info=True)


def read_delivery(settings: Settings) -> DeliveryPreferences:
    from app.core.workspace_settings import read_workspace_preferences

    target = settings.workspace_settings_dir / f"{SECTION}.json"
    if not target.exists():
        from app.services.daily_scan import read_preferences

        legacy = read_preferences(settings)
        return DeliveryPreferences(news_enabled=legacy.enabled and legacy.include_news)
    raw = read_workspace_preferences(settings, SECTION)
    if not raw:
        return DeliveryPreferences()
    try:
        return DeliveryPreferences.model_validate(raw)
    except ValidationError:
        logger.warning("Desktop delivery preferences could not be validated")
        return DeliveryPreferences()


def ensure_daily_feed(session: Session) -> None:
    session.execute(
        insert(NewsFeed)
        .values(
            url=DAILY_FEED,
            name="AI 日报",
            homepage="https://aidaily.fyi/zh",
            source_kind="official_rss",
            visibility="official",
            enabled=True,
        )
        .on_conflict_do_nothing(index_elements=[NewsFeed.url])
    )


def record_notice(
    session: Session,
    key: str,
    kind: str,
    title: str,
    body: str,
    items: list[dict[str, object]],
    *,
    desktop: bool,
) -> None:
    session.execute(
        insert(DesktopNotice)
        .values(
            dedupe_key=key,
            kind=kind,
            title=title[:160],
            body=body[:360],
            items=items[:20],
            desktop_claimed_at=None if desktop else datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=[DesktopNotice.dedupe_key])
    )


def notice_payload(row: DesktopNotice) -> dict[str, object]:
    return {
        "id": row.id,
        "kind": row.kind,
        "title": row.title,
        "body": row.body,
        "items": row.items,
        "created_at": row.created_at,
        "read_at": row.read_at,
    }


def claim_notices(session: Session, prefs: DeliveryPreferences) -> list[dict[str, object]]:
    kinds = ["test"]
    if prefs.paper_desktop:
        kinds.append("papers")
    if prefs.news_desktop:
        if prefs.news_enabled:
            kinds.append("news")
        if prefs.realtime:
            kinds.append("realtime")
    now = datetime.now(UTC)
    rows = list(
        session.scalars(
            select(DesktopNotice)
            .where(
                DesktopNotice.kind.in_(kinds),
                DesktopNotice.desktop_claimed_at.is_(None),
                or_(
                    DesktopNotice.desktop_lease_until.is_(None),
                    DesktopNotice.desktop_lease_until <= now,
                ),
                DesktopNotice.read_at.is_(None),
                DesktopNotice.created_at >= now - timedelta(hours=1),
            )
            .order_by(DesktopNotice.id)
        .limit(100)
            .with_for_update(skip_locked=True)
        )
    )
    token = uuid4().hex
    result = [
        {**notice_payload(row), "reminder_style": prefs.reminder_style, "lease_token": token}
        for row in rows
    ]
    for row in rows:
        row.desktop_lease_token = token
        row.desktop_lease_until = now + timedelta(seconds=45)
    session.commit()
    return result


def acknowledge_notices(session: Session, token: str, ids: list[int]) -> None:
    session.execute(
        update(DesktopNotice)
        .where(
            DesktopNotice.id.in_(ids),
            DesktopNotice.desktop_lease_token == token,
            DesktopNotice.desktop_claimed_at.is_(None),
        )
        .values(
            desktop_claimed_at=datetime.now(UTC),
            desktop_lease_token=None,
            desktop_lease_until=None,
        )
    )
    session.commit()
