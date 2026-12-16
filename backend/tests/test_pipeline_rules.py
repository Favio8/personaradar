from datetime import UTC, datetime
from unittest.mock import Mock, patch

from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    DigestMetrics,
    FeishuChat,
    JobRun,
    MemberDigestRun,
    MemberProfile,
    MemberRecommendation,
    Paper,
)
from app.services.pipeline import (
    PipelineService,
    is_excluded,
    personalized_profiles_for_job,
    to_member_context,
)
from app.services.sources.base import PaperCandidate


def test_negative_keyword_excludes_paper() -> None:
    profile = MemberProfile(
        primary_chat_id="chat",
        open_id="user",
        negative_keywords=["blockchain"],
        profile_data={},
    )
    paper = PaperCandidate(
        source="arxiv",
        external_id="1",
        title="Blockchain for everything",
        abstract="An unrelated paper",
        authors=[],
        url="https://example.com",
        pdf_url=None,
        categories=[],
        published_at=datetime.now(UTC),
        raw={},
    )

    assert is_excluded(paper, profile)


def test_inferred_negative_topic_does_not_hard_exclude_paper() -> None:
    profile = MemberProfile(
        primary_chat_id="chat",
        open_id="user",
        negative_keywords=[],
        profile_data={
            "explicit": {"directions": [], "negative_topics": []},
            "inferred": {
                "directions": [],
                "negative_topics": [{"name": "blockchain", "weight": 0.5}],
            },
            "temporary": {"directions": []},
        },
    )
    paper = PaperCandidate(
        source="arxiv",
        external_id="2",
        title="Blockchain for everything",
        abstract="ledger",
        authors=[],
        url="https://example.com",
        pdf_url=None,
        categories=[],
        published_at=datetime.now(UTC),
        raw={},
    )
    assert not is_excluded(paper, profile)


def test_to_member_context_filters_explicitly_excluded_focus_keywords() -> None:
    profile = MemberProfile(
        id=1,
        primary_chat_id="chat",
        open_id="user",
        research_direction="agent memory",
        keywords=["memory", "blockchain"],
        negative_keywords=["blockchain"],
        profile_data={},
    )
    settings = Settings(
        _env_file=None,
        member_paper_search_enabled=True,
        use_confirmed_directions=False,
    )
    fake_session = Mock()
    with patch(
        "app.services.current_focus.active_focus_keywords",
        return_value=["Blockchain security", "blockchain", "episodic memory"],
    ):
        ctx = to_member_context(profile, fake_session, settings)
    assert "episodic memory" in ctx.keywords
    assert "memory" in ctx.keywords
    assert "blockchain" not in ctx.keywords
    assert "Blockchain security" not in ctx.keywords


def test_record_digest_metrics_upserts_without_unique_violation() -> None:
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (
        FeishuChat,
        MemberProfile,
        Paper,
        JobRun,
        MemberDigestRun,
        DigestMetrics,
        MemberRecommendation,
    ):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    Table("paper_reviews", meta, Column("id", Integer, primary_key=True))
    try:
        meta.create_all(engine)
        with Session(engine) as session:
            job = JobRun(
                id="job-upsert-1",
                kind="manual_digest",
                chat_id="local_workspace",
                created_at=datetime.now(UTC),
            )
            session.add(job)
            session.commit()

            llm = Mock()
            llm.model_in_use.return_value = "test-model"
            service = PipelineService(
                session,
                Settings(_env_file=None),
                arxiv_service=Mock(),
                llm_service=llm,
            )
            service._record_digest_metrics(
                job, eligible_members=1, covered_members=1, llm_total=3, llm_failures=0
            )
            session.commit()
            service._record_digest_metrics(
                job, eligible_members=2, covered_members=2, llm_total=5, llm_failures=1
            )
            session.commit()

            rows = list(session.scalars(select(DigestMetrics)))
            assert len(rows) == 1
            assert rows[0].job_id == "job-upsert-1"
            assert rows[0].eligible_members == 2
            assert rows[0].llm_total == 5
            assert rows[0].llm_failures == 1
    finally:
        engine.dispose()


def test_personalized_member_job_only_keeps_its_target_profile() -> None:
    first = MemberProfile(id=1, primary_chat_id="chat", open_id="first")
    second = MemberProfile(id=2, primary_chat_id="chat", open_id="second")

    assert personalized_profiles_for_job([first, second], {"member_profile_id": 2}) == [second]
    assert personalized_profiles_for_job([first, second], {}) == [first, second]


def test_finalize_continuous_ingest_marks_failed_when_all_analyses_failed() -> None:
    from app.db.models import JobStatus

    session = Mock()
    chat = FeishuChat(chat_id="chat-1", timezone="UTC", enabled=True)
    # scalar calls: chat, analyzed count (0), failed count (3)
    session.scalar.side_effect = [chat, 0, 3]
    job = JobRun(
        id="ingest-all-fail",
        kind="continuous_ingest",
        chat_id="chat-1",
        status=JobStatus.RUNNING.value,
        result={"chats": {"chat-1": {"candidate_paper_ids": [1, 2, 3]}}},
    )
    service = PipelineService(
        session,
        Settings(_env_file=None),
        arxiv_service=Mock(),
        llm_service=Mock(),
    )
    service.route_realtime = Mock(side_effect=AssertionError("should skip realtime on 100% fail"))  # type: ignore[method-assign]
    result = service.finalize_continuous_ingest(job)
    assert job.status == JobStatus.FAILED.value
    assert job.error == "All candidate paper analyses failed"
    assert result["analyzed"] == 0
    assert result["analysis_failures"] == 3


def test_prepare_reevaluates_already_pushed_paper_when_explicit_goal_targets_it() -> None:
    from types import SimpleNamespace

    from app.schemas.llm import MatchAssessment, PaperAnalysis
    from app.services.pipeline import CandidateDiscovery, _goal_targets_paper

    cand = PaperCandidate(
        source="arxiv",
        external_id="1706.03762",
        title="Attention Is All You Need",
        authors=["Vaswani"],
        abstract="We propose the Transformer architecture.",
        url="https://arxiv.org/abs/1706.03762",
    )
    assert _goal_targets_paper("Check Table 2 of arXiv:1706.03762", cand) is True
    assert _goal_targets_paper("Inspect Attention Is All You Need", cand) is True
    assert _goal_targets_paper("recent agent memory papers", cand) is False

    session = Mock()
    # No confirmed-direction account lookup; already_pushed query returns paper.id=77.
    session.scalar.return_value = None
    session.scalars.return_value = [77]
    session.execute.return_value = [
        (77, "arxiv", "1706.03762", "Attention Is All You Need"),
    ]
    session.get.return_value = None
    profile = MemberProfile(
        id=1,
        primary_chat_id="local_workspace",
        open_id="local",
        research_direction="Transformers",
        keywords=["Transformer"],
        negative_keywords=[],
        profile_data={},
    )
    llm = Mock()
    llm.model_in_use.return_value = "test-model"
    llm.analyze_paper.return_value = PaperAnalysis(
        summary_zh="提出 Transformer 架构。",
        matches=[MatchAssessment(member_profile_id=1, score=90, reason="匹配")],
    )
    service = PipelineService(
        session,
        Settings(
            _env_file=None,
            single_user_mode=True,
            desktop_managed=True,
            personalized_digest_mode="legacy",
            paper_classics_enabled=False,
            use_confirmed_directions=False,
            member_paper_search_enabled=False,
        ),
        arxiv_service=Mock(),
        llm_service=llm,
    )
    service._resolve_chats = lambda _: [  # type: ignore[method-assign]
        SimpleNamespace(chat_id="local_workspace", direction_config={}, timezone="UTC")
    ]
    service._profiles_for_chat = lambda _: [profile]  # type: ignore[method-assign]
    service._discover_candidates = lambda *_a, **_kw: CandidateDiscovery(  # type: ignore[method-assign]
        candidates=[cand], source="goal_plan:arxiv", terms=["Transformer"], categories=[]
    )
    persisted = Paper(
        id=77,
        source="arxiv",
        external_id="1706.03762",
        title="Attention Is All You Need",
        abstract="We propose the Transformer architecture.",
        url="https://arxiv.org/abs/1706.03762",
    )
    service._persist_paper = lambda _c: persisted  # type: ignore[method-assign]
    persist_mock = Mock(return_value=[1])
    service._persist_analysis = persist_mock  # type: ignore[method-assign]

    job = JobRun(
        id="job-goal-reeval",
        kind="manual_digest",
        chat_id="local_workspace",
        parameters={},
        result={},
    )
    result = service.prepare(
        job,
        workspace_progress=lambda _d: None,
        goal="Check Table 2 of arXiv:1706.03762",
    )
    llm.analyze_paper.assert_called_once()
    persist_mock.assert_called_once()
    assert result["prepared"] == 1
    assert result["performance"]["previously_pushed"] == 0  # type: ignore[index]


def test_cancel_event_propagates_to_llm_and_stops_worker_promptly() -> None:
    import pytest

    from app.services.jobs import JobCancelledError
    from app.services.llm_service import LlmService

    llm = object.__new__(LlmService)
    llm._settings = Settings(_env_file=None)
    llm._cancel_event = None
    cancelled_flag = {"stopped": False}
    service = PipelineService(
        Mock(),
        Settings(_env_file=None),
        arxiv_service=Mock(),
        llm_service=llm,
        cancel_check=lambda: cancelled_flag["stopped"],
    )
    assert llm._cancel_event is service._cancel_event
    cancelled_flag["stopped"] = True
    with pytest.raises(JobCancelledError):
        service._check_cancelled()
    assert service._cancel_event.is_set()
    with pytest.raises(JobCancelledError):
        llm._sleep_within_budget(5.0)

