"""Fetch and parse official research-news RSS feeds."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from html import unescape
from typing import Any
from urllib.parse import urlparse

import feedparser
import httpx
from redis.exceptions import LockError

from app.services.aihot import (
    AIHOT_HOST,
    assert_allowed_aihot_url,
    content_hash,
    extract_original_href,
    is_aihot_feed_url,
    source_name_from_author,
    summary_from_description,
)
from app.services.safe_http import (
    UnsafeUrlError,
    assert_public_http_url,
    fetch_public_http,
    safe_article_url,
)

logger = logging.getLogger(__name__)

DEFAULT_NEWS_FEEDS: tuple[tuple[str, str, str], ...] = (
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "https://huggingface.co/blog"),
    ("OpenAI News", "https://openai.com/news/rss.xml", "https://openai.com/news"),
    (
        "Google DeepMind",
        "https://deepmind.google/blog/feed/basic/",
        "https://deepmind.google/blog/",
    ),
    (
        "Google AI Blog",
        "https://blog.google/technology/ai/rss/",
        "https://blog.google/technology/ai/",
    ),
    (
        "Google Research Blog",
        "https://research.google/blog/rss/",
        "https://research.google/blog/",
    ),
    (
        "MIT Technology Review AI",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed/",
        "https://www.technologyreview.com/topic/artificial-intelligence/",
    ),
    ("The Gradient", "https://thegradient.pub/rss/", "https://thegradient.pub/"),
    ("AIHOT 精选", "https://aihot.news/feed.xml", "https://aihot.news"),
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_RETRYABLE_STATUS_CODES = frozenset({408, 500, 502, 503, 504})


def _reject_aihot_redirect(url: str) -> str:
    host = (urlparse(url).hostname or "").rstrip(".").casefold()
    if host == AIHOT_HOST or host.endswith(f".{AIHOT_HOST}"):
        raise UnsafeUrlError("不允许重定向到 AIHOT 站点")
    return url


def looks_like_feed_xml(content: bytes) -> bool:
    head = content.lstrip()[:512].lower()
    return b"<rss" in head or b"<feed" in head or b"<rdf:rdf" in head or head.startswith(b"<?xml")


def looks_like_html_document(content: bytes, content_type: str | None) -> bool:
    head = content.lstrip()[:256].lower()
    if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
        return True
    ctype = (content_type or "").split(";")[0].strip().lower()
    return ctype == "text/html" and not looks_like_feed_xml(content)


class NewsRssError(RuntimeError):
    def __init__(self, message: str, *, retry_after: datetime | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class FeedFetchResult:
    entries: list[ParsedNewsEntry]
    not_modified: bool
    etag: str | None
    checked_at: datetime
    content_fetched_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ParsedNewsEntry:
    external_id: str
    title: str
    summary: str
    url: str
    author: str
    published_at: datetime
    raw: dict[str, object] = field(default_factory=dict)
    original_url: str | None = None


def html_to_text(value: object) -> str:
    text = str(value or "")
    text = _BR_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub(" ", text)
    return unescape(_WS_RE.sub(" ", text)).strip()


def news_external_id(guid: str, url: str) -> str:
    raw = (guid or url).strip()
    if not raw:
        raw = url.strip()
    if 0 < len(raw) <= 128:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return digest[:128]


def parse_entry_published(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed is not None:
        try:
            year, month, day, hour, minute, second = (int(value) for value in parsed[:6])
            return datetime(year, month, day, hour, minute, second, tzinfo=UTC)
        except (TypeError, ValueError):
            pass
    for key in ("published", "updated"):
        raw = str(entry.get(key) or "").strip()
        if not raw:
            continue
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return None


def parse_rss_entry(
    entry: Any, *, aihot: bool = False, category_slug: str | None = None
) -> ParsedNewsEntry | None:
    title = html_to_text(entry.get("title"))
    url = safe_article_url(str(entry.get("link") or ""))
    if not title or not url:
        return None
    published = parse_entry_published(entry)
    if published is None:
        return None
    guid = str(entry.get("id") or entry.get("guid") or url).strip()
    raw_summary = str(entry.get("summary") or entry.get("description") or "")
    original_url = extract_original_href(raw_summary) if aihot else None
    summary = summary_from_description(raw_summary) if aihot else html_to_text(raw_summary)
    author = html_to_text(entry.get("author") or entry.get("dc_creator") or "")
    tags = entry.get("tags") or []
    labels = [
        html_to_text(tag.get("term")) for tag in tags if isinstance(tag, dict) and tag.get("term")
    ]
    raw: dict[str, object] = {"guid": guid, "category_labels": labels}
    if aihot:
        raw.update(
            {
                "provider": "aihot",
                "provider_item_id": guid,
                "original_source_name": source_name_from_author(author),
                "category_labels": labels,
                "category_slug": category_slug,
                "fetched_at": datetime.now(UTC).isoformat(),
            }
        )
    return ParsedNewsEntry(
        external_id=news_external_id(guid, url),
        title=title,
        summary=summary,
        url=url,
        author=author[:255],
        published_at=published,
        raw=raw,
        original_url=original_url,
    )


class NewsRssService:
    def __init__(self, user_agent: str, timeout: float = 30.0, *, redis: Any = None) -> None:
        self._user_agent = user_agent
        self._timeout = timeout
        self._redis = redis

    def fetch_feed(self, url: str) -> list[ParsedNewsEntry]:
        return self.fetch_feed_result(url).entries

    def fetch_feed_result(self, url: str, *, etag: str | None = None) -> FeedFetchResult:
        if not is_aihot_feed_url(url):
            return self._fetch_feed_result(url, etag=etag)
        from app.core.config import get_settings
        from app.core.redis import get_redis
        from app.services.aihot import cache_key, next_backoff

        redis = self._redis or get_redis()
        key = "aihot:rss:" + cache_key(url)
        now = datetime.now(UTC)
        try:
            cached_raw = redis.get(key)
            cached = json.loads(cached_raw) if cached_raw else {}
            blocked = redis.get(key + ":next")
            if blocked:
                if not cached or not cached.get("valid"):
                    raise NewsRssError("请在下次允许时间后重试")
                entries = [
                    ParsedNewsEntry(
                        **{**row, "published_at": datetime.fromisoformat(row["published_at"])}
                    )
                    for row in cached["entries"]
                ]
                # Reuse preserves actual validation time; repeated local reads are not new success.
                return FeedFetchResult(
                    entries,
                    True,
                    cached.get("etag"),
                    datetime.fromisoformat(cached["checked_at"]),
                    datetime.fromisoformat(
                        cached.get("content_fetched_at") or cached["checked_at"]
                    ),
                )
            lease = redis.lock(key + ":lease", timeout=120, blocking_timeout=0)
            if not lease.acquire(blocking=False):
                raise NewsRssError("抓取正在进行，请稍后重试")
            try:
                # Set a shared minimum interval before the HTTP request, including trial fetches.
                redis.set(key + ":next", "1", ex=60 * get_settings().aihot_rss_min_interval_minutes)
                result = self._fetch_feed_result(url, etag=cached.get("etag") or etag)
                if result.not_modified:
                    if not cached or not cached.get("valid"):
                        redis.delete(key)
                        raise NewsRssError("304 缺少可复用缓存，请在下次允许时间后重试")
                    entries = [
                        ParsedNewsEntry(
                            **{**row, "published_at": datetime.fromisoformat(row["published_at"])}
                        )
                        for row in cached["entries"]
                    ]
                    result = FeedFetchResult(
                        entries,
                        True,
                        result.etag,
                        result.checked_at,
                        datetime.fromisoformat(
                            cached.get("content_fetched_at") or cached["checked_at"]
                        ),
                    )
                cached = {
                    "entries": [asdict(row) for row in result.entries],
                    "etag": result.etag,
                    "checked_at": result.checked_at.isoformat(),
                    "content_fetched_at": (
                        result.content_fetched_at or result.checked_at
                    ).isoformat(),
                    "valid": True,
                }
                redis.set(key, json.dumps(cached, default=str), ex=86400)
                redis.delete(key + ":failures")
                return result
            except NewsRssError as exc:
                from app.api.security import atomic_incr_with_ttl

                failures = atomic_incr_with_ttl(redis, key + ":failures", 86400)
                retry_at = next_backoff(failures, now, exc.retry_after)
                redis.set(key + ":next", "1", ex=max(1800, int((retry_at - now).total_seconds())))
                raise
            finally:
                try:
                    if lease.owned():
                        lease.release()
                except LockError:
                    logger.warning("AIHOT RSS lease expired before release key=%s", key)
        except NewsRssError:
            raise
        except Exception:
            raise NewsRssError("共享抓取缓存暂不可用，未发起新请求") from None

    def _fetch_feed_result(self, url: str, *, etag: str | None = None) -> FeedFetchResult:
        try:
            assert_public_http_url(url, resolve=True)
        except UnsafeUrlError as exc:
            raise NewsRssError(str(exc)) from exc
        checked_at = datetime.now(UTC)
        last_error: httpx.HTTPError | None = None
        response: httpx.Response | None = None
        headers = {
            "User-Agent": self._user_agent,
            "Accept": "application/rss+xml, application/atom+xml, text/xml, */*",
        }
        if etag:
            headers["If-None-Match"] = etag
        aihot = is_aihot_feed_url(url)
        for attempt in range(1 if aihot else 3):
            try:
                response = fetch_public_http(
                    url,
                    headers=headers,
                    timeout=15 if aihot else self._timeout,
                    allow_not_modified=True,
                    validate_url=assert_allowed_aihot_url if aihot else _reject_aihot_redirect,
                )
                last_error = None
                break
            except UnsafeUrlError as exc:
                raise NewsRssError(str(exc)) from exc
            except httpx.HTTPStatusError as exc:
                last_error = exc
                retryable = (
                    not aihot
                    and attempt < 2
                    and exc.response.status_code in _RETRYABLE_STATUS_CODES
                )
                if retryable:
                    time.sleep(2**attempt)
                else:
                    break
            except httpx.HTTPError as exc:
                last_error = exc
                if not aihot and attempt < 2:
                    time.sleep(2**attempt)
                else:
                    break
        if last_error is not None or response is None:
            from app.services.aihot import parse_retry_after

            retry_after = (
                parse_retry_after(last_error.response.headers.get("retry-after"), checked_at)
                if isinstance(last_error, httpx.HTTPStatusError)
                else None
            )
            raise NewsRssError("RSS request failed", retry_after=retry_after) from last_error
        new_etag = response.headers.get("etag") or etag
        if response.status_code == 304:
            return FeedFetchResult([], True, new_etag, checked_at)
        content_type = response.headers.get("content-type")
        if looks_like_html_document(response.content, content_type):
            final_url = str(response.url)
            suffix = (
                f"（{final_url}）" if final_url and final_url.rstrip("/") != url.rstrip("/") else ""
            )
            raise NewsRssError(f"RSS 地址返回了网页而不是订阅源{suffix}。该站点可能已关停公开 RSS")
        feed = feedparser.parse(response.content)
        if feed.bozo and not feed.entries:
            raise NewsRssError(f"RSS parse failed: {feed.bozo_exception}")
        final_is_aihot = is_aihot_feed_url(str(response.url))
        if not aihot and final_is_aihot:
            raise NewsRssError("不允许重定向到 AIHOT 站点")
        aihot = final_is_aihot
        from app.services.aihot import category_slug_from_feed_url

        slug = category_slug_from_feed_url(str(response.url)) if aihot else None
        items: dict[str, ParsedNewsEntry] = {}
        for entry in feed.entries:
            parsed = parse_rss_entry(entry, aihot=aihot, category_slug=slug)
            if parsed is None:
                continue
            if aihot:
                parsed = _with_content_hash(parsed)
            items.setdefault(parsed.external_id, parsed)
        return FeedFetchResult(list(items.values()), False, new_etag, checked_at, checked_at)


def _with_content_hash(entry: ParsedNewsEntry) -> ParsedNewsEntry:
    digest = content_hash(entry.title, entry.summary, entry.url, entry.original_url)
    raw = dict(entry.raw)
    raw["content_version"] = digest
    return ParsedNewsEntry(
        external_id=entry.external_id,
        title=entry.title,
        summary=entry.summary,
        url=entry.url,
        author=entry.author,
        published_at=entry.published_at,
        raw=raw,
        original_url=entry.original_url,
    )
