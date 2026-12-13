"""Subscription items and reading state for the single-user workbench."""

import hashlib
import re
import unicodedata
from collections.abc import Generator, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, String, and_, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import DesktopNewsTopic, DesktopReadingState, NewsFeed, NewsItem
from app.services.news_feeds import effective_feed_ids_for_open_id
from app.services.safe_http import assert_public_http_shape, fetch_public_http
from app.services.single_user import LOCAL_SCHOLAR


def topic_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())[:120]


def topic_labels(item: NewsItem) -> dict[str, str]:
    labels = (item.raw or {}).get("category_labels", [])
    if not isinstance(labels, list):
        return {}
    return {
        topic_key(tag): tag.strip()[:120]
        for tag in labels[:20]
        if isinstance(tag, str) and topic_key(tag)
    }


def matching_topic(item: NewsItem, key: str) -> bool:
    if key in topic_labels(item):
        return True
    normalized = " ".join(unicodedata.normalize("NFKC", item.title).casefold().split())
    title = topic_key(normalized) if len(normalized) <= 120 else normalized
    # Match whole Latin words and explicit CJK phrases in a headline.
    if re.search(r"[\u3400-\u9fff]", key):
        return key in title
    return bool(re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", title))


def matched_followed_topics(
    item: NewsItem, topics: list[DesktopNewsTopic]
) -> list[str]:
    return [
        topic.label
        for topic in topics
        if topic.preference == "followed" and matching_topic(item, topic.key)
    ]


def matched_blocked_topics(
    item: NewsItem, topics: list[DesktopNewsTopic]
) -> list[str]:
    return [
        topic.label
        for topic in topics
        if topic.preference == "blocked" and matching_topic(item, topic.key)
    ]


def get_news_topics(session: Session) -> list[DesktopNewsTopic]:
    return list(session.scalars(select(DesktopNewsTopic).order_by(DesktopNewsTopic.label)))


def news_identity(item: NewsItem) -> str:
    return item.desktop_key or f"id:{item.id}"


def paper_is_read_expr(recommendation_id_col: Any) -> ColumnElement[bool]:
    return (
        select(DesktopReadingState.identity)
        .where(
            DesktopReadingState.kind == "papers",
            DesktopReadingState.identity == cast(recommendation_id_col, String),
            DesktopReadingState.read_at.is_not(None),
        )
        .exists()
    )


_BULK_UPSERT_CHUNK_SIZE = 500


def _reading_state_insert(session: Session) -> Any:
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        return sqlite_insert(DesktopReadingState)
    return insert(DesktopReadingState)


def save_reading_state(session: Session, kind: str, identity: str, **changes: object) -> None:
    if not changes:
        return
    session.execute(
        _reading_state_insert(session)
        .values(kind=kind, identity=identity, **changes)
        .on_conflict_do_update(index_elements=["kind", "identity"], set_=changes)
    )


def save_reading_states_bulk(
    session: Session, kind: str, identities: Sequence[str], **changes: object
) -> None:
    if not changes or not identities:
        return
    unique_ids = list(dict.fromkeys(identities))
    for start in range(0, len(unique_ids), _BULK_UPSERT_CHUNK_SIZE):
        chunk = unique_ids[start : start + _BULK_UPSERT_CHUNK_SIZE]
        rows = [{"kind": kind, "identity": identity, **changes} for identity in chunk]
        session.execute(
            _reading_state_insert(session)
            .values(rows)
            .on_conflict_do_update(index_elements=["kind", "identity"], set_=changes)
        )


def subscribed_news(
    session: Session,
    *,
    now: datetime,
    published_since: datetime | None = None,
    published_before: datetime | None = None,
    created_since: datetime | None = None,
    item_id: int | None = None,
    history: bool = False,
) -> Generator[tuple[NewsItem, NewsFeed, DesktopReadingState | None], None, None]:
    identity = func.coalesce(NewsItem.desktop_key, func.concat("id:", cast(NewsItem.id, String)))
    base = (
        select(
            NewsItem.id,
            func.row_number()
            .over(
                partition_by=identity, order_by=(NewsItem.published_at.desc(), NewsItem.id.desc())
            )
            .label("position"),
        )
        .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
        .where(NewsFeed.source_kind != "lab_material", NewsItem.published_at <= now)
    )
    if item_id is not None:
        base = base.where(NewsItem.id == item_id)
    if not history:
        base = base.where(
            NewsFeed.enabled.is_(True),
            NewsFeed.id.in_(effective_feed_ids_for_open_id(session, LOCAL_SCHOLAR)),
        )
    else:
        base = base.where(
            (NewsFeed.visibility == "official") | (NewsFeed.owner_open_id == LOCAL_SCHOLAR)
        )
    if created_since:
        base = base.where(
            NewsItem.created_at >= created_since, NewsItem.created_at > NewsFeed.desktop_baseline_at
        )
    ranked = base.subquery()
    # Apply published_at window AFTER row_number() deduplication so a story
    # republished on a newer day is never double-counted in an older date archive.
    outer = (
        select(NewsItem, NewsFeed, DesktopReadingState)
        .join(ranked, ranked.c.id == NewsItem.id)
        .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
        .outerjoin(
            DesktopReadingState,
            and_(DesktopReadingState.kind == "news", DesktopReadingState.identity == identity),
        )
        .where(ranked.c.position == 1)
    )
    if published_since is not None:
        outer = outer.where(NewsItem.published_at >= published_since)
    if published_before is not None:
        outer = outer.where(NewsItem.published_at < published_before)
    rows = session.execute(
        outer.order_by(NewsItem.published_at.desc(), NewsItem.id.desc()).execution_options(
            yield_per=100
        )
    )
    try:
        yield from rows.tuples()
    finally:
        rows.close()


def visible_news(
    item: NewsItem,
    state: DesktopReadingState | None,
    topics: list[DesktopNewsTopic],
    *,
    followed_only: bool = False,
) -> bool:
    if state and state.feedback == "hidden":
        return False
    matches = {topic.preference for topic in topics if matching_topic(item, topic.key)}
    return "blocked" not in matches and (not followed_only or "followed" in matches)


def news_payload(
    item: NewsItem,
    feed: NewsFeed,
    state: DesktopReadingState | None = None,
    topics: list[DesktopNewsTopic] | None = None,
) -> dict[str, object]:
    from app.services.safe_http import safe_article_url

    raw = item.raw or {}
    article_url = safe_article_url(item.original_url or item.url)
    return {
        "id": item.id,
        "title": item.title,
        "source": feed.name,
        "summary": item.summary,
        "ai_summary": raw.get("desktop_summary"),
        "ai_summary_scope": raw.get("desktop_summary_scope"),
        "ai_summary_stale": bool(
            raw.get("desktop_summary") and raw.get("desktop_summary_version") != 2
        ),
        "can_summarize": bool(item.summary.strip() or article_url),
        "url": article_url,
        "published_at": item.published_at,
        "read_at": state.read_at if state else None,
        "feedback": state.feedback if state else None,
        "topics": list(topic_labels(item).values()),
        "matched_followed_topics": matched_followed_topics(item, topics) if topics else [],
        "matched_blocked_topics": matched_blocked_topics(item, topics) if topics else [],
    }


def summary_key(item: NewsItem) -> str:
    url = item.original_url or item.url or ""
    digest = hashlib.sha256(f"{item.title}\n{item.summary}\n{url}".encode()).hexdigest()
    return f"desktop-news-summary:v2:{item.id}:{digest}"


def fetch_news_article_text(url: str, user_agent: str) -> str | None:
    """Fetch and extract readable full-article text from a publisher page."""
    import trafilatura

    from app.services.lab_ingestion import parse_html

    response = fetch_public_http(
        assert_public_http_shape(url),
        headers={"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"},
        timeout=12,
        validate_url=assert_public_http_shape,
    )
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type and content_type not in ("text/html", "application/xhtml+xml"):
        return None
    extracted: object = trafilatura.extract(
        response.text,
        include_comments=False,
        include_tables=False,
        favor_precision=True,
    )
    if not extracted:
        parsed = parse_html(response.text)
        extracted = parsed.get("text") or parsed.get("description")
    if not isinstance(extracted, str):
        return None
    cleaned = re.sub(r"\n{3,}", "\n\n", extracted.strip())
    if len(cleaned) < 180:
        return None
    return cleaned[:6000]


def fetch_news_introduction(url: str, user_agent: str) -> str | None:
    """Read the publisher's HTML description on demand."""
    from app.services.lab_ingestion import parse_html

    response = fetch_public_http(
        assert_public_http_shape(url),
        headers={"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"},
        timeout=5,
        validate_url=assert_public_http_shape,
    )
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type and content_type not in ("text/html", "application/xhtml+xml"):
        return None
    description = parse_html(response.text).get("description")
    return (description.strip() or None) if isinstance(description, str) else None


def recent_paper_cutoff(days: int, timezone: str, now: datetime | None = None) -> datetime:
    from datetime import time, timedelta
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(timezone)
    local = (now or datetime.now(UTC)).astimezone(zone)
    return datetime.combine(local.date() - timedelta(days=days - 1), time.min, zone)
