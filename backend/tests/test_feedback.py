from app.db.models import MemberProfile, Paper, PaperSummary
from app.services.feedback import (
    PROFILE_LEARNING_ACTIONS,
    resolve_member_for_feedback,
    topics_for_paper,
)


def test_topics_for_paper_merges_categories_and_keywords() -> None:
    class FakeSession:
        def __init__(self, summary: PaperSummary | None) -> None:
            self.summary = summary

        def scalar(self, statement):  # type: ignore[no-untyped-def]
            return self.summary

    paper = Paper(
        id=1,
        source="arxiv",
        external_id="1",
        title="t",
        abstract="a",
        authors=[],
        url="https://example.com",
        categories=["cs.CV", "cs.LG"],
        raw={},
    )
    summary = PaperSummary(
        paper_id=1,
        summary_zh="摘要",
        contributions=[],
        method="",
        limitations="",
        keywords=["医学影像", "cs.CV"],
        model="fake",
    )
    topics = topics_for_paper(FakeSession(summary), paper)  # type: ignore[arg-type]
    assert topics == ["cs.CV", "cs.LG", "医学影像"]


def test_resolve_member_prefers_recommendation_match() -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.calls = 0
            self.member = MemberProfile(id=9, primary_chat_id="c", open_id="ou_x", enabled=True)

        def scalar(self, statement):  # type: ignore[no-untyped-def]
            self.calls += 1
            if self.calls == 1:
                return self.member
            return None

    session = FakeSession()
    member = resolve_member_for_feedback(session, "ou_x", 3)  # type: ignore[arg-type]
    assert member is not None
    assert member.id == 9


def test_profile_learning_actions() -> None:
    assert "interested" in PROFILE_LEARNING_ACTIONS
    assert "deep_dive" in PROFILE_LEARNING_ACTIONS
    assert "not_relevant" in PROFILE_LEARNING_ACTIONS
    assert "read_later" not in PROFILE_LEARNING_ACTIONS


def test_handle_feedback_reuses_passed_session_and_supports_multi_user_toggle(monkeypatch) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, select
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from sqlalchemy.orm import Session

    from app.core.config import Settings
    from app.db.models import FeishuChat, MemberBookmark, MemberFeedback, MemberRecommendation
    from app.services import feedback as feedback_mod
    from app.services.feedback import handle_feedback

    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (
        FeishuChat,
        MemberProfile,
        Paper,
        MemberRecommendation,
        MemberFeedback,
        MemberBookmark,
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

    # Opening a nested SessionLocal must NEVER happen when a session is passed in.
    def fail_session_local():
        raise AssertionError("Nested SessionLocal() should not be opened when session is provided")

    monkeypatch.setattr(feedback_mod, "SessionLocal", fail_session_local)
    monkeypatch.setattr(
        feedback_mod,
        "get_settings",
        lambda: Settings(_env_file=None, single_user_mode=False),
    )
    enqueued: list[tuple[int, int, str]] = []
    monkeypatch.setattr(
        "app.workers.tasks.enqueue_process_feedback",
        lambda member_id, paper_id, action: enqueued.append((member_id, paper_id, action)),
    )

    try:
        with Session(engine) as session:
            session.add(FeishuChat(chat_id="c1", chat_name="Lab", enabled=True))
            session.add(MemberProfile(id=1, primary_chat_id="c1", open_id="ou_1", enabled=True))
            session.add(
                Paper(
                    id=10,
                    source="arxiv",
                    external_id="2601.00010",
                    title="Test",
                    abstract="Abstract",
                    authors=[],
                    url="https://example.com/10",
                    categories=[],
                    published_at=datetime.now(UTC),
                    raw={},
                )
            )
            session.add(
                MemberRecommendation(
                    id=100,
                    chat_id="c1",
                    member_profile_id=1,
                    paper_id=10,
                    score=90,
                    reason="fit",
                    rank=1,
                    channel="digest",
                    status="pushed",
                    recommended_at=datetime.now(UTC),
                )
            )
            session.commit()

            refreshed_with_lock = False
            real_refresh = session.refresh

            def tracked_refresh(instance, *args, **kwargs):
                nonlocal refreshed_with_lock
                if kwargs.get("with_for_update") is True:
                    refreshed_with_lock = True
                return real_refresh(instance, *args, **kwargs)

            monkeypatch.setattr(session, "refresh", tracked_refresh)

            r1 = handle_feedback("ou_1", "interested", 10, session=session)
            assert r1["ok"] and not r1["duplicate"]
            assert refreshed_with_lock

            # Ensure deterministic ordering across toggles.
            first_row = session.scalar(
                select(MemberFeedback).where(MemberFeedback.action == "interested")
            )
            assert first_row is not None
            first_row.created_at = datetime.now(UTC) - timedelta(seconds=10)
            session.commit()

            r2 = handle_feedback("ou_1", "not_relevant", 10, session=session)
            assert r2["ok"] and not r2["duplicate"]

            # Toggling back from not_relevant -> interested updates feedback instead of ignoring it.
            r3 = handle_feedback("ou_1", "interested", 10, session=session)
            assert r3["ok"] and not r3["duplicate"]

            # Repeating interested while already interested is a duplicate.
            r4 = handle_feedback("ou_1", "interested", 10, session=session)
            assert r4["ok"] and r4["duplicate"]

            assert enqueued == [
                (1, 10, "interested"),
                (1, 10, "not_relevant"),
                (1, 10, "interested"),
            ]
            rec = session.get(MemberRecommendation, 100)
            assert rec is not None and rec.feedback == "interested"
    finally:
        engine.dispose()
