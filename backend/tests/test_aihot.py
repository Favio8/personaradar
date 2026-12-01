from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
import pytest

from app.core.config import Settings
from app.services import aihot
from app.services.aihot import (
    content_hash,
    extract_original_href,
    map_aihot_items,
    next_backoff,
    paper_overlap_warning,
    summary_from_description,
)
from app.services.news_rss import parse_rss_entry


def test_aihot_description_keeps_original_link_and_summary() -> None:
    html = (
        "<p>模型发布了新版本。</p>"
        '<p><a href="https://example.com/post?id=1">阅读原文</a></p>'
        "<p>via AIHOT</p>"
    )
    assert extract_original_href(html) == "https://example.com/post?id=1"
    assert "阅读原文" not in summary_from_description(html)
    assert "模型发布了新版本" in summary_from_description(html)
    entry = parse_rss_entry(
        {
            "title": "标题",
            "link": "https://aihot.news/items/abc",
            "id": "abc",
            "summary": html,
            "author": "noreply@aihot.news (Example News)",
            "published": "2026-09-28T01:00:00Z",
            "tags": [{"term": "模型"}],
        },
        aihot=True,
        category_slug=None,
    )
    assert entry is not None
    assert entry.original_url == "https://example.com/post?id=1"
    assert entry.raw["provider"] == "aihot"
    assert entry.raw["category_labels"] == ["模型"]


def test_content_hash_ignores_category_and_changes_with_summary() -> None:
    left = content_hash("标题", "摘要", "https://aihot.news/a", "https://example.com/a")
    same = content_hash(" 标题 ", "摘要", "https://aihot.news/a", "https://example.com/a")
    changed = content_hash("标题", "摘要已更正", "https://aihot.news/a", "https://example.com/a")
    assert left == same
    assert left != changed


def test_multiple_original_links_stay_empty() -> None:
    html = '<a href="https://a.example/1">阅读原文</a><a href="https://b.example/2">阅读原文</a>'
    assert extract_original_href(html) is None


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://aihot.virxact.com/story/public-123", True),
        ("https://aihot.news/stories/public-123", True),
        ("https://attacker.example/story/public-123", False),
        ("https://aihot.virxact.com:bad/story/public-123", False),
        ("https://user@aihot.virxact.com/story/public-123", False),
        ("https://aihot.virxact.com/story/a/../../private", False),
    ],
)
def test_legacy_story_link_only_supplies_id_to_fixed_api(link, expected):
    from unittest.mock import Mock

    client = Mock()
    client.get_json.side_effect = [
        aihot.AihotFetchResult(
            {"items": [{"title": "智能体安全", "links": {"story": link}}]},
            False,
            None,
            "fresh",
            False,
            {},
        ),
        aihot.AihotFetchResult({}, False, None, "fresh", False, {}),
    ]
    aihot._related_stories(client, "智能体", Settings(_env_file=None), [])
    urls = [call.args[0] for call in client.get_json.call_args_list]
    assert urls == [aihot.hot_topics_url()] + (
        ["https://aihot.news/api/v1/stories/public-123"] if expected else []
    )


def test_backoff_and_paper_overlap() -> None:
    now = datetime(2026, 9, 29, tzinfo=UTC)
    assert next_backoff(1, now) == datetime(2026, 9, 29, 0, 30, tzinfo=UTC)
    assert paper_overlap_warning("https://aihot.news/feed/category/paper.xml")
    assert map_aihot_items({"schemaVersion": 1, "items": []}) == []


def test_story_without_digest_keeps_reports_as_individual_quality_candidates():
    from unittest.mock import Mock

    now = datetime.now(UTC).isoformat()
    client = Mock()
    payloads = [
        {"schemaVersion": 1, "items": []},
        {"topics": [{"title": "模型发布", "links": {"story": "https://aihot.news/stories/s"}}]},
        {
            "story": {
                "id": "s",
                "title": "模型发布",
                "latestAt": now,
                "digestUpdatedAt": now,
                "digest": None,
                "links": {"aihot": "https://aihot.news/stories/s"},
                "reports": [
                    {
                        "id": "r",
                        "title": "模型发布报道",
                        "summary": "需要独立经过双评分的报道证据。",
                        "discoveredAt": now,
                        "links": {"aihot": "https://aihot.news/items/r"},
                    }
                ],
            }
        },
    ]
    client.get_json.side_effect = [
        aihot.AihotFetchResult(p, False, None, "fresh", False, {"fetched_at": now})
        for p in payloads
    ]
    rows, _, diagnostics = aihot.collect_aihot_topic_sources(
        "模型发布", Settings(_env_file=None), client
    )
    story, report = rows
    assert not story["citable"] and story["content"] == ""
    assert story["digest_updated_at"] == now
    assert report["citable"] and report["provider_item_id"] == "r"
    assert report["fetched_at"] == now
    assert {row.get("endpoint") for row in diagnostics} >= {"hot-topics", "story"}


@pytest.mark.integration
def test_collector_actual_cache_304_and_three_story_bound(aihot_redis, monkeypatch):
    monkeypatch.setattr(aihot, "assert_public_http_url", lambda url, **kwargs: url)
    calls = []
    now = datetime.now(UTC)

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        path = urlsplit(url).path
        if kwargs["headers"].get("If-None-Match"):
            return httpx.Response(304, request=httpx.Request("GET", url))
        item = {
            "id": "i",
            "title": "模型研究发布",
            "summary": "关于模型能力的合成摘要。",
            "discoveredAt": now.isoformat(),
            "links": {"aihot": "https://aihot.news/items/i", "original": "https://example.org/i"},
        }
        if path.endswith("items"):
            payload = {"schemaVersion": 1, "items": [item], "page": {"hasMore": True}}
        elif path.endswith("hot-topics"):
            payload = {
                "schemaVersion": 1,
                "topics": [
                    {
                        "title": "模型研究发布 " + str(i),
                        "links": {"story": "https://aihot.news/stories/s" + str(i)},
                    }
                    for i in range(8)
                ],
            }
        else:
            payload = {
                "schemaVersion": 1,
                "story": {
                    "publicId": path.split("/")[-1],
                    "title": "模型研究发布",
                    "digest": "该事件有可核对的合成摘要和具体技术信息。",
                    "latestAt": now.isoformat(),
                    "links": {"aihot": "https://aihot.news/story/s"},
                    "reports": [item],
                },
            }
        return httpx.Response(
            200, json=payload, headers={"etag": '"v1"'}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(aihot, "fetch_public_http", fetch)
    settings = Settings(_env_file=None)
    client = aihot.AihotClient(settings, aihot_redis)
    rows, warnings, _ = aihot.collect_aihot_topic_sources("模型研究", settings, client)
    assert len(calls) == 5 and len(rows) == 4
    assert sum("/stories/" in url for url, _ in calls) == 3
    assert any("30" in warning for warning in warnings)
    first_fetched = rows[0]["fetched_at"]
    again, _, _ = aihot.collect_aihot_topic_sources("模型研究", settings, client)
    assert len(calls) == 5 and again[0]["fetched_at"] == first_fetched
    result = client.get_json(aihot.items_url("模型研究"), now=now + timedelta(hours=1))
    assert result.not_modified and result.diagnostics["fetched_at"] == first_fetched
    assert calls[-1][1]["headers"]["If-None-Match"] == '"v1"'


@pytest.mark.integration
@pytest.mark.parametrize("status", [429, 404])
def test_api_failure_backoff_never_retries_immediately(aihot_redis, monkeypatch, status):
    monkeypatch.setattr(aihot, "assert_public_http_url", lambda url, **kwargs: url)
    calls = []

    def fail(url, **kwargs):
        calls.append(url)
        response = httpx.Response(
            status, headers={"Retry-After": "3600"}, request=httpx.Request("GET", url)
        )
        response.raise_for_status()

    monkeypatch.setattr(aihot, "fetch_public_http", fail)
    client = aihot.AihotClient(Settings(_env_file=None), aihot_redis)
    for _ in range(2):
        with pytest.raises(aihot.AihotError):
            client.get_json(aihot.story_url("missing"))
    assert len(calls) == 1


@pytest.mark.integration
def test_rss_trial_and_ingest_share_throttle_and_304(aihot_redis, monkeypatch):
    from app.services.news_rss import FeedFetchResult, NewsRssService

    monkeypatch.setattr("app.core.redis.get_redis", lambda: aihot_redis)
    calls = []
    now = datetime.now(UTC)

    def fetch(self, url, **kwargs):
        calls.append(kwargs)
        return FeedFetchResult([], False, '"etag"', now)

    monkeypatch.setattr(NewsRssService, "_fetch_feed_result", fetch)
    service = NewsRssService("synthetic")
    first = service.fetch_feed_result("https://aihot.news/feed.xml")
    second = service.fetch_feed_result("https://aihot.news/feed.xml")
    assert len(calls) == 1 and second.not_modified
    assert first.checked_at == second.checked_at


@pytest.mark.integration
def test_trial_cache_populates_first_ingest_without_new_http(aihot_db, aihot_redis, monkeypatch):
    from unittest.mock import Mock

    from sqlalchemy import func, select

    from app.db.models import NewsFeed, NewsItem
    from app.services.news_pipeline import NewsPipelineService
    from app.services.news_rss import FeedFetchResult, NewsRssService, ParsedNewsEntry
    from app.services.source_notices import record_source_notice

    now = datetime.now(UTC)
    monkeypatch.setattr("app.core.redis.get_redis", lambda: aihot_redis)
    entry = ParsedNewsEntry(
        external_id="stable-guid",
        title="synthetic model",
        summary="synthetic sufficiently detailed summary",
        url="https://aihot.news/items/i",
        author="synthetic",
        published_at=now,
        raw={"provider": "aihot", "provider_item_id": "i"},
        original_url="https://example.org/i",
    )
    fetch = Mock(return_value=FeedFetchResult([entry], False, "etag", now, now))
    monkeypatch.setattr(NewsRssService, "_fetch_feed_result", fetch)
    service = NewsRssService("synthetic")
    service.fetch_feed_result("https://aihot.news/feed.xml")  # Admin trial does not persist items.
    with aihot_db() as session:
        feed = NewsFeed(
            name="AIHOT synthetic",
            url="https://aihot.news/feed.xml",
            enabled=True,
            source_kind="official_rss",
        )
        session.add(feed)
        session.commit()
        pipeline = NewsPipelineService(
            session, settings=Settings(_env_file=None), rss_service=service, connect_limiter=False
        )
        assert pipeline.ingest()["stored"] == 1
        assert fetch.call_count == 1
        item = session.scalar(select(NewsItem))
        first_hash = item.content_hash
        record_source_notice(
            session,
            provider="aihot",
            external_kind="item",
            external_id="i",
            action="corrected",
            reason="synthetic",
            reference_url=None,
            actor_key="test",
        )
        session.commit()
        feed.next_fetch_at = None
        session.commit()
        pipeline.ingest()
        assert item.content_hash == first_hash and item.raw["correction_pending"]
        assert session.scalar(select(func.count()).select_from(NewsItem)) == 1
        assert fetch.call_count == 1
