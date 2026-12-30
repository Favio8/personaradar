"""Member RSS subscriptions: inherit admin defaults until the member saves."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urlparse

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import MemberNewsFeedPref, NewsFeed, NewsItem, NewsPushLog
from app.services.news_rss import NewsRssError, NewsRssService
from app.services.safe_http import UnsafeUrlError, assert_public_http_url

OFFICIAL_RSS = "official_rss"
MEMBER_RSS = "member_rss"
MEMBER_WEB = "member_web"
MATERIAL_FEED = "lab_material"


class NewsFeedPrefError(ValueError):
    """Invalid member feed payload (URL, missing feed, or RSS fetch)."""


def normalize_feed_url(url: str) -> str:
    clean = url.strip()
    parsed = urlparse(clean)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise NewsFeedPrefError("资讯源地址必须是 http 或 https 链接")
    try:
        assert_public_http_url(clean, resolve=False)
    except UnsafeUrlError as exc:
        raise NewsFeedPrefError(str(exc)) from exc
    if (parsed.hostname or "").rstrip(".").lower() == "aihot.news":
        from app.services.aihot import is_aihot_feed_url

        normalized = "https://aihot.news" + parsed.path
        if parsed.scheme != "https" or not is_aihot_feed_url(normalized) or parsed.query:
            raise NewsFeedPrefError("请使用 AIHOT 总精选或支持的分类 RSS 地址")
        return normalized
    return clean


def hostname_as_name(url: str) -> str:
    host = (urlparse(url).hostname or "").strip().removeprefix("www.")
    return host[:255] if host else "自定义资讯源"


def is_official_feed(feed: NewsFeed) -> bool:
    return (feed.source_kind or OFFICIAL_RSS) in {OFFICIAL_RSS, MATERIAL_FEED}


def _visible_to_open_id_clause(open_id: str) -> ColumnElement[bool]:
    return or_(
        NewsFeed.visibility != "private",
        NewsFeed.owner_open_id == open_id,
    )


def _is_feed_accessible_to_open_id(feed: NewsFeed, open_id: str) -> bool:
    return feed.visibility != "private" or feed.owner_open_id == open_id


def effective_feed_ids(
    *,
    official_feeds: Sequence[NewsFeed],
    prefs: Sequence[MemberNewsFeedPref],
) -> set[int]:
    """No pref rows → every enabled official feed; otherwise only enabled prefs."""
    if not prefs:
        return {feed.id for feed in official_feeds if feed.enabled and is_official_feed(feed)}
    return {pref.feed_id for pref in prefs if pref.enabled}


def news_log_visible_to_member(
    log: NewsPushLog,
    *,
    open_id: str,
    member_chat_ids: set[str],
) -> bool:
    if log.status != "success":
        return False
    if log.chat_id not in member_chat_ids:
        return False
    return open_id in (log.pushed_to_open_ids or [])


def news_item_matches_search(item: NewsItem, query: str) -> bool:
    needle = query.strip().casefold()
    if not needle:
        return True
    haystack = f"{item.title}\n{item.summary}\n{item.summary_zh}".casefold()
    return needle in haystack


def count_member_news_pushed(session: Session, open_id: str, chat_ids: Sequence[str]) -> int:
    if not chat_ids:
        return 0
    return int(
        session.scalar(
            select(func.count(NewsPushLog.id)).where(
                NewsPushLog.status == "success",
                NewsPushLog.chat_id.in_(list(chat_ids)),
                NewsPushLog.pushed_to_open_ids.contains([open_id]),
            )
        )
        or 0
    )


def load_prefs(session: Session, open_id: str) -> list[MemberNewsFeedPref]:
    return list(
        session.scalars(
            select(MemberNewsFeedPref)
            .where(MemberNewsFeedPref.open_id == open_id)
            .order_by(MemberNewsFeedPref.id.asc())
        )
    )


def load_prefs_for_open_ids(
    session: Session, open_ids: Sequence[str]
) -> dict[str, list[MemberNewsFeedPref]]:
    if not open_ids:
        return {}
    rows = list(
        session.scalars(
            select(MemberNewsFeedPref).where(MemberNewsFeedPref.open_id.in_(list(open_ids)))
        )
    )
    grouped: dict[str, list[MemberNewsFeedPref]] = {open_id: [] for open_id in open_ids}
    for pref in rows:
        grouped.setdefault(pref.open_id, []).append(pref)
    return grouped


def load_official_feeds(session: Session, *, enabled_only: bool = False) -> list[NewsFeed]:
    query = select(NewsFeed).where(NewsFeed.source_kind.in_([OFFICIAL_RSS, MATERIAL_FEED]))
    if enabled_only:
        query = query.where(NewsFeed.enabled.is_(True))
    return list(session.scalars(query.order_by(NewsFeed.id.asc())))


def effective_feed_ids_for_open_id(session: Session, open_id: str) -> set[int]:
    prefs = load_prefs(session, open_id)
    official = load_official_feeds(session, enabled_only=True)
    owned_web = set(
        session.scalars(
            select(NewsFeed.id).where(
                NewsFeed.owner_open_id == open_id,
                NewsFeed.source_kind == MEMBER_WEB,
                NewsFeed.enabled.is_(True),
            )
        )
    )
    selected = effective_feed_ids(official_feeds=official, prefs=prefs)
    if prefs and selected:
        selected = set(
            session.scalars(
                select(NewsFeed.id).where(
                    NewsFeed.id.in_(list(selected)),
                    _visible_to_open_id_clause(open_id),
                )
            )
        )
    return selected | owned_web


def _serialize_item(feed: NewsFeed, *, enabled: bool, customized: bool) -> dict[str, object]:
    member_added = (feed.source_kind or OFFICIAL_RSS) == MEMBER_RSS
    return {
        "id": feed.id,
        "name": feed.name,
        "url": feed.url,
        "homepage": feed.homepage,
        "source_kind": feed.source_kind or OFFICIAL_RSS,
        "visibility": feed.visibility,
        "owner_open_id": feed.owner_open_id,
        "enabled": enabled,
        "feed_enabled": bool(feed.enabled),
        "is_default": is_official_feed(feed),
        "is_member_added": member_added,
        "customized": customized,
    }


def list_member_feed_options(session: Session, open_id: str) -> dict[str, object]:
    prefs = load_prefs(session, open_id)
    customized = bool(prefs)
    pref_by_id = {pref.feed_id: pref for pref in prefs}
    official = load_official_feeds(session, enabled_only=False)
    official_ids = {feed.id for feed in official}
    extra_ids = [feed_id for feed_id in pref_by_id if feed_id not in official_ids]
    extras: list[NewsFeed] = []
    if extra_ids:
        extras = [
            feed
            for feed in session.scalars(
                select(NewsFeed)
                .where(NewsFeed.id.in_(extra_ids), _visible_to_open_id_clause(open_id))
                .order_by(NewsFeed.id.asc())
            )
            if _is_feed_accessible_to_open_id(feed, open_id)
        ]

    items: list[dict[str, object]] = []
    for feed in official:
        if customized:
            pref = pref_by_id.get(feed.id)
            enabled = bool(pref.enabled) if pref is not None else False
        else:
            enabled = bool(feed.enabled)
        items.append(_serialize_item(feed, enabled=enabled, customized=customized))
    for feed in extras:
        pref = pref_by_id.get(feed.id)
        enabled = bool(pref.enabled) if pref is not None else True
        items.append(_serialize_item(feed, enabled=enabled, customized=customized))
    return {"customized": customized, "items": items}


def _resolve_or_create_member_feed(
    session: Session,
    *,
    url: str,
    name: str | None,
    rss: NewsRssService,
    owner_open_id: str | None = None,
) -> NewsFeed:
    existing = session.scalar(select(NewsFeed).where(NewsFeed.url == url))
    if existing is not None:
        if existing.visibility == "private" and existing.owner_open_id != owner_open_id:
            raise NewsFeedPrefError("该源已被其他成员私有订阅")
        return existing
    try:
        rss.fetch_feed(url)
    except NewsRssError as exc:
        raise NewsFeedPrefError(f"无法读取该 RSS：{exc}") from exc
    feed = NewsFeed(
        name=(name or "").strip() or hostname_as_name(url),
        url=url,
        homepage=None,
        source_kind=MEMBER_RSS,
        visibility="private" if owner_open_id else "official",
        owner_open_id=owner_open_id,
        enabled=True,
    )
    session.add(feed)
    session.flush()
    return feed


def save_member_feed_prefs(
    session: Session,
    open_id: str,
    *,
    feeds: Sequence[tuple[int, bool]],
    add_url: str | None = None,
    add_name: str | None = None,
    reset_to_default: bool = False,
    rss: NewsRssService | None = None,
    settings: Settings | None = None,
) -> dict[str, object]:
    if reset_to_default:
        for pref in load_prefs(session, open_id):
            session.delete(pref)
        session.flush()
        return list_member_feed_options(session, open_id)

    wanted: dict[int, bool] = {}
    for feed_id, enabled in feeds:
        wanted[int(feed_id)] = bool(enabled)

    if wanted:
        found = {
            feed.id: feed
            for feed in session.scalars(
                select(NewsFeed).where(
                    NewsFeed.id.in_(list(wanted)),
                    _visible_to_open_id_clause(open_id),
                )
            )
            if _is_feed_accessible_to_open_id(feed, open_id)
        }
        missing = [feed_id for feed_id in wanted if feed_id not in found]
        if missing:
            raise NewsFeedPrefError("资讯源不存在")

    created: NewsFeed | None = None
    if add_url:
        url = normalize_feed_url(add_url)
        service = rss or NewsRssService((settings or get_settings()).news_user_agent)
        created = _resolve_or_create_member_feed(
            session, url=url, name=add_name, rss=service, owner_open_id=open_id
        )
        wanted[created.id] = True

    for pref in load_prefs(session, open_id):
        session.delete(pref)
    session.flush()
    now = datetime.now(UTC)
    for feed_id, enabled in wanted.items():
        session.add(
            MemberNewsFeedPref(
                open_id=open_id,
                feed_id=feed_id,
                enabled=enabled,
                customized_at=now,
            )
        )
    session.flush()
    return list_member_feed_options(session, open_id)
