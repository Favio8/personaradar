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
    elif published_since is not None:
        from datetime import timedelta

        # Bound the inner window sort to a generous lookback margin while preserving
        # cross-day republication deduplication.
        base = base.where(NewsItem.published_at >= published_since - timedelta(days=14))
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


_ARTICLE_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_ANTI_BOT_RE = re.compile(
    r"(?:当前环境异常|环境异常.{0,30}验证|完成验证即可继续访问|请前往微信客户端|"
    r"just a moment\.{0,3}|checking your browser|enable javascript and cookies|"
    r"verify you are human|attention required!\s*\|\s*cloudflare|"
    r"javascript is not available|something went wrong, but don't fret|"
    r"访问过于频繁|安全验证|人机验证|登录后即可查看全文|请先登录)",
    re.IGNORECASE,
)
_CHARSET_META_RE = re.compile(
    r'<meta[^>]+charset=["\']?\s*([a-zA-Z0-9_-]{3,24})',
    re.IGNORECASE,
)
_SELF_CLOSING_SKIP_RE = re.compile(
    r"<(?:script|style|noscript|svg|nav|footer|header)\b[^>]*/>",
    re.IGNORECASE,
)
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript|svg|nav|footer|header)\b[^>]*(?<!/)>[\s\S]*?</\1\s*>",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _decode_html(response: object) -> str:
    """Decode HTML bytes respecting declared charset and GBK/GB18030 meta tags."""
    content = getattr(response, "content", None)
    headers = getattr(response, "headers", {}) or {}
    content_type = str(headers.get("content-type", ""))
    if (
        isinstance(content, (bytes, bytearray))
        and content
        and "charset=" not in content_type.lower()
    ):
        head = bytes(content[:4096]).decode("ascii", errors="ignore")
        match = _CHARSET_META_RE.search(head)
        if match:
            enc = match.group(1).strip().lower()
            if enc in {"gb2312", "gbk", "gb18030", "utf-8", "utf8", "big5"}:
                try:
                    return bytes(content).decode(
                        "gb18030" if enc in {"gb2312", "gbk"} else enc,
                        errors="replace",
                    )
                except LookupError:
                    pass
    return str(getattr(response, "text", "") or "")


def _extract_html_body_text(html_text: str) -> str:
    """Lightweight plain-text fallback when trafilatura cannot parse an article."""
    from html import unescape

    cleaned = _SELF_CLOSING_SKIP_RE.sub(" ", html_text)
    cleaned = _SCRIPT_STYLE_RE.sub(" ", cleaned)
    cleaned = re.sub(
        r"</?(?:p|div|br|li|h[1-6]|article|section|blockquote)\b[^>]*>",
        "\n",
        cleaned,
        flags=re.I,
    )
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = unescape(cleaned)
    lines = [re.sub(r"[ \t\r]+", " ", line).strip() for line in cleaned.splitlines()]
    # Keep substantive lines and discard tiny nav/button fragments.
    kept = [line for line in lines if len(line) >= 12]
    return "\n\n".join(kept).strip()


def is_anti_bot_page(text: str) -> bool:
    """Return True when extracted text looks like a captcha, JS wall, or login gate."""
    sample = (text or "").strip()
    if not sample:
        return True
    head = sample[:1200]
    return bool(_ANTI_BOT_RE.search(head) and len(sample) < 1600)


def fetch_news_article_text(url: str, user_agent: str) -> str | None:
    """Fetch and extract readable full-article text from a publisher page."""
    import trafilatura

    from app.services.lab_ingestion import parse_html

    effective_ua = (
        _ARTICLE_BROWSER_UA
        if not user_agent or "research-radar" in user_agent.lower()
        else user_agent
    )
    response = fetch_public_http(
        assert_public_http_shape(url),
        headers={
            "User-Agent": effective_ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
        timeout=4.5,
        max_total_seconds=10.0,
        max_redirects=5,
        max_bytes=4 * 1024 * 1024,
        validate_url=assert_public_http_shape,
    )
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type and content_type not in ("text/html", "application/xhtml+xml"):
        return None
    html_text = _decode_html(response)
    extracted: object = trafilatura.extract(
        html_text,
        include_comments=False,
        include_tables=False,
        favor_precision=False,
    )
    if not extracted or (isinstance(extracted, str) and len(extracted.strip()) < 180):
        fallback_body = _extract_html_body_text(html_text)
        if len(fallback_body) >= 180:
            extracted = fallback_body
        else:
            parsed = parse_html(html_text)
            extracted = parsed.get("description")
    if not isinstance(extracted, str):
        return None
    cleaned = re.sub(r"\n{3,}", "\n\n", extracted.strip())
    if len(cleaned) < 180 or is_anti_bot_page(cleaned):
        return None
    return cleaned[:3600]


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
