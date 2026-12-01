from datetime import UTC, datetime
from types import SimpleNamespace

from app.db.models import MemberNewsFeedPref, NewsFeed, NewsItem, NewsPushLog
from app.services.news_feeds import (
    MEMBER_RSS,
    OFFICIAL_RSS,
    NewsFeedPrefError,
    effective_feed_ids,
    news_item_matches_search,
    news_log_visible_to_member,
    save_member_feed_prefs,
)


def _official(feed_id: int, *, enabled: bool = True) -> NewsFeed:
    return NewsFeed(
        id=feed_id,
        name=f"Official {feed_id}",
        url=f"https://official.example/{feed_id}.xml",
        source_kind=OFFICIAL_RSS,
        enabled=enabled,
        homepage=None,
    )


def _member_feed(feed_id: int) -> NewsFeed:
    return NewsFeed(
        id=feed_id,
        name=f"Custom {feed_id}",
        url=f"https://member.example/{feed_id}.xml",
        source_kind=MEMBER_RSS,
        enabled=True,
        homepage=None,
    )


def test_effective_feeds_inherit_enabled_official_only() -> None:
    official_on = _official(1, enabled=True)
    official_off = _official(2, enabled=False)
    member = _member_feed(3)
    assert effective_feed_ids(
        official_feeds=[official_on, official_off, member], prefs=[]
    ) == {1}


def test_effective_feeds_customized_can_disable_official_and_add_member() -> None:
    official = _official(1)
    prefs = [
        MemberNewsFeedPref(open_id="ou_x", feed_id=1, enabled=False),
        MemberNewsFeedPref(open_id="ou_x", feed_id=9, enabled=True),
    ]
    assert effective_feed_ids(official_feeds=[official], prefs=prefs) == {9}


def test_news_log_visibility_is_chat_and_recipient_scoped() -> None:
    log = NewsPushLog(
        chat_id="chat_a",
        news_item_id=1,
        status="success",
        pushed_to_open_ids=["ou_student"],
    )
    assert news_log_visible_to_member(
        log, open_id="ou_student", member_chat_ids={"chat_a"}
    )
    assert not news_log_visible_to_member(
        log, open_id="ou_other", member_chat_ids={"chat_a"}
    )
    assert not news_log_visible_to_member(
        log, open_id="ou_student", member_chat_ids={"chat_b"}
    )


def test_news_item_keyword_search() -> None:
    item = NewsItem(
        feed_id=1,
        external_id="e1",
        title="Open transformer weights",
        summary="release notes",
        summary_zh="开放权重",
        url="https://example.com/n",
        published_at=datetime(2026, 9, 7, tzinfo=UTC),
    )
    assert news_item_matches_search(item, "transformer")
    assert news_item_matches_search(item, "开放")
    assert not news_item_matches_search(item, "crypto")


class _FeedStore:
    def __init__(
        self, feeds: list[NewsFeed], prefs: list[MemberNewsFeedPref] | None = None
    ) -> None:
        self.feeds = list(feeds)
        self.prefs = list(prefs or [])
        self._next_id = max((feed.id or 0) for feed in feeds) + 1

    def _text(self, stmt: object) -> str:
        return str(stmt).lower()

    def scalars(self, stmt: object) -> list[object]:
        text = self._text(stmt)
        if "member_news_feed_prefs" in text:
            return list(self.prefs)
        return list(self.feeds)

    def scalar(self, stmt: object) -> object | None:
        for feed in self.feeds:
            if feed.url and feed.url in str(stmt):
                return feed
        return None

    def add(self, item: object) -> None:
        if isinstance(item, NewsFeed):
            if item.id is None:
                item.id = self._next_id
                self._next_id += 1
            self.feeds.append(item)
        if isinstance(item, MemberNewsFeedPref):
            self.prefs.append(item)

    def delete(self, item: object) -> None:
        self.prefs = [pref for pref in self.prefs if pref is not item]

    def flush(self) -> None:
        return None


class _FakeRss:
    def fetch_feed(self, url: str) -> list[object]:
        if "bad" in url:
            raise Exception("nope")
        return [SimpleNamespace()]


def test_save_prefs_marks_customized_and_can_reset() -> None:
    official = _official(1)
    session = _FeedStore([official])
    saved = save_member_feed_prefs(
        session,  # type: ignore[arg-type]
        "ou_x",
        feeds=[(1, False)],
        rss=_FakeRss(),  # type: ignore[arg-type]
    )
    assert saved["customized"] is True
    assert saved["items"][0]["enabled"] is False
    reset = save_member_feed_prefs(
        session,  # type: ignore[arg-type]
        "ou_x",
        feeds=[],
        reset_to_default=True,
        rss=_FakeRss(),  # type: ignore[arg-type]
    )
    assert reset["customized"] is False
    assert reset["items"][0]["enabled"] is True


def test_save_prefs_adds_new_member_rss() -> None:
    official = _official(1)
    session = _FeedStore([official])

    class OkRss:
        def fetch_feed(self, url: str) -> list[object]:
            assert url == "https://new.example/rss.xml"
            return [SimpleNamespace()]

    saved = save_member_feed_prefs(
        session,  # type: ignore[arg-type]
        "ou_x",
        feeds=[(1, True)],
        add_url="https://new.example/rss.xml",
        add_name="My feed",
        rss=OkRss(),  # type: ignore[arg-type]
    )
    kinds = {item["source_kind"] for item in saved["items"]}
    assert MEMBER_RSS in kinds
    added = next(item for item in saved["items"] if item["is_member_added"])
    assert added["name"] == "My feed"
    assert added["enabled"] is True


def test_save_prefs_rejects_invalid_url() -> None:
    session = _FeedStore([_official(1)])
    try:
        save_member_feed_prefs(
            session,  # type: ignore[arg-type]
            "ou_x",
            feeds=[(1, True)],
            add_url="not-a-url",
        )
    except NewsFeedPrefError:
        return
    raise AssertionError("expected NewsFeedPrefError")


def test_save_prefs_rejects_loopback_url() -> None:
    session = _FeedStore([_official(1)])
    try:
        save_member_feed_prefs(
            session,  # type: ignore[arg-type]
            "ou_x",
            feeds=[(1, True)],
            add_url="http://127.0.0.1/rss",
        )
    except NewsFeedPrefError as exc:
        assert "内网" in str(exc) or "本机" in str(exc)
        return
    raise AssertionError("expected NewsFeedPrefError")


def test_save_prefs_flushes_deletes_before_reinsert(aihot_db) -> None:
    from sqlalchemy.orm import Session

    with aihot_db() as seed:
        feed = NewsFeed(
            name="Official flush",
            url="https://official.example/flush.xml",
            source_kind=OFFICIAL_RSS,
            enabled=True,
        )
        seed.add(feed)
        seed.commit()
        feed_id = feed.id

    bind = aihot_db.kw["bind"]
    with Session(bind=bind, autoflush=False) as session:
        save_member_feed_prefs(session, "ou_flush", feeds=[(feed_id, True)])
        session.commit()
        save_member_feed_prefs(session, "ou_flush", feeds=[(feed_id, False)])
        session.commit()
        prefs = (
            session.query(MemberNewsFeedPref)
            .filter(MemberNewsFeedPref.open_id == "ou_flush")
            .all()
        )
    assert len(prefs) == 1
    assert prefs[0].enabled is False
