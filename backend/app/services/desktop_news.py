"""Refresh subscribed sources and deliver desktop reminders without model ranking."""

import hashlib
import json
import logging
from collections.abc import Generator
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from itertools import islice
from zoneinfo import ZoneInfo

from redis.exceptions import LockError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redis import get_redis
from app.db.models import DesktopNotice, JobRun, JobStatus
from app.services.desktop_delivery import DeliveryPreferences, read_delivery, record_notice
from app.services.desktop_reading import (
    get_news_topics,
    news_identity,
    subscribed_news,
    visible_news,
)
from app.services.jobs import create_job, mark_job_completed
from app.services.news_pipeline import NewsPipelineService
from app.services.safe_http import safe_article_url
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR
from app.services.single_user_feishu import (
    filter_unsent_realtime_feishu_items,
    notify_single_user_news_items,
)

logger = logging.getLogger(__name__)
DAILY_KIND = "desktop_news_digest"


def _slot(settings: Settings, prefs: DeliveryPreferences, now: datetime) -> datetime:
    zone = ZoneInfo(settings.schedule_timezone)
    return datetime.combine(now.astimezone(zone).date(), time.fromisoformat(prefs.news_time), zone)


def _daily_key(slot: datetime) -> str:
    return f"desktop-news:{slot.date().isoformat()}"


def _job(session: Session, key: str) -> JobRun | None:
    return session.scalar(select(JobRun).where(JobRun.dedupe_key == key))


def news_schedule(
    session: Session, settings: Settings, prefs: DeliveryPreferences, now: datetime
) -> dict[str, object]:
    if not prefs.news_enabled:
        return {"next_run_at": None, "status": "disabled"}
    slot = _slot(settings, prefs, now)
    job = _job(session, _daily_key(slot))
    done = job is not None and job.status == JobStatus.COMPLETED
    if done or (prefs.news_enabled_since and slot < prefs.news_enabled_since):
        next_run = slot + timedelta(days=1)
    else:
        next_run = slot
    return {
        "next_run_at": next_run,
        "status": str(job.result.get("desktop_stage") or job.status) if job else "waiting",
        "last_error": job.error if job else None,
    }


def _earlier_alerts(session: Session, now: datetime) -> set[str]:
    return {
        str(item.get("identity") or item.get("id"))
        for notice in session.scalars(
            select(DesktopNotice).where(
                DesktopNotice.kind.in_(("news", "realtime")),
                DesktopNotice.created_at >= now - timedelta(days=2),
            )
        )
        for item in notice.items
        if item.get("desktop_requested")
        or (notice.kind == "realtime" and "desktop_requested" not in item)
    }


def _eligible(
    session: Session,
    prefs: DeliveryPreferences,
    now: datetime,
    *,
    created_since: datetime | None = None,
) -> Generator[dict[str, object], None, None]:
    topics = get_news_topics(session)
    sent = _earlier_alerts(session, now)
    with closing(
        subscribed_news(
            session, now=now, published_since=now - timedelta(days=1), created_since=created_since
        )
    ) as rows:
        for item, feed, state in rows:
            if not visible_news(
                item, state, topics, followed_only=prefs.audience == "followed_topics"
            ):
                continue
            identity = news_identity(item)
            yield {
                "id": item.id,
                "identity": identity,
                "title": item.title[:260],
                "source": feed.name,
                "url": safe_article_url(item.original_url or item.url),
                "already_alerted": identity in sent or str(item.id) in sent,
                "read": bool(state and state.read_at),
                "created_at": item.created_at.isoformat() if item.created_at else None,
            }


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _filter_items_since(
    items: list[dict[str, object]], watermark: datetime | None, *, now: datetime
) -> list[dict[str, object]]:
    if watermark is None:
        return list(items)
    cutoff = _as_utc(watermark)
    now_utc = _as_utc(now)
    filtered: list[dict[str, object]] = []
    for item in items:
        raw_ts = item.get("created_at")
        parsed_ts: datetime | None = None
        if isinstance(raw_ts, datetime):
            parsed_ts = _as_utc(raw_ts)
        elif isinstance(raw_ts, str) and raw_ts.strip():
            try:
                parsed_ts = _as_utc(datetime.fromisoformat(raw_ts))
            except ValueError:
                parsed_ts = None
        if parsed_ts is not None:
            if parsed_ts >= cutoff:
                filtered.append(item)
        elif now_utc >= cutoff:
            filtered.append(item)
    return filtered


def _daily(
    session: Session,
    settings: Settings,
    prefs: DeliveryPreferences,
    now: datetime,
    usable: bool,
    *,
    has_failures: bool = False,
) -> None:
    if not prefs.news_enabled:
        return
    slot = _slot(settings, prefs, now)
    if now < slot or (prefs.news_enabled_since and slot < prefs.news_enabled_since):
        return
    key = _daily_key(slot)
    job = _job(session, key)
    if job and job.status == JobStatus.COMPLETED:
        return
    if not usable:
        return
    current = read_delivery(settings)
    if not current.news_enabled or current.news_time != prefs.news_time:
        return
    with closing(_eligible(session, current, now)) as rows:
        items = list(islice(rows, 20))
    if not items and has_failures:
        # Leave today's daily digest pending so a transient feed outage can recover on next tick.
        return
    if job is None:
        job = create_job(
            session,
            DAILY_KIND,
            LOCAL_CHAT,
            scheduled_for=slot,
            dedupe_key=key,
            digest_date=slot.date(),
        )
    new_items = 0
    for item in items:
        item["desktop_requested"] = current.news_desktop and not (
            item["already_alerted"] or item["read"]
        )
        new_items += int(bool(item["desktop_requested"]))
    if items:
        record_notice(
            session,
            key,
            "news",
            "研究资讯",
            f"今日汇总 {len(items)} 条资讯",
            items,
            desktop=new_items > 0,
        )
    mark_job_completed(
        job,
        {
            **job.result,
            "desktop_stage": "delivered" if items else "empty",
            "desktop_count": len(items),
            "model_calls": 0,
        },
    )
    session.commit()
    if (
        items
        and current.news_feishu
        and settings.feishu_notification_mode != "off"
        and (current.feishu_news_since is None or slot >= current.feishu_news_since)
    ):
        try:
            notify_single_user_news_items(
                session,
                settings,
                dedupe_key=key,
                kind="news",
                title="科研雷达 · 每日资讯汇总",
                subtitle=f"今日汇总 {len(items)} 条订阅资讯",
                items=items,
            )
        except Exception:
            logger.exception("Feishu daily news delivery failed for %s", key)


def _realtime(
    session: Session,
    settings: Settings,
    prefs: DeliveryPreferences,
    now: datetime,
    *,
    created_floor: datetime | None = None,
) -> None:
    if not prefs.realtime:
        return
    base_floor = created_floor or now
    since = max(base_floor - timedelta(days=1), prefs.realtime_since or base_floor)
    with closing(_eligible(session, prefs, now, created_since=since)) as rows:
        items = list(
            islice((item for item in rows if not (item["already_alerted"] or item["read"])), 80)
        )
    for item in items:
        item["desktop_requested"] = prefs.news_desktop
        record_notice(
            session,
            f"news-item:{item['identity']}",
            "realtime",
            str(item["title"]),
            f"{item['source']} · 订阅更新",
            [item],
            desktop=prefs.news_desktop,
        )
    session.commit()
    if not items or not prefs.realtime_feishu or settings.feishu_notification_mode == "off":
        return
    feishu_items = _filter_items_since(items, prefs.feishu_realtime_since, now=now)
    feishu_items = filter_unsent_realtime_feishu_items(settings, feishu_items)
    if not feishu_items:
        return
    identities = sorted(str(item.get("identity") or item.get("id") or "") for item in feishu_items)
    batch_digest = hashlib.sha256(
        json.dumps(identities, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    dedupe_key = f"desktop-realtime:{batch_digest}"
    try:
        notify_single_user_news_items(
            session,
            settings,
            dedupe_key=dedupe_key,
            kind="realtime",
            title="科研雷达 · 实时资讯快讯",
            subtitle=f"新发现 {len(feishu_items)} 条订阅资讯",
            items=feishu_items,
            max_items=8,
        )
    except Exception:
        logger.exception("Feishu realtime news delivery failed for %s", dedupe_key)


_ORIGINAL_REALTIME = _realtime


def refresh_news(session: Session, settings: Settings, *, force: bool = False) -> None:
    if not settings.desktop_managed or not settings.single_user_mode:
        return
    lock = get_redis().lock("desktop-news-delivery", timeout=1200)
    if not lock.acquire(blocking=False):
        return
    try:
        service = NewsPipelineService(session, settings=settings)
        ingest_started = datetime.now(UTC)
        result = service.ingest(open_id=LOCAL_SCHOLAR, desktop_delivery=True, force=force)
        now = datetime.now(UTC)
        prefs = read_delivery(settings)
        failed, feeds = result["failed"], result["feeds"]
        raw_backoff = result.get("backoff_feeds")
        backoff_feeds = raw_backoff if isinstance(raw_backoff, int) else 0
        failed_count = len(failed) if isinstance(failed, list) else 0
        has_failures = failed_count > 0 or backoff_feeds > 0
        usable = (
            isinstance(failed, list)
            and isinstance(feeds, int)
            and (feeds == 0 or (failed_count + backoff_feeds) < feeds)
        )
        if _realtime is _ORIGINAL_REALTIME:
            _realtime(session, settings, prefs, now, created_floor=ingest_started)
        else:
            _realtime(session, settings, prefs, now)
        if has_failures:
            _daily(session, settings, prefs, now, usable, has_failures=True)
        else:
            _daily(session, settings, prefs, now, usable)
    finally:
        try:
            if lock.owned():
                lock.release()
        except LockError:
            pass
