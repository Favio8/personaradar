from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.db.models import NewsFeed, NewsItem
from app.db.models_follows import WebSourceWatch
from app.schemas.member_portal import MemberFollowCreate
from app.services.follow_service import create_follow, delete_follow, update_follow
from app.services.news_feeds import MEMBER_WEB
from app.services.web_fetch import FetchedPage
from app.services.web_source_monitor import check_due_web_sources, text_hash


def _page(text: str, title: str = "Lab News") -> FetchedPage:
    return FetchedPage(
        url="https://lab.example.edu/news",
        final_url="https://lab.example.edu/news",
        provider="direct",
        kind="html",
        body=None,
        text=text,
        title=title,
        description="",
        author="",
        published="",
        metadata={},
        status_code=200,
        fallback_reason=None,
        body_chars=len(text),
        duration_ms=10,
    )


def test_text_hash_ignores_whitespace() -> None:
    assert text_hash("hello  world\n") == text_hash("hello world")


def test_homepage_source_creates_web_watch_and_cleans_up(
    aihot_db: sessionmaker[Session],
) -> None:
    with aihot_db() as session:
        entity, follow, _warnings = create_follow(
            session,
            open_id="web_self",
            payload=MemberFollowCreate(
                kind="source",
                display_name="Example Lab",
                homepage="https://lab.example.edu/news",
            ),
        )
        feed = session.get(NewsFeed, entity.metadata_json["feed_id"])
        assert feed is not None
        assert feed.source_kind == MEMBER_WEB
        assert feed.visibility == "private"
        assert feed.owner_open_id == "web_self"
        assert entity.metadata_json["web_watch"] is True
        watch = session.query(WebSourceWatch).filter_by(entity_id=entity.id).one()
        assert watch.feed_id == feed.id
        assert watch.url == "https://lab.example.edu/news"

        update_follow(
            session,
            open_id="web_self",
            follow_id=follow.id,
            enabled=False,
            weight=None,
        )
        session.refresh(watch)
        assert watch.enabled is False

        assert delete_follow(session, open_id="web_self", follow_id=follow.id)
        assert session.query(WebSourceWatch).filter_by(entity_id=entity.id).count() == 0
        session.refresh(feed)
        assert feed.enabled is False


def test_web_watch_baselines_then_emits_only_changes(
    aihot_db: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    with aihot_db() as session:
        entity, _follow, _warnings = create_follow(
            session,
            open_id="web_self",
            payload=MemberFollowCreate(
                kind="source",
                display_name="Example Lab",
                homepage="https://lab.example.edu/news",
            ),
        )
        feed = session.get(NewsFeed, entity.metadata_json["feed_id"])
        session.commit()
        feed_id = feed.id

    pages = {"text": "first release"}
    with aihot_db() as session:
        first = check_due_web_sources(
            session,
            fetch_page_fn=lambda *args, **kwargs: _page(pages["text"]),
            now=now,
        )
        assert first["baseline"] == 1
        assert first["items"] == 0
        assert session.query(NewsItem).filter_by(feed_id=feed_id).count() == 0

        second = check_due_web_sources(
            session,
            fetch_page_fn=lambda *args, **kwargs: _page(pages["text"]),
            now=now + timedelta(minutes=61),
        )
        assert second["changed"] == 0
        assert session.query(NewsItem).filter_by(feed_id=feed_id).count() == 0

        pages["text"] = "second release with new details"
        third = check_due_web_sources(
            session,
            fetch_page_fn=lambda *args, **kwargs: _page(pages["text"]),
            now=now + timedelta(minutes=122),
        )
        assert third["changed"] == 1
        assert third["items"] == 1
        item = session.query(NewsItem).filter_by(feed_id=feed_id).one()
        assert item.title == "Lab News"
        assert "second release" in item.summary
        session.commit()

    with aihot_db() as session:
        watch = session.query(WebSourceWatch).filter_by(feed_id=feed_id).one()
        assert watch.last_hash == text_hash(pages["text"])
        assert watch.last_error is None
