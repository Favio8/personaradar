from unittest.mock import Mock

from app.core.config import Settings
from app.schemas.llm import DirectionContext, MemberContext
from app.services.llm_service import LlmService
from app.services.pdf_text import extracted_text
from app.services.sources.base import PaperCandidate


def test_pdf_scalar_normalization_preserves_pairs_and_replaces_only_invalid_units():
    assert extracted_text("α\ud835\ud835A\ude00\0\ud835\udc00") == "α��A��𝐀"
    assert extracted_text("Transformer 𝛼") == "Transformer 𝛼"


def test_standalone_reader_scores_one_person_without_a_lab_or_confirmed_direction():
    client = object.__new__(LlmService)
    client._settings = Settings(
        _env_file=None, single_user_mode=True, desktop_managed=True, llm_provider="ollama"
    )
    candidate = PaperCandidate(
        "arxiv", "example", "Efficient inference", [], "Quantized models", ""
    )
    member = MemberContext(
        member_profile_id=17,
        open_id="local",
        research_direction="推理效率",
        keywords=["quantization"],
    )
    response = {
        "summary_zh": "模型量化实验",
        "score": 89,
        "reason": "研究量化",
        "matched_keywords": ["量化"],
        "method": "量化",
        "contributions": [],
        "limitations": "",
        "keywords": ["量化"],
    }
    client._json_completion = Mock(side_effect=lambda *args, **kwargs: dict(response))
    plain = client.analyze_paper(candidate, [member])
    assert plain.matches[0].member_profile_id == 17 and plain.matches[0].score == 89
    assert "lab_directions" not in client._json_completion.call_args.args[1]
    member.directions = [
        DirectionContext(direction_id=6, version_id=8, version_no=1, name="模型量化")
    ]
    response["directions"] = {"模型量化": {"score": 88, "reason": "方法相关", "hit_concepts": ["量化"]}}
    hit = client.analyze_paper(candidate, [member]).matches[0].direction_hits[0]
    assert (hit.direction_id, hit.direction_version_id, hit.score) == (6, 8, 88)


def test_mark_all_news_read_respects_search_and_view_filters(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.api.routes import desktop_delivery

    rows = [
        (
            SimpleNamespace(
                id=1,
                title="MiniCPM 5 release",
                summary="fast local model",
                url="https://a/1",
                original_url=None,
                raw={},
            ),
            SimpleNamespace(id=10, name="AI Daily", enabled=True),
            None,
        ),
        (
            SimpleNamespace(
                id=2,
                title="Quantum optics update",
                summary="photonics",
                url="https://a/2",
                original_url=None,
                raw={},
            ),
            SimpleNamespace(id=10, name="Physics Feed", enabled=True),
            SimpleNamespace(read_at=None, feedback="interested"),
        ),
        (
            SimpleNamespace(
                id=3,
                title="MiniCPM already read",
                summary="old",
                url="https://a/3",
                original_url=None,
                raw={},
            ),
            SimpleNamespace(id=10, name="AI Daily", enabled=True),
            SimpleNamespace(read_at=datetime.now(UTC), feedback=None),
        ),
    ]
    saved: list[str] = []
    monkeypatch.setattr(desktop_delivery, "get_news_topics", lambda _session: [])
    monkeypatch.setattr(desktop_delivery, "effective_feed_ids_for_open_id", lambda *_a, **_kw: [10])
    monkeypatch.setattr(desktop_delivery, "visible_news", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        desktop_delivery,
        "subscribed_news",
        lambda *_args, **_kwargs: (row for row in rows),
    )
    monkeypatch.setattr(desktop_delivery, "news_identity", lambda item: f"news-{item.id}")
    monkeypatch.setattr(
        desktop_delivery,
        "save_reading_state",
        lambda _session, _kind, identity, **_kw: saved.append(identity),
    )

    session = Mock()
    result = desktop_delivery.mark_all_news_read(Mock(), session, view="unread", q="minicpm")
    assert result == {"marked": 1}
    assert saved == ["news-1"]

    saved.clear()
    interested = desktop_delivery.mark_all_news_read(Mock(), session, view="interested", q="")
    assert interested == {"marked": 1}
    assert saved == ["news-2"]


def test_interested_view_includes_starred_and_followed_topics_with_scopes(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.api.routes import desktop_delivery
    from app.db.models import DesktopNewsTopic

    now = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)
    topics = [
        DesktopNewsTopic(key="ai 模型", label="AI 模型", preference="followed"),
        DesktopNewsTopic(key="sponsored", label="sponsored", preference="blocked"),
    ]
    rows = [
        # 1: Matches followed topic on active feed
        (
            SimpleNamespace(
                id=1, title="MiniCPM 5", summary="local model", url="https://a/1",
                original_url=None, published_at=now, raw={"category_labels": ["AI 模型"]},
            ),
            SimpleNamespace(id=10, name="AIHOT", enabled=True),
            None,
        ),
        # 2: Explicitly starred even though its feed is disabled
        (
            SimpleNamespace(
                id=2, title="Saved archive story", summary="notes", url="https://a/2",
                original_url=None, published_at=now, raw={"category_labels": ["其他"]},
            ),
            SimpleNamespace(id=99, name="Paused Feed", enabled=False),
            SimpleNamespace(read_at=None, feedback="interested"),
        ),
        # 3: Matches followed topic, but user explicitly hid it -> must stay hidden
        (
            SimpleNamespace(
                id=3, title="Hidden model story", summary="hidden", url="https://a/3",
                original_url=None, published_at=now, raw={"category_labels": ["AI 模型"]},
            ),
            SimpleNamespace(id=10, name="AIHOT", enabled=True),
            SimpleNamespace(read_at=None, feedback="hidden"),
        ),
        # 4: Matches followed topic AND blocked topic -> blocked wins for topic-only match
        (
            SimpleNamespace(
                id=4, title="Sponsored AI model", summary="ad", url="https://a/4",
                original_url=None, published_at=now,
                raw={"category_labels": ["AI 模型", "sponsored"]},
            ),
            SimpleNamespace(id=10, name="AIHOT", enabled=True),
            None,
        ),
        # 5: Matches followed topic, but feed is disabled and not starred -> excluded
        (
            SimpleNamespace(
                id=5, title="Paused feed model", summary="old", url="https://a/5",
                original_url=None, published_at=now, raw={"category_labels": ["AI 模型"]},
            ),
            SimpleNamespace(id=99, name="Paused Feed", enabled=False),
            None,
        ),
    ]
    monkeypatch.setattr(desktop_delivery, "get_news_topics", lambda _s: topics)
    monkeypatch.setattr(desktop_delivery, "effective_feed_ids_for_open_id", lambda *_a, **_kw: [10])
    monkeypatch.setattr(desktop_delivery, "subscribed_news", lambda *_a, **_kw: (r for r in rows))

    session = Mock()
    all_res = desktop_delivery.list_subscription_news(Mock(), session, view="interested")
    assert [it["id"] for it in all_res["items"]] == [1, 2]
    assert all_res["items"][0]["matched_followed_topics"] == ["AI 模型"]

    starred_res = desktop_delivery.list_subscription_news(
        Mock(), session, view="interested", interest_scope="starred"
    )
    assert [it["id"] for it in starred_res["items"]] == [2]

    topics_res = desktop_delivery.list_subscription_news(
        Mock(), session, view="interested", interest_scope="topics"
    )
    assert [it["id"] for it in topics_res["items"]] == [1]


def test_history_dates_groups_by_local_timezone_and_validates_date(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException

    from app.api.routes import desktop_delivery
    from app.db.models import DesktopNewsTopic

    # 2026-12-07 17:30 UTC is 2026-12-08 01:30 Asia/Shanghai!
    early_cst_dec8 = datetime(2026, 12, 7, 17, 30, tzinfo=UTC)
    dec7_cst = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
    topics = [DesktopNewsTopic(key="ai 模型", label="AI 模型", preference="followed")]
    rows = [
        (
            SimpleNamespace(
                id=1, title="Late UTC / Early CST news", summary="MiniCPM release",
                url="https://a/1", original_url=None, published_at=early_cst_dec8,
                raw={"category_labels": ["AI 模型"]},
            ),
            SimpleNamespace(id=10, name="AIHOT", enabled=True),
            None,
        ),
        (
            SimpleNamespace(
                id=2, title="Yesterday news", summary="other topic",
                url="https://a/2", original_url=None, published_at=dec7_cst,
                raw={},
            ),
            SimpleNamespace(id=10, name="AI Daily", enabled=True),
            SimpleNamespace(read_at=dec7_cst, feedback="hidden"),
        ),
    ]
    monkeypatch.setattr(
        desktop_delivery,
        "get_settings",
        lambda: Settings(_env_file=None, schedule_timezone="Asia/Shanghai"),
    )
    monkeypatch.setattr(desktop_delivery, "get_news_topics", lambda _s: topics)
    monkeypatch.setattr(desktop_delivery, "effective_feed_ids_for_open_id", lambda *_a, **_kw: [10])
    monkeypatch.setattr(desktop_delivery, "subscribed_news", lambda *_a, **_kw: (r for r in rows))

    session = Mock()
    archive = desktop_delivery.list_news_history_dates(Mock(), session)
    assert archive["timezone"] == "Asia/Shanghai"
    assert archive["total_days"] == 2
    assert archive["total_items"] == 2
    assert [d["date"] for d in archive["dates"]] == ["2026-12-08", "2026-12-07"]
    assert archive["dates"][0]["unread"] == 1
    assert archive["dates"][0]["interested"] == 1
    assert archive["dates"][1]["hidden"] == 1

    filtered = desktop_delivery.list_news_history_dates(Mock(), session, q="minicpm")
    assert filtered["total_days"] == 1
    assert filtered["dates"][0]["date"] == "2026-12-08"

    with pytest.raises(HTTPException) as exc:
        desktop_delivery._parse_local_date_bounds("2026-02-30", "Asia/Shanghai")
    assert exc.value.status_code == 422


def test_history_date_deduplication_parity_on_real_postgres(monkeypatch):
    import os
    from datetime import UTC, datetime
    from uuid import uuid4

    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.api.routes import desktop_delivery
    from app.db.base import Base
    from app.db.models import DesktopReadingState, NewsFeed, NewsItem

    url = os.environ.get("PERSONARADAR_TEST_DATABASE_URL")
    if not url:
        pytest.skip("PERSONARADAR_TEST_DATABASE_URL must point to a disposable PostgreSQL")

    schema = "news_archive_test_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(url, execution_options={"schema_translate_map": {None: schema}})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        desktop_delivery,
        "get_settings",
        lambda: Settings(_env_file=None, schedule_timezone="Asia/Shanghai"),
    )
    try:
        with Session(engine) as session:
            feed = NewsFeed(
                name="AIHOT", url="https://aihot.example/rss", enabled=True,
                visibility="official", source_kind="official_rss",
            )
            session.add(feed)
            session.flush()
            # Same desktop_key published on Dec 7 and republished on Dec 8 (CST):
            # canonical row must live ONLY on 2026-12-08 and NEVER ghost-reappear on 2026-12-07!
            session.add_all([
                NewsItem(
                    feed_id=feed.id, external_id="dup-1", desktop_key="story-dup",
                    title="Duplicate Story", summary="v1", url="https://aihot.example/1",
                    published_at=datetime(2026, 12, 7, 4, 0, tzinfo=UTC),
                    content_hash="1" * 64, raw={},
                ),
                NewsItem(
                    feed_id=feed.id, external_id="dup-2", desktop_key="story-dup",
                    title="Duplicate Story", summary="v2", url="https://aihot.example/2",
                    published_at=datetime(2026, 12, 7, 17, 0, tzinfo=UTC),  # 2026-12-08 01:00 CST
                    content_hash="2" * 64, raw={},
                ),
                NewsItem(
                    feed_id=feed.id, external_id="dec7-only", desktop_key="story-dec7",
                    title="Dec 7 Story", summary="unique", url="https://aihot.example/3",
                    published_at=datetime(2026, 12, 7, 5, 0, tzinfo=UTC),
                    content_hash="3" * 64, raw={},
                ),
            ])
            session.add(
                DesktopReadingState(kind="news", identity="story-dup", feedback="interested")
            )
            session.commit()

            archive = desktop_delivery.list_news_history_dates(Mock(), session)
            assert [(d["date"], d["total"], d["interested"]) for d in archive["dates"]] == [
                ("2026-12-08", 1, 1),
                ("2026-12-07", 1, 0),
            ]
            dec7 = desktop_delivery.list_subscription_news(
                Mock(), session, view="history", date="2026-12-07"
            )
            assert [it["title"] for it in dec7["items"]] == ["Dec 7 Story"]
            dec8 = desktop_delivery.list_subscription_news(
                Mock(), session, view="history", date="2026-12-08"
            )
            assert [it["title"] for it in dec8["items"]] == ["Duplicate Story"]
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()
