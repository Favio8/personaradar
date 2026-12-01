"""Regression coverage for member-specific, unboosted automatic delivery."""

from datetime import UTC, datetime
from itertools import product
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import JobRun, MemberDigestRun, MemberRecommendation, Paper, PaperMatch
from app.db.models_paper_insights import PaperClassicSlot
from app.schemas.llm import LabDirectionContext, MemberContext
from app.services.combined_recommendations import combine
from app.services.direction_evidence import delivery_allowed, relevance_check, relevance_threshold
from app.services.pipeline import PipelineService
from tests.test_exploration import _profile
from tests.test_paper_upgrade import (
    DigestReceiptFeishu,
    ReviewLlm,
    digest_delivery_fixture,
    match_evidence,
    settings,
)


@pytest.mark.parametrize("review,classic,lab", list(product([False, True], repeat=3)))
@pytest.mark.parametrize("score", [10, 30, 64, 65, 79, 80])
def test_raw_score_gate_is_independent_of_feature_switches(
    monkeypatch: pytest.MonkeyPatch, review: bool, classic: bool, lab: bool, score: int
) -> None:
    config = Settings(
        _env_file=None,
        paper_review_gate_enabled=review,
        paper_classics_enabled=classic,
        lab_recommendations_enabled=lab,
    )
    profile = _profile(id=25, enabled=True)
    context = MemberContext(
        member_profile_id=25, open_id="user", research_direction="LLM agents", keywords=["Agent"]
    )
    monkeypatch.setattr("app.services.pipeline.to_member_context", lambda *args: context)
    paper = Paper(title="DE-CLIP", abstract="Few-shot anomaly detection", raw={})
    evidence = combine(context, None, paper.abstract, 65, personal_score=score)[2]
    assert relevance_check(MagicMock(), config, profile, paper, [], evidence, 65)[0] == (
        score >= 65
    )
    assert relevance_check(MagicMock(), config, profile, paper, [], evidence, 80)[0] == (
        score >= 80
    )


@pytest.mark.parametrize("raw,boosted", [(10, 55), (50, 70), (64, 84), (65, 85)])
def test_follow_hit_cannot_replace_semantic_relevance(
    monkeypatch: pytest.MonkeyPatch, raw: int, boosted: int
) -> None:
    config = Settings(_env_file=None, member_follows_enabled=True)
    profile = _profile(id=25, enabled=True)
    context = MemberContext(
        member_profile_id=25, open_id="user", research_direction="LLM agents", keywords=[]
    )
    monkeypatch.setattr("app.services.pipeline.to_member_context", lambda *args: context)
    follow = MagicMock(return_value=True)
    monkeypatch.setattr("app.services.follow_service.follow_delivery_allowed", follow)
    evidence = combine(context, None, "", 65, personal_score=raw)[2]
    evidence.update(
        follow_hits=[{"kind": "venue", "key": "synthetic"}],
        follow_base_score=raw,
        ranking_boost=boosted - raw,
    )
    allowed = delivery_allowed(
        MagicMock(),
        config,
        profile,
        Paper(title="test", abstract="test", raw={}),
        [],
        combined_evidence=evidence,
        require_review=False,
    )
    assert allowed == (raw >= 65)
    assert follow.call_count == int(raw >= 65)


def test_departed_lab_direction_and_stale_personal_evidence_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = _profile(id=25, enabled=True)
    context = MemberContext(
        member_profile_id=25,
        open_id="user",
        research_direction="agents",
        keywords=[],
        lab_directions=[
            LabDirectionContext(
                direction_id=1,
                version_id=2,
                version_no=1,
                name="anomaly detection",
                membership_revision=1,
                source_hash="original",
            )
        ],
    )
    monkeypatch.setattr("app.services.pipeline.to_member_context", lambda *args: context)
    evidence = combine(context, None, "", 65, personal_score=10)[2]
    evidence["lab_hits"] = [
        {
            "direction_id": 1,
            "version_id": 2,
            "membership_revision": 1,
            "source_hash": "original",
            "name": "anomaly detection",
            "score": 85,
        }
    ]
    config = Settings(_env_file=None, lab_recommendations_enabled=True)
    paper = Paper(title="DE-CLIP", abstract="Anomaly detection", raw={})
    assert relevance_check(MagicMock(), config, profile, paper, [], evidence, 65)[0]
    context.lab_directions = []
    assert not relevance_check(MagicMock(), config, profile, paper, [], evidence, 65)[0]
    evidence = combine(context, None, "", 65, personal_score=85)[2]
    context.research_direction = "new research direction"
    assert not relevance_check(MagicMock(), config, profile, paper, [], evidence, 65)[0]


def test_missing_proof_and_query_marker_do_not_grant_automatic_eligibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Settings(_env_file=None)
    profile = _profile(id=25, enabled=True)
    context = MemberContext(
        member_profile_id=25, open_id="user", research_direction="agents", keywords=[]
    )
    monkeypatch.setattr("app.services.pipeline.to_member_context", lambda *args: context)
    paper = Paper(title="DE-CLIP", abstract="Anomaly detection", raw={})
    for evidence in [{}, {"personal_score": 90}, {"personal_score": 10, "explicit_query": "CLIP"}]:
        assert not delivery_allowed(
            MagicMock(),
            config,
            profile,
            paper,
            [],
            combined_evidence=evidence,
            require_review=False,
        )
    assert relevance_threshold(config.model_copy(update={"recommendation_threshold": 10})) == 65
    assert (
        relevance_threshold(
            config.model_copy(update={"realtime_push_threshold": 10}), realtime=True
        )
        == 80
    )


def test_changed_paper_content_invalidates_its_relevance_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.paper_reviews import paper_input_hash

    config = Settings(_env_file=None)
    profile = _profile(id=25, enabled=True)
    context = MemberContext(
        member_profile_id=25, open_id="user", research_direction="agents", keywords=[]
    )
    monkeypatch.setattr("app.services.pipeline.to_member_context", lambda *args: context)
    paper = Paper(title="An LLM agent paper", abstract="Tool use", raw={})
    evidence = combine(context, None, "", 65, personal_score=85)[2]
    evidence["paper_input_hash"] = paper_input_hash(paper)
    assert relevance_check(MagicMock(), config, profile, paper, [], evidence, 65)[0]
    paper.abstract = "A revised description of visual anomaly detection"
    assert not relevance_check(MagicMock(), config, profile, paper, [], evidence, 65)[0]


@pytest.mark.integration
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize(
    "raw,boosted,kind", [(10, 45, "group_popular"), (30, 50, "explore"), (50, 70, "follow")]
)
def test_old_selected_low_relevance_recommendations_are_blocked_at_normal_push(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    direct: bool,
    raw: int,
    boosted: int,
    kind: str,
) -> None:
    from app.db.models import FeishuChat

    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        chat = session.scalar(select(FeishuChat))
        chat.push_config = {
            "push_mode": "direct" if direct else "group",
            "night_silence": {"enabled": False},
        }
        match = session.scalar(select(PaperMatch))
        rec = session.scalar(select(MemberRecommendation))
        evidence = match_evidence(session, profiles[0], config, raw)
        match.score, match.match_type, match.combined_evidence = boosted, kind, evidence
        rec.score, rec.combined_evidence = boosted, {**evidence, "recommendation_match_type": kind}
        session.commit()
        feishu = DigestReceiptFeishu()
        result = PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).push(job)
        assert feishu.attempts == []
        assert result["push"]["paper_chat"]["summary_sent"] is False
        assert rec.status == "skipped"
        assert "原始相关性" in rec.combined_evidence["delivery_blocked_reason"]
        assert session.scalar(select(MemberDigestRun.status)) == "skipped"


@pytest.mark.integration
def test_shared_paper_only_reaches_the_individually_qualified_member(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch, members=2)
        low = session.scalar(
            select(MemberRecommendation).where(
                MemberRecommendation.member_profile_id == profiles[0].id
            )
        )
        low.combined_evidence = match_evidence(session, profiles[0], config, 10)
        session.commit()
        feishu = DigestReceiptFeishu()
        PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).push(job)
        assert feishu.attempts == [profiles[1].open_id]
        assert low.status == "skipped"


@pytest.mark.integration
def test_low_relevance_classic_releases_reserved_weekly_slot(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path, paper_classics_enabled=True)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        rec = session.scalar(select(MemberRecommendation))
        assert rec.content_lane == "classic"
        rec.combined_evidence = {
            **rec.combined_evidence,
            **match_evidence(session, profiles[0], config, 10),
        }
        session.commit()
        feishu = DigestReceiptFeishu()
        PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).push(job)
        assert feishu.attempts == []
        assert session.scalar(select(PaperClassicSlot.status)) == "released"


@pytest.mark.integration
@pytest.mark.parametrize("raw", [79, 80])
def test_realtime_uses_raw_eighty_point_boundary(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    raw: int,
) -> None:
    config = settings(tmp_path, realtime_push_enabled=True)
    monkeypatch.setattr("app.services.pipeline.is_night", lambda *args: False)
    with aihot_db() as session:
        paper, profiles, _ = digest_delivery_fixture(session, config, monkeypatch)
        match = session.scalar(select(PaperMatch))
        match.score = 95
        match.combined_evidence = match_evidence(session, profiles[0], config, raw)
        job = JobRun(kind="continuous_ingest", chat_id="paper_chat", parameters={}, result={})
        session.add(job)
        paper.published_at = datetime.now(UTC)
        session.commit()
        feishu = DigestReceiptFeishu()
        result = PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).route_realtime(job, paper_ids=[paper.id])
        assert bool(result["pushed"]) == (raw >= 80)
        assert feishu.attempts == ([profiles[0].open_id] if raw >= 80 else [])


@pytest.mark.integration
def test_forced_automatic_push_keeps_the_raw_relevance_gate(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        match = session.scalar(select(PaperMatch))
        match.score = 95
        match.combined_evidence = match_evidence(session, profiles[0], config, 10)
        session.commit()
        feishu = DigestReceiptFeishu()
        result = PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).push(job, force=True)
        assert feishu.attempts == []
        assert result["push"]["paper_chat"]["summary_sent"] is False


@pytest.mark.integration
def test_group_final_recheck_reports_zero_delivery_and_skipped_member(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models import FeishuChat

    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        chat = session.scalar(select(FeishuChat))
        chat.push_config = {"push_mode": "group", "night_silence": {"enabled": False}}
        rec = session.scalar(select(MemberRecommendation))
        session.commit()

        def before_final_check(items: Any) -> Any:
            rec.combined_evidence = match_evidence(session, profiles[0], config, 10)
            session.commit()
            return items

        monkeypatch.setattr("app.services.pipeline.merge_same_topic", before_final_check)
        feishu = DigestReceiptFeishu()
        feishu.send_card = MagicMock(return_value="unexpected")
        result = PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).push(job)
        feishu.send_card.assert_not_called()
        assert result["push"]["paper_chat"]["summary_sent"] is False
        assert rec.status == "skipped"
        assert session.scalar(select(MemberDigestRun.status)) == "skipped"


@pytest.mark.integration
def test_missing_legacy_evidence_rejoins_the_existing_analysis_queue(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models import JobPaper
    from app.schemas.llm import MatchAssessment, PaperAnalysis

    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        rec = session.scalar(select(MemberRecommendation))
        rec.combined_evidence = {}
        session.commit()
        feishu = DigestReceiptFeishu()
        service = PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        )
        service.push(job)
        assert rec.combined_evidence["relevance_recheck_pending"] is True
        monkeypatch.setattr(service, "discover_personalized", lambda _job: [])
        ids = service.discover_continuous_ingest(job)
        assert ids == [paper.id]
        assert session.scalar(select(JobPaper.id)) is not None
        service._llm = MagicMock()
        service._llm.analyze_paper.return_value = PaperAnalysis(
            summary_zh="Reassessed evidence",
            matches=[
                MatchAssessment(
                    member_profile_id=profiles[0].id, score=85, reason="Directly relevant"
                )
            ],
        )
        service.analyze_personalized_paper(job, paper.id)
        assert rec.combined_evidence["relevance_recheck_pending"] is False
        assert session.scalar(select(PaperMatch.score)) == 85


@pytest.mark.integration
def test_explicit_search_is_scoped_to_its_requesting_job(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        job.parameters = {"query": "CLIP", "requester_open_id": profiles[0].open_id}
        rec = session.scalar(select(MemberRecommendation))
        rec.score = 100
        rec.reason = "你主动搜索了 CLIP"
        rec.combined_evidence = match_evidence(session, profiles[0], config, 10)
        session.commit()
        feishu = DigestReceiptFeishu()
        service = PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        )
        result = service.push(job)
        assert feishu.attempts == [profiles[0].open_id]
        assert result["push"]["paper_chat"]["summary_sent"] is True


@pytest.mark.integration
def test_review_rejection_keeps_its_own_reason_and_recheck_state(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        rec = session.scalar(select(MemberRecommendation))
        rec.combined_evidence = {
            **rec.combined_evidence,
            "personal_reason": "依据原文，该论文与个人方向高度相关",
        }
        session.commit()
        config = config.model_copy(update={"paper_review_rule_version": "revised-test-policy"})
        feishu = DigestReceiptFeishu()
        PipelineService(
            session, settings=config, feishu_service=feishu, llm_service=ReviewLlm()
        ).push(job)
        assert feishu.attempts == []
        assert "全文评审" in rec.combined_evidence["delivery_blocked_reason"]
        assert rec.combined_evidence["relevance_recheck_pending"] is False


@pytest.mark.integration
def test_explicit_search_requests_review_even_when_the_topic_score_is_low(
    aihot_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.llm import MatchAssessment, PaperAnalysis
    from app.services import paper_reviews
    from tests.test_paper_upgrade import seed

    config = settings(tmp_path)
    requested = []

    def review_requested_paper(session: Any, paper: Any, config: Any, **kwargs: Any) -> Any:
        task = paper_reviews.request_review(session, paper, config, **kwargs)
        requested.append(task.requested_by)
        assert task.status == "queued"
        result = paper_reviews.perform_review(
            session, config, task.id, task.generation, llm=ReviewLlm()
        )
        assert result["status"] == "ready"
        return task

    monkeypatch.setattr(paper_reviews, "enqueue_review", review_requested_paper)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        service = PipelineService(session, settings=config, llm_service=ReviewLlm())
        service._persist_analysis(
            paper,
            PaperAnalysis(
                summary_zh="Explicit search",
                matches=[
                    MatchAssessment(
                        member_profile_id=profile.id, score=10, reason="Low topic relevance"
                    )
                ],
            ),
            [profile],
            "CLIP",
            profile.open_id,
            chat_id="paper_chat",
        )
        assert requested == [profile.open_id]
        match = session.scalar(select(PaperMatch))
        assert match.combined_evidence["personal_score"] == 10
        assert not delivery_allowed(
            session,
            config,
            profile,
            paper,
            [],
            combined_evidence=match.combined_evidence,
            chat_id="paper_chat",
        )
        assert delivery_allowed(
            session,
            config,
            profile,
            paper,
            [],
            combined_evidence=match.combined_evidence,
            chat_id="paper_chat",
            explicit_request=True,
        )
