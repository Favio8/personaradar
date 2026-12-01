"""Poll followed non-RSS websites and turn page changes into news items."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import NewsFeed, NewsItem
from app.db.models_follows import FollowedEntity, WebSourceWatch
from app.services.web_fetch import FetchedPage, FetchError, fetch_page

_WHITESPACE = re.compile(r"\s+")
_SUMMARY_CHARS = 800


def text_hash(text: str) -> str:
    normalized = _WHITESPACE.sub(" ", text or "").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _summary(text: str) -> str:
    normalized = _WHITESPACE.sub(" ", text or "").strip()
    return normalized[:_SUMMARY_CHARS]


def check_due_web_sources(
    session: Session,
    *,
    settings: Settings | None = None,
    fetch_page_fn: Callable[..., FetchedPage] = fetch_page,
    now: datetime | None = None,
) -> dict[str, int]:
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(minutes=max(settings.member_follow_web_interval_minutes, 5))
    due = list(
        session.scalars(
            select(WebSourceWatch)
            .where(
                WebSourceWatch.enabled.is_(True),
                or_(
                    WebSourceWatch.last_checked_at.is_(None),
                    WebSourceWatch.last_checked_at <= cutoff,
                ),
            )
            .order_by(WebSourceWatch.last_checked_at.asc().nulls_first())
            .limit(max(settings.member_follow_web_batch_size, 1))
        )
    )
    stats = {"checked": 0, "baseline": 0, "changed": 0, "items": 0, "failed": 0, "skipped": 0}
    for watch in due:
        feed = session.get(NewsFeed, watch.feed_id)
        entity = session.get(FollowedEntity, watch.entity_id)
        if feed is None or not feed.enabled or entity is None or entity.status != "active":
            watch.enabled = False
            stats["skipped"] += 1
            continue
        watch.last_checked_at = now
        stats["checked"] += 1
        try:
            page = fetch_page_fn(watch.url, settings=settings)
        except FetchError as exc:
            watch.last_error = str(exc)[:500]
            feed.last_error = f"web watch: {exc}"[:2000]
            feed.fetch_failures += 1
            stats["failed"] += 1
            continue
        except Exception as exc:  # noqa: BLE001 - one bad site must not stop the batch
            watch.last_error = str(exc)[:500]
            stats["failed"] += 1
            continue
        digest = text_hash(page.text)
        watch.last_error = None
        watch.last_title = (page.title or feed.name)[:500]
        if watch.last_hash is None:
            watch.last_hash = digest
            stats["baseline"] += 1
        elif watch.last_hash != digest:
            watch.last_hash = digest
            stats["changed"] += 1
            if _store_change(session, watch=watch, feed=feed, page=page, digest=digest, now=now):
                stats["items"] += 1
        feed.last_fetched_at = now
        feed.last_success_at = now
        feed.last_error = None
        feed.fetch_failures = 0
    session.flush()
    return stats


def _store_change(
    session: Session,
    *,
    watch: WebSourceWatch,
    feed: NewsFeed,
    page: FetchedPage,
    digest: str,
    now: datetime,
) -> bool:
    external_id = f"web:{digest[:40]}"
    existing = session.scalar(
        select(NewsItem).where(
            NewsItem.feed_id == feed.id, NewsItem.external_id == external_id
        )
    )
    if existing is not None:
        return False
    title = (page.title or feed.name or watch.url).strip()[:500]
    item = NewsItem(
        feed_id=feed.id,
        external_id=external_id,
        title=title,
        summary=_summary(page.text),
        url=watch.url,
        author="",
        published_at=now,
        raw={"source_kind": "member_web", "watch_id": watch.id},
        content_hash=digest,
    )
    try:
        with session.begin_nested():
            session.add(item)
            session.flush()
    except IntegrityError:
        return False
    return True
