"""Refresh subscribed sources and deliver desktop reminders without model ranking."""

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
            }


def _daily(
    session: Session, settings: Settings, prefs: DeliveryPreferences, now: datetime, usable: bool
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


def _realtime(session: Session, prefs: DeliveryPreferences, now: datetime) -> None:
    if not prefs.realtime:
        return
    since = max(now - timedelta(days=1), prefs.realtime_since or now)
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


def refresh_news(session: Session, settings: Settings, *, force: bool = False) -> None:
    if not settings.desktop_managed or not settings.single_user_mode:
        return
    lock = get_redis().lock("desktop-news-delivery", timeout=1200)
    if not lock.acquire(blocking=False):
        return
    try:
        service = NewsPipelineService(session, settings=settings)
        result = service.ingest(open_id=LOCAL_SCHOLAR, desktop_delivery=True, force=force)
        now = datetime.now(UTC)
        prefs = read_delivery(settings)
        failed, feeds = result["failed"], result["feeds"]
        usable = (
            isinstance(failed, list)
            and isinstance(feeds, int)
            and (feeds == 0 or len(failed) < feeds)
        )
        _realtime(session, prefs, now)
        _daily(session, settings, prefs, now, usable)
    finally:
        try:
            if lock.owned():
                lock.release()
        except LockError:
            pass
