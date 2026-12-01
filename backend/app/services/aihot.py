"""Public AIHOT RSS and JSON client. No API key. Internal use only."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlparse
from uuid import uuid4

import httpx
from redis.exceptions import RedisError

from app.core.config import Settings
from app.services.safe_http import (
    UnsafeUrlError,
    assert_public_http_url,
    fetch_public_http,
    safe_article_url,
)

AIHOT_HOST = "aihot.news"
CATEGORY_SLUGS = frozenset({"ai-models", "ai-products", "industry", "paper", "tip"})
CATEGORY_LABELS = {
    "模型": "ai-models",
    "产品": "ai-products",
    "行业": "industry",
    "论文": "paper",
    "教程": "tip",
}
_WS_RE = re.compile(r"\s+")
_BACKOFF_MINUTES = (30, 60, 120, 240)


class AihotError(RuntimeError):
    def __init__(
        self, message: str, *, retry_after: datetime | None = None, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class AihotFetchResult:
    payload: dict[str, Any] | None
    not_modified: bool
    etag: str | None
    cache_status: str
    stale: bool
    diagnostics: dict[str, object] = field(default_factory=dict)


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self._href: str | None = None
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        self._href = href or ""
        self._parts = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            self.anchors.append((self._href, "".join(self._parts).strip()))
            self._href = None
            self._parts = []


def normalize_text(value: str) -> str:
    return _WS_RE.sub(" ", unescape(value or "")).strip()


def content_hash(title: str, summary: str, url: str, original_url: str | None) -> str:
    payload = {
        "original_url": original_url or "",
        "summary": normalize_text(summary),
        "title": normalize_text(title),
        "url": url or "",
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def is_aihot_https(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    return parsed.scheme == "https" and (parsed.hostname or "").lower() == AIHOT_HOST


def category_slug_from_feed_url(url: str) -> str | None:
    parsed = urlparse((url or "").strip())
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() != AIHOT_HOST
        or parsed.port not in {None, 443}
    ):
        return None
    match = re.fullmatch(r"/feed/category/([a-z0-9-]+)\.xml", parsed.path)
    if match is None or match.group(1) not in CATEGORY_SLUGS:
        return None
    return match.group(1)


def is_aihot_feed_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != AIHOT_HOST:
        return False
    if parsed.path == "/feed.xml":
        return True
    return category_slug_from_feed_url(url) is not None


def paper_overlap_warning(url: str) -> str | None:
    if category_slug_from_feed_url(url) == "paper":
        return "论文分类源与 AIHOT 总精选重叠，输出时会按条目去重"
    return None


def extract_original_href(description_html: str) -> str | None:
    parser = _AnchorParser()
    parser.feed(description_html or "")
    parser.close()
    matches = [
        safe_article_url(href)
        for href, text in parser.anchors
        if "阅读原文" in text and safe_article_url(href)
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def summary_from_description(description_html: str) -> str:
    text = description_html or ""
    text = re.sub(r"<a\b[^>]*>[\s\S]*?</a>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = normalize_text(text)
    text = re.sub(r"(via\s+AIHOT.*)$", "", text, flags=re.IGNORECASE).strip()
    return text


def source_name_from_author(author: str) -> str:
    match = re.search(r"\(([^)]+)\)\s*$", author or "")
    if match:
        return match.group(1).strip()
    return ""


def normalize_category(label: str | None, slug: str | None = None) -> str:
    if slug in CATEGORY_SLUGS:
        return slug
    mapped = CATEGORY_LABELS.get((label or "").strip())
    return mapped or "other"


def parse_retry_after(value: str | None, now: datetime) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    if raw.isdigit():
        return now + timedelta(seconds=int(raw))
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def next_backoff(failures: int, now: datetime, retry_after: datetime | None = None) -> datetime:
    index = min(max(failures, 1), len(_BACKOFF_MINUTES)) - 1
    scheduled = now + timedelta(minutes=_BACKOFF_MINUTES[index])
    if retry_after is not None and retry_after > scheduled:
        return retry_after
    return scheduled


def cache_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def items_url(topic: str) -> str:
    query = quote(topic, safe="")
    return f"https://aihot.news/api/v1/items?mode=selected&window=7d&by=timeline&q={query}&limit=30"


def hot_topics_url() -> str:
    return "https://aihot.news/api/v1/hot-topics"


def story_url(public_id: str) -> str:
    return f"https://aihot.news/api/v1/stories/{quote(public_id, safe='')}"


def assert_allowed_aihot_url(url: str) -> str:
    checked = assert_public_http_url(url, resolve=True)
    parsed = urlparse(checked)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != AIHOT_HOST:
        raise UnsafeUrlError("AIHOT 请求只能访问 aihot.news")
    path = parsed.path
    allowed = (
        path == "/feed.xml"
        or category_slug_from_feed_url(url) is not None
        or path == "/api/v1/items"
        or path == "/api/v1/hot-topics"
        or bool(re.fullmatch(r"/api/v1/stories/[^/]+", path))
    )
    if not allowed:
        raise UnsafeUrlError("不允许的 AIHOT 路径")
    return checked


class AihotClient:
    """Shared conditional GET with Redis lease. Tests inject transport via httpx mock."""

    def __init__(self, settings: Settings, redis: Any | None = None) -> None:
        self._settings = settings
        self._redis = redis

    def get_json(
        self,
        url: str,
        *,
        now: datetime | None = None,
    ) -> AihotFetchResult:
        moment = now or datetime.now(UTC)
        checked = assert_allowed_aihot_url(url)
        key = f"aihot:{cache_key(checked)}"
        if self._redis is None:
            return AihotFetchResult(
                payload=None,
                not_modified=False,
                etag=None,
                cache_status="unavailable",
                stale=False,
                diagnostics={"reason": "cache_unavailable"},
            )
        cached = self._read_cache(key)
        if self._client().get(f"{key}:blocked"):
            raise AihotError("AIHOT 请求处于退避期")
        fresh_until = _parse_dt(str(cached.get("fresh_until") or "")) if cached else None
        if cached and fresh_until is not None and fresh_until > moment:
            payload = cached.get("payload")
            return AihotFetchResult(
                payload=payload if isinstance(payload, dict) else None,
                not_modified=False,
                etag=str(cached.get("etag") or "") or None,
                cache_status="hit",
                stale=False,
                diagnostics={
                    "provider": "aihot",
                    "cache": "hit",
                    "fetched_at": cached.get("fetched_at"),
                },
            )
        lease = f"{key}:lease"
        token = str(uuid4())
        if not self._acquire(lease, token):
            if self._stale_allowed(cached, moment):
                assert cached is not None
                return AihotFetchResult(
                    payload=cached["payload"] if isinstance(cached["payload"], dict) else None,
                    not_modified=False,
                    etag=str(cached.get("etag") or "") or None,
                    cache_status="stale",
                    stale=True,
                    diagnostics={
                        "provider": "aihot",
                        "cache": "coalesced",
                        "fetched_at": cached.get("fetched_at"),
                    },
                )
            raise AihotError("AIHOT 请求正在进行")
        try:
            headers = {"Accept": "application/json", "User-Agent": self._settings.news_user_agent}
            etag = str(cached.get("etag") or "") if cached else ""
            if etag:
                headers["If-None-Match"] = etag
            try:
                response = fetch_public_http(
                    checked,
                    headers=headers,
                    timeout=float(self._settings.aihot_http_timeout_seconds),
                    allow_not_modified=True,
                    validate_url=assert_allowed_aihot_url,
                )
            except httpx.HTTPStatusError as exc:
                return self._http_failure(exc.response, cached, key, moment)
            except httpx.TransportError:
                self._client().set(f"{key}:blocked", "1", ex=1800)
                if self._stale_allowed(cached, moment):
                    assert cached is not None
                    return AihotFetchResult(
                        cached["payload"],
                        False,
                        cached.get("etag"),
                        "stale",
                        True,
                        {
                            "provider": "aihot",
                            "reason": "transport",
                            "fetched_at": cached.get("fetched_at"),
                        },
                    )
                raise AihotError("AIHOT 暂不可用") from None
            if response.status_code == 304:
                if not cached or not isinstance(cached.get("payload"), dict):
                    self._redis.delete(f"{key}:etag")
                    if cached:
                        cached["etag"] = ""
                        self._write_cache(key, cached)
                    raise AihotError("304 缺少可复用缓存")
                cached["validated_at"] = moment.isoformat()
                cached["fresh_until"] = (
                    moment + timedelta(minutes=self._settings.aihot_api_cache_minutes)
                ).isoformat()
                self._write_cache(key, cached)
                return AihotFetchResult(
                    payload=cached["payload"],
                    not_modified=True,
                    etag=etag or None,
                    cache_status="not_modified",
                    stale=False,
                    diagnostics={
                        "provider": "aihot",
                        "status": 304,
                        "fetched_at": cached.get("fetched_at"),
                    },
                )
            payload = response.json()
            if not isinstance(payload, dict) or payload.get("schemaVersion") != 1:
                raise AihotError("AIHOT 响应结构不兼容", status_code=response.status_code)
            new_etag = response.headers.get("etag")
            stored = {
                "payload": payload,
                "etag": new_etag or "",
                "fetched_at": moment.isoformat(),
                "validated_at": moment.isoformat(),
                "fresh_until": (
                    moment + timedelta(minutes=self._settings.aihot_api_cache_minutes)
                ).isoformat(),
            }
            self._write_cache(key, stored)
            return AihotFetchResult(
                payload=payload,
                not_modified=False,
                etag=new_etag,
                cache_status="fresh",
                stale=False,
                diagnostics={
                    "provider": "aihot",
                    "status": response.status_code,
                    "cache": "miss",
                    "fetched_at": moment.isoformat(),
                },
            )
        finally:
            self._release(lease, token)

    def _http_failure(
        self,
        response: httpx.Response,
        cached: dict[str, Any] | None,
        key: str,
        moment: datetime,
    ) -> AihotFetchResult:
        status = response.status_code
        retry_after = parse_retry_after(response.headers.get("retry-after"), moment)
        delay = max(1800, int((retry_after - moment).total_seconds()) if retry_after else 1800)
        self._client().set(f"{key}:blocked", "1", ex=delay)
        if status in {429, 503}:
            raise AihotError(
                f"AIHOT 暂不可用 ({status})", retry_after=retry_after, status_code=status
            )
        if status in {400, 403, 404}:
            if status == 403:
                self._client().set(f"{key}:blocked", "1", ex=24 * 3600)
            if status == 404:
                raise AihotError("AIHOT 事件不可用", status_code=404)
            raise AihotError(f"AIHOT 请求被拒绝 ({status})", status_code=status)
        if cached and isinstance(cached.get("payload"), dict):
            fetched = _parse_dt(str(cached.get("fetched_at") or ""))
            max_age = timedelta(hours=self._settings.aihot_api_stale_max_hours)
            if (
                fetched is not None
                and moment - fetched <= max_age
                and self._settings.aihot_api_stale_max_hours > 0
            ):
                return AihotFetchResult(
                    payload=cached["payload"],
                    not_modified=False,
                    etag=str(cached.get("etag") or "") or None,
                    cache_status="stale",
                    stale=True,
                    diagnostics={
                        "provider": "aihot",
                        "status": status,
                        "cache": "stale",
                        "fetched_at": cached.get("fetched_at"),
                    },
                )
        raise AihotError(f"AIHOT 请求失败 ({status})", status_code=status)

    def _client(self) -> Any:
        if self._redis is None:
            raise AihotError("AIHOT 缓存不可用")
        return self._redis

    def _stale_allowed(self, cached: dict[str, Any] | None, now: datetime) -> bool:
        if not cached or not isinstance(cached.get("payload"), dict):
            return False
        fetched = _parse_dt(str(cached.get("fetched_at") or ""))
        hours = self._settings.aihot_api_stale_max_hours
        return bool(hours and fetched and now - fetched <= timedelta(hours=hours))

    def _read_cache(self, key: str) -> dict[str, Any] | None:
        raw = self._client().get(key)
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else None

    def _write_cache(self, key: str, value: dict[str, Any]) -> None:
        self._client().set(key, json.dumps(value), ex=24 * 3600)

    def _acquire(self, key: str, token: str) -> bool:
        return bool(self._client().set(key, token, nx=True, ex=120))

    def _release(self, key: str, token: str) -> None:
        self._client().eval(
            "if redis.call('get',KEYS[1]) == ARGV[1] "
            "then return redis.call('del',KEYS[1]) else return 0 end",
            1,
            key,
            token,
        )


def _parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _topic_tokens(topic: str) -> set[str]:
    tokens = {word.lower() for word in re.findall(r"[A-Za-z0-9]{2,}", topic)}
    chars = [char for char in topic if "\u4e00" <= char <= "\u9fff"]
    tokens.update(chars[index] + chars[index + 1] for index in range(len(chars) - 1))
    return tokens


def _related_stories(
    client: AihotClient,
    topic: str,
    settings: Settings,
    diagnostics: list[dict[str, object]],
) -> list[dict[str, Any]]:
    if settings.topic_aihot_max_stories <= 0:
        return []
    try:
        hot = client.get_json(hot_topics_url())
    except (AihotError, UnsafeUrlError, RedisError, httpx.HTTPError):
        diagnostics.append({"provider": "aihot", "endpoint": "hot-topics", "status": "error"})
        return []
    diagnostics.append({"provider": "aihot", "endpoint": "hot-topics", "cache": hot.cache_status})
    payload = hot.payload if isinstance(hot.payload, dict) else {}
    rows = payload.get("topics") or payload.get("hotTopics") or payload.get("items") or []
    if not isinstance(rows, list):
        return []
    tokens = _topic_tokens(topic)
    chosen: list[str] = []
    for row in rows[:10]:
        if len(chosen) >= settings.topic_aihot_max_stories:
            break
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "")
        names = row.get("sourceNames")
        name_text = " ".join(str(name) for name in names) if isinstance(names, list) else ""
        haystack = f"{title} {name_text}".lower()
        if not tokens.intersection(_topic_tokens(haystack)):
            continue
        links: dict[str, Any] = row["links"] if isinstance(row.get("links"), dict) else {}
        story_link = str(links.get("story") or "")
        parsed = urlparse(story_link)
        # The public API currently emits its legacy web origin in links.story.
        # Extract only an ID; HTTP requests still use the fixed aihot.news API.
        match = re.fullmatch(r"/stor(?:y|ies)/([A-Za-z0-9_-]+)/?", parsed.path)
        try:
            port = parsed.port
        except ValueError:
            continue
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {AIHOT_HOST, "aihot.virxact.com"}
            or port not in {None, 443}
            or parsed.username
            or parsed.password
            or match is None
        ):
            continue
        story_id = match.group(1)
        if story_id and story_id not in chosen:
            chosen.append(story_id)
    stories: list[dict[str, Any]] = []
    for story_id in chosen:
        try:
            detail = client.get_json(story_url(story_id))
        except (AihotError, UnsafeUrlError, RedisError, httpx.HTTPError):
            diagnostics.append(
                {"provider": "aihot", "endpoint": "story", "story_id": story_id, "status": "error"}
            )
            continue
        diagnostics.append(
            {
                "provider": "aihot",
                "endpoint": "story",
                "story_id": story_id,
                "cache": detail.cache_status,
            }
        )
        body = detail.payload if isinstance(detail.payload, dict) else {}
        mapped = map_aihot_story(body, cache_status=detail.cache_status)
        if mapped is not None:
            mapped["fetched_at"] = detail.diagnostics.get("fetched_at")
            for report in mapped["related_reports"]:
                report["fetched_at"] = mapped["fetched_at"]
            stories.append(mapped)
            if not mapped["content"]:
                # Each report must pass F3 independently; no synthetic digest bypass.
                stories.extend(dict(report) for report in mapped["related_reports"])
    return stories


def map_aihot_story(
    payload: dict[str, Any], *, cache_status: str = "fresh"
) -> dict[str, Any] | None:
    story = payload.get("story") if isinstance(payload.get("story"), dict) else payload
    if not isinstance(story, dict):
        return None
    digest = story.get("digest")
    story_id = str(story.get("publicId") or story.get("id") or "")
    links: dict[str, Any] = story["links"] if isinstance(story.get("links"), dict) else {}
    url = safe_article_url(str(links.get("aihot") or ""))
    if not story_id or not url:
        return None
    digest = digest if isinstance(digest, str) else ""
    latest = _parse_dt(str(story.get("latestAt") or ""))
    recent = within_days(latest, datetime.now(UTC), 7)
    reports = story.get("reports") or []
    related: list[dict[str, Any]] = []
    for report in reports[:10] if isinstance(reports, list) else []:
        if not isinstance(report, dict):
            continue
        mapped = map_aihot_items({"items": [report]}, cache_status=cache_status)
        if mapped:
            related.append({**mapped[0], "first_party": report.get("firstParty") is True})
    return {
        "candidate_key": f"aihot-story:{story_id}",
        "provider": "aihot",
        "provider_story_id": story_id,
        "kind": "ai_news",
        "title": str(story.get("title") or story_id),
        "url": url,
        "original_url": None,
        "content": digest[:4500],
        "evidence": "AIHOT 事件综述",
        "evidence_level": "ai_digest" if digest else "metadata",
        "citable": bool(digest) and recent,
        "published_at": story.get("latestAt"),
        "digest_updated_at": story.get("digestUpdatedAt") or story.get("updatedAt"),
        "fetched_at": datetime.now(UTC).isoformat(),
        "related_reports": related,
        "window_status": "recent" if recent else "unknown_or_outside_window",
        "cache_status": cache_status,
        "content_hash": content_hash(str(story.get("title") or ""), digest, url, None),
        "snapshot_version": 2,
    }


def collect_aihot_topic_sources(
    topic: str,
    settings: Settings,
    client: AihotClient | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, object]]]:
    """Fetch selected items and up to three related stories. Failures stay local to this source."""
    if not settings.topic_aihot_enabled:
        return [], ["近期 AI 资讯已关闭"], [{"provider": "aihot", "status": "disabled"}]
    from app.core.redis import get_redis

    active = client or AihotClient(settings, redis=get_redis())
    warnings: list[str] = []
    diagnostics: list[dict[str, object]] = []
    try:
        items_result = active.get_json(items_url(topic))
    except (AihotError, UnsafeUrlError, RedisError, httpx.HTTPError):
        return [], ["AIHOT 暂不可用"], [{"provider": "aihot", "status": "error"}]
    raw_payload = items_result.payload
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    if payload.get("schemaVersion") != 1 and items_result.cache_status == "unavailable":
        return [], ["AIHOT 暂不可用"], [{"provider": "aihot", "status": "cache_unavailable"}]
    sources = map_aihot_items(payload, cache_status=items_result.cache_status)
    for source in sources:
        source["fetched_at"] = items_result.diagnostics.get("fetched_at")
    sources.extend(_related_stories(active, topic, settings, diagnostics))
    sources = list({str(source["candidate_key"]): source for source in sources}.values())
    if any(
        row.get("status") == "error" or row.get("cache") in {"stale", "unavailable"}
        for row in diagnostics
    ):
        warnings.append("AIHOT 热点或事件资料覆盖不完整，请查看来源诊断")
    if items_result.stale:
        warnings.append("AIHOT 暂不可用，本次使用24小时内的缓存资料")
    page_value = payload.get("page")
    page: dict[str, Any] = page_value if isinstance(page_value, dict) else {}
    if page.get("hasMore"):
        warnings.append("只使用本次前 30 条候选")
    if not sources:
        warnings.append("近七天 AIHOT 精选未覆盖该主题")
    diagnostics.append(
        {"provider": "aihot", "count": len(sources), "cache": items_result.cache_status}
    )
    return sources, warnings, diagnostics


def map_aihot_items(
    payload: dict[str, Any], *, cache_status: str = "fresh"
) -> list[dict[str, Any]]:
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    sources: list[dict[str, Any]] = []
    for item in items[:30]:
        if not isinstance(item, dict):
            continue
        link_value = item.get("links")
        links: dict[str, Any] = link_value if isinstance(link_value, dict) else {}
        url = safe_article_url(str(links.get("aihot") or ""))
        if not url or not item.get("id") or not item.get("title"):
            continue
        summary = item.get("summary")
        original = (
            safe_article_url(str(links.get("original") or "")) if links.get("original") else None
        )
        content = summary if isinstance(summary, str) else ""
        timeline = _parse_dt(str(item.get("discoveredAt") or item.get("publishedAt") or ""))
        recent = within_days(timeline, datetime.now(UTC), 7)
        sources.append(
            {
                "candidate_key": f"aihot:{item['id']}",
                "provider": "aihot",
                "provider_item_id": str(item["id"]),
                "kind": "ai_news",
                "category": item.get("category"),
                "title": str(item["title"]),
                "url": url,
                "original_url": original,
                "content": content,
                "evidence": "AIHOT AI 摘要" if content else "发现记录",
                "evidence_level": "ai_summary" if content else "metadata",
                "citable": bool(content) and recent,
                "window_status": "recent" if recent else "unknown_or_outside_window",
                "published_at": item.get("publishedAt"),
                "discovered_at": item.get("discoveredAt"),
                "fetched_at": datetime.now(UTC).isoformat(),
                "recommendation_reason": item.get("reason"),
                "attribution": item.get("attribution") or "AIHOT AI 摘要，关键事实请核对原文",
                "canonical": item.get("canonical"),
                "cache_status": cache_status,
                "content_hash": content_hash(str(item["title"]), content, url, original),
                "snapshot_version": 2,
                "original_source_name": (
                    (item.get("source") or {}) if isinstance(item.get("source"), dict) else {}
                ).get("name"),
            }
        )
    return sources


def within_days(value: datetime | None, now: datetime, days: int) -> bool:
    if value is None:
        return False
    start = now - timedelta(days=days)
    return start < value <= now
