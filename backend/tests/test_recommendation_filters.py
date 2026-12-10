"""Recommendation list filters against real tables.

SQLite runs by default. Set PERSONARADAR_TEST_DATABASE_URL to a disposable
PostgreSQL to exercise the production JSONB expressions as well.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.api.routes import desktop_delivery, member_portal
from app.api.security import MemberPrincipal
from app.core.config import Settings
from app.db.models import (
    DesktopReadingState,
    FeishuChat,
    MemberBookmark,
    MemberChatSubscription,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperComment,
    PaperSummary,
)
from app.db.models_zotero import ZoteroExport

PRINCIPAL = MemberPrincipal(account_id=1, username="local-scholar", open_id="local-scholar")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def _sqlite_engine() -> Engine:
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (
        FeishuChat, MemberProfile, MemberChatSubscription, Paper, PaperSummary,
        MemberRecommendation, MemberFeedback, MemberBookmark, PaperComment,
        DesktopReadingState, ZoteroExport,
    ):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for name in ("member_digest_runs", "job_runs", "paper_reviews"):
        Table(name, meta, Column("id", Integer, primary_key=True))
    meta.create_all(engine)
    return engine


@pytest.fixture(params=["sqlite", "postgresql"])
def db(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    if request.param == "sqlite":
        engine = _sqlite_engine()

        def save_state(session: Session, kind: str, identity: str, **changes: object) -> None:
            session.merge(DesktopReadingState(kind=kind, identity=identity, **changes))

        # The production upsert uses PostgreSQL ON CONFLICT.
        monkeypatch.setattr(desktop_delivery, "save_reading_state", save_state)
        cleanup = engine.dispose
    else:
        url = os.environ.get("PERSONARADAR_TEST_DATABASE_URL")
        if not url:
            pytest.skip("PERSONARADAR_TEST_DATABASE_URL must point to a disposable PostgreSQL")
        from app.db.base import Base

        schema = "rec_filters_" + uuid4().hex
        admin = create_engine(url)
        with admin.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        engine = create_engine(url, execution_options={"schema_translate_map": {None: schema}})
        Base.metadata.create_all(engine)

        def cleanup() -> None:
            engine.dispose()
            with admin.begin() as connection:
                connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
            admin.dispose()

    desktop = Settings(_env_file=None, desktop_managed=True, single_user_mode=True)
    monkeypatch.setattr(member_portal, "get_settings", lambda: desktop)
    monkeypatch.setattr(desktop_delivery, "get_settings", lambda: desktop)
    try:
        with Session(engine) as session:
            _seed(session)
            yield session
    finally:
        cleanup()


def _snapshot(tier: str, **extra: Any) -> dict[str, Any]:
    evidence = extra.pop("evidence", [])
    return {"decision_snapshot": {"decision": {"tier": tier, "evidence": evidence}, **extra}}


def _seed(session: Session) -> None:
    session.add(FeishuChat(chat_id="local", chat_name="Local", enabled=True))
    session.add(MemberProfile(
        id=1, primary_chat_id="local", open_id="local-scholar", name="Scholar",
        research_direction="AI", keywords=["llm"], negative_keywords=[], profile_data={},
        enabled=True,
    ))
    session.flush()
    titles = {8: "F1_score study", 9: "F1xscore study", 11: "100% recall study"}
    evidence = {
        4: _snapshot("daily_digest", evidence=[{"page": 3, "observed": "Table 2"}]),
        5: _snapshot("daily_digest", downgrade_reason="PDF 图表证据不足，降级为每日速览。"),
        6: _snapshot("daily_digest", downgrade_reason=""),
        7: _snapshot("daily_digest", evidence=[{"page": None, "observed": "abstract"}]),
        21: _snapshot("must_read"),
        22: _snapshot("must_read", visual_review=[{"stage": "overview", "pages": [1]}]),
    }
    for index in range(1, 23):
        session.add(Paper(
            id=index, source="arxiv", external_id=f"2612.{index:05d}",
            title=titles.get(index, f"Paper {index}"), abstract="An abstract.",
            authors=["Alice"], url=f"https://arxiv.org/abs/2612.{index:05d}",
            categories=["cs.AI"], published_at=NOW, raw={},
        ))
    session.flush()
    session.add(PaperSummary(paper_id=10, summary_zh="一种多模态检索方法", model="fixture"))
    for index in range(1, 23):
        # Lower ids are newer, so ids 21 and 22 land on the second page.
        stamp = NOW - timedelta(minutes=index)
        session.add(MemberRecommendation(
            id=index, chat_id="local", member_profile_id=1, paper_id=index, score=80,
            reason="fit", rank=index, channel="digest", status="pushed",
            recommended_at=stamp, pushed_at=stamp,
            combined_evidence=evidence.get(index, {}),
        ))
    session.commit()


def _list(session: Session, **kwargs: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "q": None, "status": "pushed", "recommendation_id": None, "recent_days": None,
        "exclude_recent_days": None,
        "read_state": "all", "direction_id": None, "tier": "all",
        "page": 1, "page_size": 20,
    }
    params.update(kwargs)
    return member_portal.list_recommendations(PRINCIPAL, session, **params)


def _ids(result: dict[str, Any]) -> list[int]:
    return [item["id"] for item in result["items"]]


def test_tier_filter_and_facets_cover_every_page(db: Session) -> None:
    first = _list(db)
    assert first["total"] == 22
    assert len(first["items"]) == 20
    # Facets count every page, including must-read papers that only appear on page 2.
    assert first["facets"] == {"all": 22, "must_read": 2, "visual": 2, "downgraded": 1}

    must_read = _list(db, tier="must_read")
    assert must_read["total"] == 2
    assert _ids(must_read) == [21, 22]
    assert must_read["facets"]["all"] == 22

    assert _ids(_list(db, tier="visual")) == [4, 22]
    assert _ids(_list(db, tier="downgraded")) == [5]


def test_unconfirmed_direct_visual_review_is_not_counted_as_verified(db: Session) -> None:
    rec = db.get(MemberRecommendation, 5)
    assert rec is not None
    rec.combined_evidence = _snapshot(
        "daily_digest",
        downgrade_reason="PDF 图表证据不足，降级为每日速览。",
        visual_review=[
            {
                "stage": "inspect",
                "pages": [2, 3],
                "outcome": "insufficient",
                "reason": "可见表格中缺少可确认的行、列或对应读数",
            }
        ],
    )
    db.commit()
    assert 5 not in _ids(_list(db, tier="visual"))
    assert _list(db)["facets"]["visual"] == 2



def test_tier_facets_follow_the_other_filters(db: Session) -> None:
    db.add(DesktopReadingState(kind="papers", identity="21", read_at=NOW))
    db.commit()
    unread = _list(db, read_state="unread")
    assert unread["facets"] == {"all": 21, "must_read": 1, "visual": 2, "downgraded": 1}
    assert _ids(_list(db, read_state="unread", tier="must_read")) == [22]


def test_keyword_search_escapes_wildcards_and_reads_chinese_summary(db: Session) -> None:
    assert _ids(_list(db, q="F1_score")) == [8]
    assert _ids(_list(db, q="100%")) == [11]
    assert _list(db, q="%")["total"] == 1
    assert _ids(_list(db, q="多模态")) == [10]
    assert _list(db, q="   ")["total"] == 22


def test_inverted_date_range_is_rejected(db: Session) -> None:
    with pytest.raises(HTTPException) as caught:
        _list(db, date_from=NOW, date_to=NOW - timedelta(days=1))
    assert caught.value.status_code == 422


def test_date_range_bounds_are_inclusive(db: Session) -> None:
    newest = NOW - timedelta(minutes=1)
    oldest = NOW - timedelta(minutes=3)
    assert _ids(_list(db, date_from=oldest, date_to=newest)) == [1, 2, 3]


def test_history_excludes_the_home_feed_window(db: Session, monkeypatch) -> None:
    from app.services import desktop_reading

    # Pretend the home feed shows only today, and push paper 1 three days ago.
    today = NOW.replace(hour=0, minute=0)
    monkeypatch.setattr(desktop_reading, "recent_paper_cutoff", lambda days, tz: today)
    old = db.get(MemberRecommendation, 1)
    assert old is not None
    old.pushed_at = old.recommended_at = NOW - timedelta(days=3)
    db.commit()

    home = _list(db, recent_days=1)
    history = _list(db, exclude_recent_days=1)
    assert 1 not in _ids(home)
    assert _ids(history) == [1]
    assert history["facets"]["all"] == 1
    assert not set(_ids(home)) & set(_ids(history))
    # A link to one recommendation still opens it regardless of the window.
    assert _ids(_list(db, exclude_recent_days=1, recommendation_id=5)) == [5]
    assert desktop_delivery.mark_all_papers_read(
        PRINCIPAL, db, exclude_recent_days=1
    ) == {"marked": 1}


def test_mark_all_read_only_touches_the_filtered_papers(db: Session) -> None:
    marked = desktop_delivery.mark_all_papers_read(PRINCIPAL, db, tier="must_read")
    assert marked == {"marked": 2}
    assert _list(db, read_state="unread")["facets"]["must_read"] == 0
    assert _list(db, read_state="unread")["total"] == 20

    assert desktop_delivery.mark_all_papers_read(PRINCIPAL, db, q="F1_score") == {"marked": 1}
    assert _list(db, read_state="unread")["total"] == 19

    with pytest.raises(HTTPException) as caught:
        desktop_delivery.mark_all_papers_read(
            PRINCIPAL, db, date_from=NOW, date_to=NOW - timedelta(days=1)
        )
    assert caught.value.status_code == 422
    assert _list(db, read_state="unread")["total"] == 19


def test_collection_filters_and_facets_respect_latest_interest_and_zotero_items(
    db: Session,
) -> None:
    # Paper 2: interested -> still interested
    db.add(MemberFeedback(
        member_profile_id=1, paper_id=2, action="interested", created_at=NOW - timedelta(hours=2)
    ))
    # Paper 3: interested, then flipped to not_relevant -> must NOT appear in interested
    db.add(MemberFeedback(
        member_profile_id=1, paper_id=3, action="interested", created_at=NOW - timedelta(hours=3)
    ))
    db.add(MemberFeedback(
        member_profile_id=1, paper_id=3, action="not_relevant", created_at=NOW - timedelta(hours=1)
    ))
    # Paper 4: not_relevant, then flipped back to interested -> MUST appear in interested
    db.add(MemberFeedback(
        member_profile_id=1, paper_id=4, action="not_relevant", created_at=NOW - timedelta(hours=3)
    ))
    db.add(MemberFeedback(
        member_profile_id=1, paper_id=4, action="interested", created_at=NOW - timedelta(minutes=30)
    ))
    # Zotero exports: Paper 2 succeeded with item_key, Paper 5 partial with item_key,
    # Paper 6 failed (must NOT count), Paper 7 succeeded without item_key (must NOT count).
    db.add_all([
        ZoteroExport(
            id="exp-2", member_profile_id=1, paper_id=2, mode="local", library_id="0",
            collection_key="C1", dedupe_key="d2", status="succeeded", item_key="ITEM2",
        ),
        ZoteroExport(
            id="exp-5", member_profile_id=1, paper_id=5, mode="local", library_id="0",
            collection_key="C1", dedupe_key="d5", status="partial", item_key="ITEM5",
        ),
        ZoteroExport(
            id="exp-6", member_profile_id=1, paper_id=6, mode="local", library_id="0",
            collection_key="C1", dedupe_key="d6", status="failed", item_key="ITEM6",
        ),
        ZoteroExport(
            id="exp-7", member_profile_id=1, paper_id=7, mode="local", library_id="0",
            collection_key="C1", dedupe_key="d7", status="succeeded", item_key=None,
        ),
    ])
    db.commit()

    all_res = _list(db)
    assert all_res["collection_facets"] == {"all": 22, "interested": 2, "archived": 2}

    interested = _list(db, collection="interested")
    assert interested["total"] == 2
    assert _ids(interested) == [2, 4]
    assert interested["collection_facets"] == {"all": 22, "interested": 2, "archived": 2}

    archived = _list(db, collection="archived")
    assert archived["total"] == 2
    assert _ids(archived) == [2, 5]

    # Bulk mark-read scoped to archived only marks papers 2 and 5.
    assert desktop_delivery.mark_all_papers_read(
        PRINCIPAL, db, collection="archived"
    ) == {"marked": 2}
    assert _ids(_list(db, read_state="read")) == [2, 5]
    # Unread interested now only has paper 4 (paper 2 was just marked read).
    unread = _list(db, read_state="unread")
    assert unread["collection_facets"] == {"all": 20, "interested": 1, "archived": 0}


def test_today_fallback_latest_returns_only_latest_push_day(db: Session, monkeypatch) -> None:
    from app.services import desktop_reading

    # Move all recommendations to earlier days: ids 1-3 on Dec 5, ids 4-22 on Dec 2.
    dec5 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    dec2 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    for rec_id in range(1, 23):
        rec = db.get(MemberRecommendation, rec_id)
        assert rec is not None
        ts = dec5 - timedelta(minutes=rec_id) if rec_id <= 3 else dec2 - timedelta(minutes=rec_id)
        rec.pushed_at = rec.recommended_at = ts
    db.commit()

    # Today is Dec 7 -> 0 papers today -> fallback_latest=True returns only Dec 5 (ids 1-3).
    today = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(desktop_reading, "recent_paper_cutoff", lambda days, tz: today)
    res = _list(db, recent_days=1, fallback_latest=True)
    assert res["window_fallback"] is True
    assert res["window_date"] == "2026-12-05"
    assert res["total"] == 3
    assert _ids(res) == [1, 2, 3]

    # Mark all read with same fallback window touches only Dec 5 (3 papers), not Dec 2.
    assert desktop_delivery.mark_all_papers_read(
        PRINCIPAL, db, recent_days=1, fallback_latest=True
    ) == {"marked": 3}
    assert _ids(_list(db, read_state="read")) == [1, 2, 3]
