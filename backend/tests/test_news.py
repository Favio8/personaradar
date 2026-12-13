from contextlib import nullcontext
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.core.config import Settings
from app.db.models import (
    FeishuChat,
    MemberNewsFeedPref,
    MemberProfile,
    NewsFeed,
    NewsItem,
    NewsMatch,
    NewsPushLog,
)
from app.schemas.admin import ChatCreate
from app.schemas.llm import MemberContext, NewsAnalysis
from app.services.cards import (
    NewsDigestItem,
    NewsSearchHit,
    RecommendedMember,
    build_news_digest_card,
    news_search_elements,
)
from app.services.llm_service import LlmService
from app.services.news_pipeline import (
    NewsPipelineService,
    content_day_bounds,
    keyword_prefilter_keep,
    news_content_date,
    news_dedupe_key,
    search_news_items,
)
from app.services.news_rss import (
    DEFAULT_NEWS_FEEDS,
    NewsRssError,
    NewsRssService,
    ParsedNewsEntry,
    html_to_text,
    news_external_id,
    parse_rss_entry,
)
from app.workers.celery_app import celery_app
from app.workers.tasks import (
    _dispatch_news_chat,
    _dispatch_paper_chat,
    daily_dedupe_key,
    uses_daily_dedupe,
)


def _settings() -> Settings:
    return Settings(_env_file=None, openai_model="fake-model")


def _entry(
    *,
    external_id: str = "guid-1",
    title: str = "Open model release",
    summary: str = "A transformer checkpoint is now public.",
    url: str = "https://example.com/news/1",
    published_at: datetime | None = None,
) -> ParsedNewsEntry:
    return ParsedNewsEntry(
        external_id=external_id,
        title=title,
        summary=summary,
        url=url,
        author="Editor",
        published_at=published_at or datetime.now(UTC),
        raw={"guid": external_id},
    )


class _FakeNewsResult(list[object]):
    def scalars(self) -> list[object]:
        return []


class _FakeNewsSession:
    def __init__(
        self,
        *,
        feeds: list[NewsFeed] | None = None,
        chat: FeishuChat | None = None,
        item_rows: list[tuple[NewsItem, NewsFeed]] | None = None,
        profiles: list[MemberProfile] | None = None,
        prefs: list[object] | None = None,
        matches: list[object] | None = None,
    ):
        self.feeds = feeds or []
        self.chat = chat
        self.item_rows = item_rows or []
        self.profiles = profiles or []
        self.prefs = prefs or []
        self.matches = matches or []
        self.items: dict[tuple[int, str], NewsItem] = {}
        self.added: list[object] = []
        self.logs: list[object] = []
        self.commits = 0
        self._next_id = 1
        self._next_log_id = 1

    def _stmt_text(self, stmt: object) -> str:
        return str(stmt).lower()

    def scalars(self, stmt: object) -> list[object]:
        text = self._stmt_text(stmt)
        columns = getattr(stmt, "column_descriptions", [])
        if len(columns) == 1 and columns[0]["expr"] is NewsFeed.id:
            params = stmt.compile().params
            return [
                feed.id
                for feed in self.feeds
                if feed.enabled
                and feed.source_kind == "member_web"
                and feed.owner_open_id in params.values()
            ]
        if "member_news_feed_prefs" in text:
            return list(self.prefs)
        if "member_profiles" in text:
            return list(self.profiles)
        if "news_matches" in text:
            return list(self.matches)
        if "news_feeds" in text:
            return [feed for feed in self.feeds if feed.enabled]
        if self.chat is not None:
            return []
        return list(self.feeds)

    def scalar(self, stmt: object) -> object | None:
        text = self._stmt_text(stmt)
        if "news_push_logs" in text:
            return self.logs[-1] if self.logs else None
        if "news_matches" in text:
            return None
        if "feishu_chats" in text:
            return self.chat
        if "news_items" in text:
            if len(self.items) == 1:
                return next(iter(self.items.values()))
            return None
        if self.chat is not None:
            return self.chat
        if len(self.items) == 1:
            return next(iter(self.items.values()))
        return None

    def execute(self, _stmt: object) -> list[object]:
        return _FakeNewsResult(self.item_rows)

    def add(self, item: object) -> None:
        self.added.append(item)
        if isinstance(item, NewsItem):
            if item.id is None:
                item.id = self._next_id
                self._next_id += 1
            self.items[(item.feed_id, item.external_id)] = item
        if isinstance(item, NewsPushLog):
            if getattr(item, "id", None) is None:
                item.id = self._next_log_id
                self._next_log_id += 1
            self.logs.append(item)

    def flush(self) -> None:
        return None

    def begin_nested(self) -> Any:
        return nullcontext()

    def commit(self) -> None:
        self.commits += 1

    def refresh(self, instance: object, attributes: list[str] | None = None) -> None:
        pass

    def rollback(self) -> None:
        return None

    def get(self, model: object, ident: object) -> object | None:
        if getattr(model, "__name__", "") == "NewsPushLog":
            for log in self.logs:
                if getattr(log, "id", None) == ident:
                    return log
        return None


class _FakeRss:
    def __init__(self, by_url: dict[str, list[ParsedNewsEntry] | BaseException]) -> None:
        self.by_url = by_url
        self.calls: list[str] = []

    def fetch_feed(self, url: str) -> list[ParsedNewsEntry]:
        self.calls.append(url)
        result = self.by_url[url]
        if isinstance(result, BaseException):
            raise result
        return result

    def fetch_feed_result(self, url: str, *, etag: str | None = None) -> Any:
        from app.services.news_rss import FeedFetchResult

        return FeedFetchResult(self.fetch_feed(url), False, etag, datetime.now(UTC))


class _FakeFeishu:
    def __init__(self) -> None:
        self.cards: list[dict[str, object]] = []
        self.dm_cards: list[tuple[str, dict[str, object]]] = []
        self.request_ids: list[str | None] = []

    def send_card(
        self, chat_id: str, card: dict[str, object], *, request_id: str | None = None
    ) -> str:
        self.cards.append(card)
        self.request_ids.append(request_id)
        return "om_news"

    def send_card_to_user(
        self, open_id: str, card: dict[str, object], *, request_id: str | None = None
    ) -> str:
        self.dm_cards.append((open_id, card))
        self.request_ids.append(request_id)
        return f"om_dm_{len(self.dm_cards)}"


class _FakeLlm:
    def analyze_news(
        self, title: str, summary: str, source_name: str, members: list[MemberContext]
    ) -> NewsAnalysis:
        return NewsAnalysis(
            summary_zh=f"中文摘要：{title}",
            matches=[
                {
                    "member_profile_id": member.member_profile_id,
                    "score": 88,
                    "reason": "与研究方向相关",
                    "matched_keywords": ["transformer"],
                }
                for member in members
            ],
        )


def test_news_content_window_is_yesterday_in_shanghai() -> None:
    zone = ZoneInfo("Asia/Shanghai")
    push_local = datetime(2026, 9, 8, 10, 0, tzinfo=zone)
    content_date = news_content_date(push_local.date())
    assert content_date == date(2026, 9, 7)
    start, end = content_day_bounds(content_date, "Asia/Shanghai")
    assert start == datetime(2026, 9, 6, 16, 0, tzinfo=UTC)
    assert end == datetime(2026, 9, 7, 16, 0, tzinfo=UTC)
    in_window = datetime(2026, 9, 7, 15, 30, tzinfo=UTC)
    after_window = datetime(2026, 9, 7, 16, 0, tzinfo=UTC)
    assert start <= in_window < end
    assert not (start <= after_window < end)


def test_news_dedupe_key_is_isolated_from_paper_daily_key() -> None:
    assert daily_dedupe_key("oc_test", date(2026, 9, 8)) == "daily:oc_test:2026-09-08"
    assert news_dedupe_key("oc_test", date(2026, 9, 7)) == "news:oc_test:2026-09-07"
    assert uses_daily_dedupe("news_digest", None, "oc_test") is False
    assert uses_daily_dedupe("manual_news_digest", None, "oc_test") is False


def test_news_schedule_defaults_do_not_change_paper_push_time() -> None:
    payload = ChatCreate(chat_id="oc_test")
    assert payload.push_time == time(hour=14)
    assert payload.news_push_time == time(hour=10)
    assert payload.news_enabled is True
    assert FeishuChat.__table__.c.push_time.default.arg == time(hour=14)
    assert FeishuChat.__table__.c.news_push_time.default.arg == time(hour=10)
    assert "dispatch-news-ingest" in celery_app.conf.beat_schedule
    assert (
        celery_app.conf.beat_schedule["dispatch-news-ingest"]["task"]
        == "research_radar.dispatch_news_ingest"
    )


def test_paper_dispatch_creates_daily_digest_not_news(monkeypatch: Any) -> None:
    captured: dict[str, object] = {}

    def fake_daily_job(
        _session: object, chat: FeishuChat, digest_date: date, _push_at: datetime
    ) -> tuple[SimpleNamespace, bool]:
        captured["digest_date"] = digest_date
        captured["key"] = daily_dedupe_key(chat.chat_id, digest_date)
        return SimpleNamespace(id="daily-1", result={}, celery_task_id=None), True

    monkeypatch.setattr("app.workers.tasks._daily_job", fake_daily_job)
    monkeypatch.setattr(
        "app.workers.tasks.start_personalized_digest",
        SimpleNamespace(delay=lambda *_args, **_kwargs: SimpleNamespace(id="task-daily")),
    )
    monkeypatch.setattr(
        "app.workers.tasks.prepare_digest",
        SimpleNamespace(delay=lambda *_args, **_kwargs: SimpleNamespace(id="task-daily")),
    )
    chat = FeishuChat(chat_id="oc_x", push_time=time(9, 0), timezone="Asia/Shanghai")
    zone = ZoneInfo("Asia/Shanghai")
    local_now = datetime(2026, 9, 8, 8, 40, tzinfo=zone)
    prepared: list[str] = []
    _dispatch_paper_chat(
        SimpleNamespace(commit=lambda: None),  # type: ignore[arg-type]
        chat,
        now=local_now.astimezone(UTC),
        local_now=local_now,
        prepared=prepared,
        pushed=[],
        recovered=[],
    )
    assert captured["digest_date"] == date(2026, 9, 8)
    assert captured["key"] == "daily:oc_x:2026-09-08"
    assert prepared == ["daily-1"]


def test_news_dispatch_uses_yesterday_and_news_push_time(monkeypatch: Any) -> None:
    captured: dict[str, object] = {}

    def fake_news_job(
        _session: object, chat: FeishuChat, content_date: date, _push_at: datetime
    ) -> tuple[SimpleNamespace, bool]:
        captured["content_date"] = content_date
        captured["key"] = news_dedupe_key(chat.chat_id, content_date)
        return SimpleNamespace(id="news-1", result={}, celery_task_id=None), True

    monkeypatch.setattr("app.workers.tasks._news_job", fake_news_job)
    monkeypatch.setattr(
        "app.workers.tasks.prepare_news_digest",
        SimpleNamespace(delay=lambda *_args, **_kwargs: SimpleNamespace(id="task-news")),
    )
    chat = FeishuChat(
        chat_id="oc_x",
        news_enabled=True,
        news_push_time=time(10, 0),
        timezone="Asia/Shanghai",
    )
    zone = ZoneInfo("Asia/Shanghai")
    local_now = datetime(2026, 9, 8, 9, 40, tzinfo=zone)
    prepared: list[str] = []
    _dispatch_news_chat(
        SimpleNamespace(commit=lambda: None),  # type: ignore[arg-type]
        chat,
        now=local_now.astimezone(UTC),
        local_now=local_now,
        prepared=prepared,
        pushed=[],
        recovered=[],
    )
    assert captured["content_date"] == date(2026, 9, 7)
    assert captured["key"] == "news:oc_x:2026-09-07"
    assert prepared == ["news-1"]


def test_news_dispatch_waits_until_news_prepare_window(monkeypatch: Any) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("news job should not be created at paper push time")

    monkeypatch.setattr("app.workers.tasks._news_job", boom)
    chat = FeishuChat(
        chat_id="oc_x",
        news_enabled=True,
        news_push_time=time(10, 0),
        timezone="Asia/Shanghai",
    )
    local_now = datetime(2026, 9, 8, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    _dispatch_news_chat(
        SimpleNamespace(),  # type: ignore[arg-type]
        chat,
        now=local_now.astimezone(UTC),
        local_now=local_now,
        prepared=[],
        pushed=[],
        recovered=[],
    )


def test_disabled_news_chat_is_skipped(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "app.workers.tasks._news_job",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("skipped")),
    )
    chat = FeishuChat(chat_id="oc_x", news_enabled=False, news_push_time=time(10, 0))
    local_now = datetime(2026, 9, 8, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    _dispatch_news_chat(
        SimpleNamespace(),  # type: ignore[arg-type]
        chat,
        now=local_now.astimezone(UTC),
        local_now=local_now,
        prepared=[],
        pushed=[],
        recovered=[],
    )


def test_html_to_text_and_external_id() -> None:
    assert html_to_text("<p>Hello<br/>world</p>") == "Hello world"
    assert news_external_id("short-guid", "https://example.com") == "short-guid"
    hashed = news_external_id("x" * 200, "https://example.com/very-long")
    assert hashed
    assert len(hashed) <= 128


def test_parse_rss_entry_requires_title_url_and_date() -> None:
    assert parse_rss_entry({"title": "Only title"}) is None
    parsed = parse_rss_entry(
        {
            "id": "https://example.com/a",
            "title": "<b>Release</b>",
            "link": "https://example.com/a",
            "summary": "<p>Details</p>",
            "published": "2026-09-07T08:00:00Z",
            "author": "Staff",
        }
    )
    assert parsed is not None
    assert parsed.title == "Release"
    assert parsed.summary == "Details"
    assert parsed.published_at == datetime(2026, 9, 7, 8, 0, tzinfo=UTC)


def test_parse_rss_entry_drops_javascript_and_loopback_links() -> None:
    base = {
        "title": "Release",
        "published": "2026-09-07T08:00:00Z",
    }
    assert parse_rss_entry({**base, "link": "javascript:alert(1)"}) is None
    assert parse_rss_entry({**base, "link": "http://127.0.0.1/secret"}) is None


def _stub_public_http(monkeypatch: Any, response: httpx.Response) -> None:
    monkeypatch.setattr("app.services.news_rss.assert_public_http_url", lambda url, **_kwargs: url)
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kwargs: url)
    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(
            transport=httpx.MockTransport(lambda _request: response), timeout=timeout
        ),
    )


def test_rss_fetch_skips_duplicate_guid(monkeypatch: Any) -> None:
    xml = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <guid>https://example.com/same</guid>
        <title>First</title>
        <link>https://example.com/same</link>
        <pubDate>Mon, 07 Sep 2026 08:00:00 GMT</pubDate>
      </item>
      <item>
        <guid>https://example.com/same</guid>
        <title>Duplicate</title>
        <link>https://example.com/same?dup=1</link>
        <pubDate>Mon, 07 Sep 2026 09:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""
    request = httpx.Request("GET", "https://example.com/rss")
    response = httpx.Response(200, content=xml, request=request)
    _stub_public_http(monkeypatch, response)
    items = NewsRssService("test-agent").fetch_feed("https://example.com/rss")
    assert [item.title for item in items] == ["First"]


def test_rss_fetch_raises_after_http_500(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.news_rss.time.sleep", lambda _seconds: None)
    request = httpx.Request("GET", "https://example.com/rss")
    response = httpx.Response(500, request=request)
    _stub_public_http(monkeypatch, response)
    try:
        NewsRssService("test-agent").fetch_feed("https://example.com/rss")
        raise AssertionError("expected NewsRssError")
    except NewsRssError as exc:
        assert "failed" in str(exc)


def test_rss_fetch_rejects_html_landing_page(monkeypatch: Any) -> None:
    html = (
        b'<!DOCTYPE html>\n<html lang="zh-CN"><head><title>data service</title>'
        b"<style>*{box-sizing:border-box}</style></head><body>no rss</body></html>"
    )
    def site(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rss":
            return httpx.Response(302, headers={"location": "/landing"})
        return httpx.Response(
            200, content=html, headers={"content-type": "text/html; charset=utf-8"}
        )

    monkeypatch.setattr("app.services.news_rss.assert_public_http_url", lambda url, **_kwargs: url)
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kwargs: url)
    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(site), timeout=timeout),
    )
    try:
        NewsRssService("test-agent").fetch_feed("https://example.com/rss")
        raise AssertionError("expected NewsRssError")
    except NewsRssError as exc:
        message = str(exc)
        assert "网页" in message
        assert "example.com/landing" in message
        assert "not well-formed" not in message


def test_rss_fetch_parses_xml_even_if_content_type_is_html(monkeypatch: Any) -> None:
    xml = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <guid>https://example.com/ok</guid>
        <title>Ok</title>
        <link>https://example.com/ok</link>
        <pubDate>Mon, 07 Sep 2026 08:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""
    request = httpx.Request("GET", "https://example.com/rss")
    response = httpx.Response(
        200,
        content=xml,
        headers={"content-type": "text/html; charset=utf-8"},
        request=request,
    )
    _stub_public_http(monkeypatch, response)
    items = NewsRssService("test-agent").fetch_feed("https://example.com/rss")
    assert [item.title for item in items] == ["Ok"]


def test_ingest_skips_failed_feed_and_stores_new_items() -> None:
    good = NewsFeed(id=1, name="good", url="https://good.example/rss", enabled=True)
    bad = NewsFeed(id=2, name="bad", url="https://bad.example/rss", enabled=True)
    session = _FakeNewsSession(feeds=[good, bad])
    recent = datetime.now(UTC) - timedelta(hours=2)
    rss = _FakeRss(
        {
            good.url: [_entry(published_at=recent)],
            bad.url: RuntimeError("HTTP 500"),
        }
    )
    service = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        rss_service=rss,  # type: ignore[arg-type]
        connect_limiter=False,
    )
    result = service.ingest()
    assert result["failed"] == ["bad"]
    assert result["stored"] == 1
    assert bad.last_error == "HTTP 500"
    assert good.last_error is None
    assert session.scalar(None) is not None
    duplicate = service.ingest()
    assert duplicate["stored"] == 0


def test_keyword_negative_excludes_item() -> None:
    haystack = "crypto wallet airdrop\nnew token"
    assert keyword_prefilter_keep(haystack, ["transformer"], ["crypto"]) is False
    assert keyword_prefilter_keep("open transformer weights", ["transformer"], ["crypto"]) is True
    assert (
        keyword_prefilter_keep("openai journalism", ["transformer"], [], require_positive=False)
        is True
    )
    assert (
        keyword_prefilter_keep("crypto wallet", ["transformer"], ["crypto"], require_positive=False)
        is False
    )
    feed = NewsFeed(id=1, name="HF", url="https://example.com/rss")
    profile = MemberProfile(
        primary_chat_id="oc_x",
        open_id="ou_1",
        keywords=["transformer"],
        negative_keywords=["crypto"],
        profile_data={},
    )
    rows = [
        (
            NewsItem(
                feed_id=1,
                external_id="keep",
                title="Open transformer weights",
                summary="release",
                url="https://example.com/keep",
                published_at=datetime.now(UTC),
            ),
            feed,
        ),
        (
            NewsItem(
                feed_id=1,
                external_id="unrelated",
                title="OpenAI journalism program",
                summary="newsroom grant",
                url="https://example.com/unrelated",
                published_at=datetime.now(UTC),
            ),
            feed,
        ),
        (
            NewsItem(
                feed_id=1,
                external_id="drop",
                title="Crypto wallet",
                summary="airdrop token",
                url="https://example.com/drop",
                published_at=datetime.now(UTC),
            ),
            feed,
        ),
    ]
    session = _FakeNewsSession()
    kept = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        connect_limiter=False,
    )._prefilter(rows, [profile])
    assert [item.title for item, _feed in kept] == [
        "Open transformer weights",
        "OpenAI journalism program",
    ]


def test_empty_yesterday_is_silent() -> None:
    chat = FeishuChat(
        chat_id="oc_x",
        timezone="Asia/Shanghai",
        push_config={"night_silence": {"enabled": False}},
    )
    session = _FakeNewsSession(chat=chat)
    feishu = _FakeFeishu()
    job = SimpleNamespace(
        id="job-empty",
        chat_id="oc_x",
        digest_date=date(2026, 9, 7),
        result={},
        status="pending",
        progress=0,
        error=None,
        started_at=None,
        finished_at=None,
        parameters={},
    )
    service = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        feishu=feishu,  # type: ignore[arg-type]
        llm=_FakeLlm(),  # type: ignore[arg-type]
        connect_limiter=False,
    )
    result = service.run(job, force=True)  # type: ignore[arg-type]
    assert result["push"]["summary_sent"] is False
    assert result["push"]["reason"] == "empty"
    assert feishu.cards == []


def test_news_digest_card_title_and_search_section() -> None:
    card = build_news_digest_card(
        [
            NewsDigestItem(
                news_item_id=1,
                title="Model drop",
                url="https://example.com/a",
                summary_zh="实验室发布了新模型。",
                source_name="Hugging Face Blog",
                members=[RecommendedMember(open_id="ou_1", score=90, reason="相关")],
            )
        ],
        content_date=date(2026, 9, 7),
    )
    serialized = str(card)
    assert "科研资讯 · 9月7日" in serialized
    assert "Hugging Face Blog" in serialized
    assert '<at id="ou_1"></at>' in serialized
    personal = build_news_digest_card(
        [
            NewsDigestItem(
                news_item_id=1,
                title="Model drop",
                url="https://example.com/a",
                summary_zh="实验室发布了新模型。",
                source_name="Hugging Face Blog",
                members=[RecommendedMember(open_id="ou_1", score=90, reason="相关")],
            )
        ],
        content_date=date(2026, 9, 7),
        personal=True,
    )
    assert "<at" not in str(personal)
    extras = news_search_elements(
        [
            NewsSearchHit(
                title="Related news",
                url="https://example.com/b",
                source_name="机器之心",
                published_at=datetime(2026, 9, 7, tzinfo=UTC),
                summary="短摘要",
            )
        ]
    )
    assert extras
    assert "相关资讯" in str(extras)


def test_seed_feed_list_excludes_closed_jiqizhixin() -> None:
    assert len(DEFAULT_NEWS_FEEDS) == 8
    names = [name for name, _url, _home in DEFAULT_NEWS_FEEDS]
    assert "机器之心" not in names
    assert "Hugging Face Blog" in names
    assert "AIHOT 精选" in names
    assert "Anthropic" not in names


def test_search_card_appends_related_news(monkeypatch: Any) -> None:
    from app.services.pipeline import PipelineService

    service = object.__new__(PipelineService)
    service._session = None  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "app.services.news_pipeline.search_news_items",
        lambda *_args, **_kwargs: [
            NewsSearchHit(
                title="Related news",
                url="https://example.com/n",
                source_name="机器之心",
                published_at=datetime(2026, 9, 7, tzinfo=UTC),
                summary="短摘要",
            )
        ],
    )
    job = SimpleNamespace(parameters={"query": "transformer"})
    card: dict[str, object] = {
        "elements": [
            {"tag": "markdown", "content": "paper"},
            {"tag": "note", "elements": [{"tag": "plain_text", "content": "disclaimer"}]},
        ]
    }
    updated = PipelineService._with_news_search(service, job, card)  # type: ignore[arg-type]
    elements = updated["elements"]
    assert isinstance(elements, list)
    assert elements[-1]["tag"] == "note"
    assert "相关资讯" in str(elements)
    assert elements[0]["tag"] == "markdown"
    assert elements[0]["content"] == "paper"


def test_analyze_news_uses_news_prompt_not_paper_fields() -> None:
    service = object.__new__(LlmService)
    captured: dict[str, str] = {}

    def fake_json(system: str, user: str) -> dict[str, object]:
        captured["system"] = system
        captured["user"] = user
        return {
            "summary_zh": "一句话摘要",
            "matches": [
                {
                    "member_profile_id": 1,
                    "score": 70,
                    "reason": "相关",
                    "matched_keywords": ["llm"],
                }
            ],
        }

    service._json_completion = fake_json  # type: ignore[method-assign]
    analysis = service.analyze_news(
        "Title",
        "Summary",
        "OpenAI News",
        [
            MemberContext(
                member_profile_id=1,
                open_id="ou",
                research_direction="LLM",
                keywords=["llm"],
            )
        ],
    )
    assert "not a paper" in captured["system"]
    assert "methods or limitations" in captured["system"]
    assert analysis.summary_zh == "一句话摘要"
    assert analysis.matches[0].score == 70


def _news_job(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": "job-news",
        "chat_id": "oc_x",
        "digest_date": date(2026, 9, 7),
        "result": {},
        "status": "pending",
        "progress": 0,
        "error": None,
        "started_at": None,
        "finished_at": None,
        "parameters": {},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _news_item(
    news_id: int,
    feed: NewsFeed,
    title: str,
    *,
    summary: str = "transformer checkpoint release",
) -> NewsItem:
    return NewsItem(
        id=news_id,
        feed_id=feed.id,
        external_id=f"ext-{news_id}",
        title=title,
        summary=summary,
        url=f"https://example.com/n/{news_id}",
        author="",
        published_at=datetime(2026, 9, 7, 8, tzinfo=UTC),
        summary_zh="",
        raw={},
    )


def _news_profile(profile_id: int, open_id: str) -> MemberProfile:
    return MemberProfile(
        id=profile_id,
        primary_chat_id="oc_x",
        open_id=open_id,
        name=open_id,
        research_direction="LLM",
        keywords=["transformer"],
        negative_keywords=[],
        profile_data={},
        enabled=True,
    )


def _qualified_news_match(item: NewsItem) -> NewsMatch:
    from app.services.combined_recommendations import fingerprint
    from app.services.news_relevance import POLICY_VERSION, news_input_hash
    from app.services.pipeline import to_member_context

    context = to_member_context(_news_profile(1, "ou_a"))
    return NewsMatch(
        news_item_id=item.id,
        member_profile_id=1,
        score=80,
        reason="匹配依据",
        matched_keywords=[],
        combined_evidence={
            "personal_score": 80,
            "personal_reason": "匹配依据",
            "personal_hash": fingerprint(context, personal=True),
            "context_hash": fingerprint(context),
            "lab_hits": [],
            "relevance_check": {"policy": POLICY_VERSION, "content_hash": news_input_hash(item)},
        },
    )


def test_group_prepare_ignores_member_rss_and_disabled_official() -> None:
    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    member = NewsFeed(
        id=2,
        name="Custom",
        url="https://member.example/rss",
        source_kind="member_rss",
        enabled=True,
    )
    chat = FeishuChat(chat_id="oc_x", timezone="Asia/Shanghai", push_config={})
    official_item = _news_item(10, official, "Open transformer weights")
    member_item = _news_item(11, member, "Private transformer blog")
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official, member],
        item_rows=[(official_item, official), (member_item, member)],
        profiles=[_news_profile(1, "ou_a")],
    )
    result = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        llm=_FakeLlm(),  # type: ignore[arg-type]
        connect_limiter=False,
    ).prepare(_news_job())  # type: ignore[arg-type]
    payload = result["chats"]["oc_x"]
    assert payload["mode"] == "group"
    assert payload["news_item_ids"] == [10]


def test_direct_prepare_uses_effective_feeds_per_member() -> None:
    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    member_feed = NewsFeed(
        id=2,
        name="Custom",
        url="https://member.example/rss",
        source_kind="member_rss",
        enabled=True,
    )
    chat = FeishuChat(
        chat_id="oc_x",
        timezone="Asia/Shanghai",
        push_config={"news_push_mode": "direct"},
    )
    official_item = _news_item(10, official, "Open transformer weights")
    member_item = _news_item(11, member_feed, "Private transformer blog")
    prefs = [
        MemberNewsFeedPref(open_id="ou_b", feed_id=1, enabled=False),
        MemberNewsFeedPref(open_id="ou_b", feed_id=2, enabled=True),
    ]
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official, member_feed],
        item_rows=[(official_item, official), (member_item, member_feed)],
        profiles=[_news_profile(1, "ou_a"), _news_profile(2, "ou_b")],
        prefs=prefs,
    )
    result = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        llm=_FakeLlm(),  # type: ignore[arg-type]
        connect_limiter=False,
    ).prepare(_news_job())  # type: ignore[arg-type]
    members = result["chats"]["oc_x"]["members"]
    assert members["ou_a"]["news_item_ids"] == [10]
    assert members["ou_b"]["news_item_ids"] == [11]


def test_direct_prepare_groups_shared_candidates_once_for_41_members(monkeypatch: Any) -> None:
    feed = NewsFeed(
        id=1,
        name="Official",
        url="https://example.org/feed",
        source_kind="official_rss",
        enabled=True,
    )
    profiles = [_news_profile(number, f"ou_{number}") for number in range(1, 42)]
    rows = [
        (_news_item(number, feed, f"Transformer release {number}"), feed) for number in range(1, 4)
    ]
    session = _FakeNewsSession(
        chat=FeishuChat(
            chat_id="oc_x", timezone="Asia/Shanghai", push_config={"news_push_mode": "direct"}
        ),
        feeds=[feed],
        item_rows=rows,
        profiles=profiles,
    )
    batch_sizes: list[int] = []

    class CountingLlm(_FakeLlm):
        def analyze_news(
            self, title: str, summary: str, source_name: str, members: list[MemberContext]
        ) -> NewsAnalysis:
            batch_sizes.append(len(members))
            return super().analyze_news(title, summary, source_name, members)

    service = NewsPipelineService(
        session,
        settings=_settings().model_copy(update={"discovery_analyze_max_members": 8}),
        llm=CountingLlm(),
        connect_limiter=False,
    )
    grouped_counts: list[int] = []

    def group_once(items: list[tuple[NewsItem, NewsFeed]]) -> list[tuple[NewsItem, NewsFeed]]:
        grouped_counts.append(len(items))
        return items

    monkeypatch.setattr(service, "_group_rows", group_once)
    result = service.prepare(_news_job())
    assert grouped_counts == [3]
    assert len(batch_sizes) == 18 and max(batch_sizes) == 8
    assert len(result["chats"]["oc_x"]["members"]) == 41
    assert result["qualified_pairs"] == 123


def test_zero_news_matches_are_visible_as_filtered_empty_result() -> None:
    feed = NewsFeed(
        id=1,
        name="Official",
        url="https://example.org/feed",
        source_kind="official_rss",
        enabled=True,
    )
    item = _news_item(1, feed, "Transformer release")
    session = _FakeNewsSession(
        chat=FeishuChat(
            chat_id="oc_x", timezone="Asia/Shanghai", push_config={"news_push_mode": "direct"}
        ),
        feeds=[feed],
        item_rows=[(item, feed)],
        profiles=[_news_profile(1, "ou_a")],
    )

    class ZeroLlm(_FakeLlm):
        def analyze_news(
            self, title: str, summary: str, source_name: str, members: list[MemberContext]
        ) -> NewsAnalysis:
            result = super().analyze_news(title, summary, source_name, members)
            for match in result.matches:
                match.score = 0
            return result

    result = NewsPipelineService(
        session,
        settings=_settings(),
        llm=ZeroLlm(),
        connect_limiter=False,
    ).prepare(_news_job())
    assert result["qualified_pairs"] == 0
    assert result["empty_reason"] == "filtered"


def test_force_news_push_still_honors_job_cancellation() -> None:
    from app.services.jobs import JobCancelledError

    feishu = _FakeFeishu()
    service = NewsPipelineService(
        _FakeNewsSession(),
        settings=_settings(),
        feishu=feishu,
        connect_limiter=False,
    )
    with pytest.raises(JobCancelledError):
        service.push(_news_job(status="cancelled"), force=True)
    assert not feishu.cards and not feishu.dm_cards


def test_direct_prepare_keeps_unrelated_direction_items() -> None:
    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    chat = FeishuChat(
        chat_id="oc_x",
        timezone="Asia/Shanghai",
        push_config={"news_push_mode": "direct"},
    )
    item = _news_item(
        10,
        official,
        "OpenAI journalism program",
        summary="newsroom grant for independent media",
    )
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official],
        item_rows=[(item, official)],
        profiles=[_news_profile(1, "ou_a")],
    )
    result = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        llm=_FakeLlm(),  # type: ignore[arg-type]
        connect_limiter=False,
    ).prepare(_news_job())  # type: ignore[arg-type]
    assert result["prepared"] == 1
    assert result["chats"]["oc_x"]["members"]["ou_a"]["news_item_ids"] == [10]


def test_group_prepare_excludes_low_score_items() -> None:
    class _LowScoreLlm:
        def analyze_news(
            self, title: str, summary: str, source_name: str, members: list[MemberContext]
        ) -> NewsAnalysis:
            return NewsAnalysis(
                summary_zh=f"摘要：{title}",
                matches=[
                    {
                        "member_profile_id": member.member_profile_id,
                        "score": 10,
                        "reason": "弱相关",
                        "matched_keywords": [],
                    }
                    for member in members
                ],
            )

    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    chat = FeishuChat(chat_id="oc_x", timezone="Asia/Shanghai", push_config={})
    item = _news_item(
        10,
        official,
        "OpenAI journalism program",
        summary="newsroom grant for independent media",
    )
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official],
        item_rows=[(item, official)],
        profiles=[_news_profile(1, "ou_a")],
    )
    result = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        llm=_LowScoreLlm(),  # type: ignore[arg-type]
        connect_limiter=False,
    ).prepare(_news_job())  # type: ignore[arg-type]
    assert result["prepared"] == 0
    assert result["chats"]["oc_x"]["news_item_ids"] == []


def test_score_items_keeps_item_when_llm_fails() -> None:
    class _BoomLlm:
        def analyze_news(
            self, title: str, summary: str, source_name: str, members: list[MemberContext]
        ) -> NewsAnalysis:
            raise RuntimeError("llm down")

    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    item = _news_item(10, official, "OpenAI journalism program", summary="newsroom grant")
    session = _FakeNewsSession(feeds=[official], item_rows=[(item, official)])
    scored = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        llm=_BoomLlm(),  # type: ignore[arg-type]
        connect_limiter=False,
    )._score_items([(item, official)], [_news_profile(1, "ou_a")])
    assert len(scored) == 1
    assert scored[0].news_item_id == 10
    assert scored[0].members == []
    assert "newsroom grant" in scored[0].summary_zh


def test_direct_push_sends_dm_not_group_card() -> None:
    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    item = _news_item(10, official, "Open transformer weights")
    chat = FeishuChat(
        chat_id="oc_x",
        timezone="Asia/Shanghai",
        push_config={"news_push_mode": "direct", "night_silence": {"enabled": False}},
    )
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official],
        item_rows=[(item, official)],
        profiles=[_news_profile(1, "ou_a")],
        matches=[_qualified_news_match(item)],
    )
    feishu = _FakeFeishu()
    job = _news_job(
        result={
            "chats": {
                "oc_x": {
                    "mode": "direct",
                    "news_item_ids": [10],
                    "members": {"ou_a": {"news_item_ids": [10]}},
                }
            },
            "prepared": 1,
        }
    )
    result = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        feishu=feishu,  # type: ignore[arg-type]
        connect_limiter=False,
    ).push(job, force=True)  # type: ignore[arg-type]
    assert result["push"]["summary_sent"] is True
    assert feishu.cards == []
    assert feishu.dm_cards[0][0] == "ou_a"
    assert "<at" not in str(feishu.dm_cards[0][1])
    assert session.logs
    assert "ou_a" in session.logs[0].pushed_to_open_ids


def test_direct_push_does_not_fallback_to_group() -> None:
    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    item = _news_item(10, official, "Open transformer weights")
    chat = FeishuChat(
        chat_id="oc_x",
        timezone="Asia/Shanghai",
        push_config={"news_push_mode": "direct", "night_silence": {"enabled": False}},
    )
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official],
        item_rows=[(item, official)],
        profiles=[_news_profile(1, "ou_a")],
        matches=[_qualified_news_match(item)],
    )

    class _FailingDm(_FakeFeishu):
        def send_card_to_user(
            self, open_id: str, card: dict[str, object], *, request_id: str | None = None
        ) -> str:
            raise RuntimeError("dm down")

    feishu = _FailingDm()
    job = _news_job(
        result={
            "chats": {
                "oc_x": {
                    "mode": "direct",
                    "news_item_ids": [10],
                    "members": {"ou_a": {"news_item_ids": [10]}},
                }
            },
            "prepared": 1,
        }
    )
    try:
        NewsPipelineService(
            session,  # type: ignore[arg-type]
            settings=_settings(),
            feishu=feishu,  # type: ignore[arg-type]
            connect_limiter=False,
        ).push(job, force=True)  # type: ignore[arg-type]
        raise AssertionError("expected DM failure to raise")
    except RuntimeError as exc:
        assert "dm down" in str(exc)
    assert feishu.cards == []
    assert session.logs
    assert session.logs[0].status == "failed"


def test_search_news_items_sql_restricts_official_rss() -> None:
    class _Recorder:
        def execute(self, stmt: object) -> list[object]:
            self.stmt = stmt
            return []

    recorder = _Recorder()
    search_news_items(recorder, "transformer")  # type: ignore[arg-type]
    compiled = str(recorder.stmt.compile(compile_kwargs={"literal_binds": True})).lower()
    assert "official_rss" in compiled


@pytest.fixture(autouse=True)
def fake_session_event_persistence(monkeypatch):
    from app.services import content_events
    from app.services.content_events import persist_fact_groups

    def persist(session, records, groups):
        if isinstance(session, _FakeNewsSession):
            return {record.key: None for record in records}
        return persist_fact_groups(session, records, groups)

    monkeypatch.setattr(content_events, "persist_fact_groups", persist)


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 410])
def test_rss_fetch_does_not_retry_permanent_4xx(monkeypatch: Any, status_code: int) -> None:
    calls = 0
    sleeps: list[float] = []
    monkeypatch.setattr("app.services.news_rss.time.sleep", sleeps.append)
    monkeypatch.setattr("app.services.news_rss.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, request=request)

    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    with pytest.raises(NewsRssError):
        NewsRssService("test-agent").fetch_feed("https://example.com/rss")
    assert calls == 1
    assert sleeps == []


def test_rss_fetch_retries_503_and_does_not_sleep_for_aihot_transport_error(
    monkeypatch: Any,
) -> None:
    sleeps: list[float] = []
    calls = 0
    monkeypatch.setattr("app.services.news_rss.time.sleep", sleeps.append)
    monkeypatch.setattr("app.services.news_rss.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)

    def flaky_503(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, request=request)
        xml = b"""<?xml version="1.0"?><rss version="2.0"><channel>
          <item><guid>g1</guid><title>T</title><link>https://example.com/1</link>
          <pubDate>Mon, 07 Sep 2026 08:00:00 GMT</pubDate></item></channel></rss>"""
        return httpx.Response(200, content=xml, request=request)

    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(flaky_503), timeout=timeout),
    )
    items = NewsRssService("test-agent").fetch_feed("https://example.com/rss")
    assert len(items) == 1 and calls == 2 and sleeps == [1]

    # AIHOT transport errors must not sleep before breaking.
    sleeps.clear()
    monkeypatch.setattr("app.services.news_rss.assert_allowed_aihot_url", lambda url: url)

    def transport_boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(
            transport=httpx.MockTransport(transport_boom), timeout=timeout
        ),
    )
    with pytest.raises(NewsRssError):
        NewsRssService("test-agent")._fetch_feed_result("https://aihot.news/feed.xml")
    assert sleeps == []


def test_rss_fetch_rejects_redirect_from_custom_feed_to_aihot(monkeypatch: Any) -> None:
    fetched: list[str] = []
    monkeypatch.setattr("app.services.news_rss.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        return httpx.Response(
            302, headers={"location": "https://aihot.news/feed.xml"}, request=request
        )

    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )
    with pytest.raises(NewsRssError, match="AIHOT"):
        NewsRssService("test-agent").fetch_feed("https://custom.example/rss")
    assert fetched == ["https://custom.example/rss"]


def test_aihot_rss_expired_lease_does_not_discard_fetched_feed(monkeypatch: Any) -> None:
    from redis.exceptions import LockNotOwnedError

    from app.services.news_rss import FeedFetchResult

    class _ExpiredLease:
        def acquire(self, blocking: bool = False) -> bool:
            return True

        def owned(self) -> bool:
            return True

        def release(self) -> None:
            raise LockNotOwnedError("Cannot release a lock that's no longer owned")

    class _FakeRedis:
        def __init__(self) -> None:
            self.store: dict[str, str] = {}

        def get(self, key: str) -> str | None:
            return self.store.get(key)

        def set(self, key: str, value: str, ex: int | None = None) -> bool:
            self.store[key] = value
            return True

        def delete(self, key: str) -> int:
            return 1 if self.store.pop(key, None) is not None else 0

        def lock(self, *_args: object, **_kwargs: object) -> _ExpiredLease:
            return _ExpiredLease()

    service = NewsRssService("test-agent", redis=_FakeRedis())
    expected = FeedFetchResult([_entry()], False, '"etag-1"', datetime.now(UTC), datetime.now(UTC))
    monkeypatch.setattr(service, "_fetch_feed_result", lambda _url, etag=None: expected)
    result = service.fetch_feed_result("https://aihot.news/feed.xml")
    assert len(result.entries) == 1
    assert result.etag == '"etag-1"'


def test_news_push_uses_deterministic_request_id_and_retry_push_clears_dedupe_key(
    monkeypatch: Any,
) -> None:
    from app.workers import tasks

    official = NewsFeed(
        id=1,
        name="Official",
        url="https://official.example/rss",
        source_kind="official_rss",
        enabled=True,
    )
    item = _news_item(10, official, "Open transformer weights")
    chat = FeishuChat(
        chat_id="oc_x",
        timezone="Asia/Shanghai",
        push_config={"news_push_mode": "group", "night_silence": {"enabled": False}},
    )
    session = _FakeNewsSession(
        chat=chat,
        feeds=[official],
        item_rows=[(item, official)],
        profiles=[_news_profile(1, "ou_a")],
        matches=[_qualified_news_match(item)],
    )
    feishu = _FakeFeishu()
    job = _news_job(
        result={
            "chats": {"oc_x": {"mode": "group", "news_item_ids": [10]}},
            "prepared": 1,
        }
    )
    NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        feishu=feishu,  # type: ignore[arg-type]
        connect_limiter=False,
    ).push(job, force=True)  # type: ignore[arg-type]
    first_id = feishu.request_ids[0]
    assert first_id and len(first_id) == 36

    # Re-pushing same job produces the exact same deterministic request_id.
    NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        feishu=feishu,  # type: ignore[arg-type]
        connect_limiter=False,
    ).push(job, force=True)  # type: ignore[arg-type]
    assert feishu.request_ids[1] == first_id

    # retry_push clears news_push_retry:{job_id} so a second rate-limit hit can reschedule.
    class _MemRedis:
        def __init__(self) -> None:
            self.keys: set[str] = {"news_push_retry:job-rl"}

        def delete(self, key: str) -> int:
            self.keys.discard(key)
            return 1

        def set(self, key: str, _val: str, nx: bool = False, ex: int | None = None) -> bool:
            if nx and key in self.keys:
                return False
            self.keys.add(key)
            return True

    mem_redis = _MemRedis()
    rescheduled: list[dict[str, object]] = []
    rl_job = _news_job(id="job-rl", kind="news_digest")

    class _CtxSession(_FakeNewsSession):
        def __enter__(self) -> "_CtxSession":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def get(self, _model: object, ident: object) -> object | None:
            return rl_job if ident == "job-rl" else None

    class _DeniedLimiter:
        def __init__(self, redis: _MemRedis) -> None:
            self.redis = redis

        def allow(self, _key: str, window: int | None = None) -> tuple[bool, int]:
            return False, 45

    monkeypatch.setattr(tasks, "_redis", lambda decode_responses=False: mem_redis)
    monkeypatch.setattr(tasks, "SessionLocal", lambda: _CtxSession(chat=chat))
    monkeypatch.setattr(
        "app.services.news_pipeline.SlidingWindowLimiter", lambda _r: _DeniedLimiter(mem_redis)
    )
    monkeypatch.setattr("app.services.news_pipeline.get_redis", lambda: mem_redis)
    monkeypatch.setattr(
        tasks.retry_push,
        "apply_async",
        lambda **kw: rescheduled.append(kw),
    )

    outcome = tasks.retry_push("job-rl")
    assert outcome["push"]["status"] == "rate_limited"
    assert len(rescheduled) == 1
    assert rescheduled[0]["kwargs"] == {"job_id": "job-rl"}
    assert rescheduled[0]["countdown"] == 45


def test_ingest_force_bypasses_non_aihot_cooldown_but_preserves_aihot_cooldown() -> None:
    future = datetime.now(UTC) + timedelta(minutes=25)
    normal = NewsFeed(
        id=1, name="Blog", url="https://blog.example/rss", enabled=True, next_fetch_at=future
    )
    aihot = NewsFeed(
        id=2, name="AIHOT", url="https://aihot.news/feed.xml", enabled=True, next_fetch_at=future
    )
    session = _FakeNewsSession(feeds=[normal, aihot])
    rss = _FakeRss({normal.url: [_entry()], aihot.url: [_entry(external_id="a1")]})
    service = NewsPipelineService(
        session,  # type: ignore[arg-type]
        settings=_settings(),
        rss_service=rss,  # type: ignore[arg-type]
        connect_limiter=False,
    )

    # Without force, both feeds stay deferred.
    service.ingest(desktop_delivery=True, force=False)
    assert rss.calls == []

    # With force=True, non-AIHOT feed refreshes immediately while AIHOT respects next_fetch_at.
    service.ingest(desktop_delivery=True, force=True)
    assert rss.calls == [normal.url]
