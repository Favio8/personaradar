r"""Integration tests for research directions (requires disposable PostgreSQL).

Run with:
    $env:RD_TEST_DATABASE_URL='postgresql+psycopg://...'
    .venv/Scripts/python.exe -m pytest -m integration tests/test_research_directions.py
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    FeishuChat,
    JobRun,
    MemberAccount,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperMatch,
)
from app.db.models_research_directions import (
    DRAFT_STATUS_READY,
    DirectionPaperReference,
    PaperMatchDirection,
    ResearchDirection,
    ResearchDirectionVersion,
)
from app.schemas.llm import DirectionHit, MatchAssessment, PaperAnalysis
from app.schemas.research_directions import DirectionPatchRequest, StructuredDirection
from app.services import direction_generation, research_directions
from app.services.pipeline import PipelineService, to_member_context
from app.services.recommendations import allocate_member_recommendations
from app.services.research_directions import DirectionError

pytestmark = pytest.mark.integration


@pytest.fixture
def rd_db() -> Iterator[sessionmaker[Session]]:
    url = os.environ.get("RD_TEST_DATABASE_URL")
    if not url:
        pytest.skip("RD_TEST_DATABASE_URL must point to a disposable PostgreSQL")
    schema = "rd_test_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(
        url,
        execution_options={"schema_translate_map": {None: schema}},
        pool_pre_ping=True,
    )
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


@pytest.fixture
def settings(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Settings:
    resolved = Settings(
        _env_file=None,
        research_directions_enabled=True,
        research_direction_recommendations_enabled=True,
        rd_upload_dir=str(tmp_path / "uploads"),
    )
    for module in (
        research_directions,
        direction_generation,
    ):
        monkeypatch.setattr(module, "get_settings", lambda: resolved)
    from app.services import direction_files, direction_papers

    monkeypatch.setattr(direction_files, "get_settings", lambda: resolved)
    monkeypatch.setattr(direction_papers, "get_settings", lambda: resolved)
    return resolved


@pytest.fixture
def seeded(rd_db: sessionmaker[Session]) -> dict[str, int]:
    now = datetime.now(UTC)
    with rd_db() as session:
        session.add(FeishuChat(chat_id="rd_chat", chat_name="方向测试群", enabled=True))
        account = MemberAccount(
            username="rd_student", open_id="ou_rd", password_hash="synthetic", enabled=True
        )
        session.add(account)
        session.flush()
        profile = MemberProfile(
            primary_chat_id="rd_chat",
            open_id="ou_rd",
            name="小明",
            enabled=True,
        )
        session.add(profile)
        session.flush()
        from app.db.models import MemberChatSubscription

        session.add(MemberChatSubscription(chat_id="rd_chat", member_profile_id=profile.id))
        paper = Paper(
            source="arxiv",
            external_id="2401.00001",
            title="Event Camera Object Detection at the Edge",
            abstract="We study low-power event-camera object detection on edge devices.",
            authors=["Alice"],
            url="https://arxiv.org/abs/2401.00001",
            categories=["cs.CV"],
            published_at=now,
            raw={},
        )
        session.add(paper)
        session.commit()
        return {"account_id": account.id, "paper_id": paper.id}


def _create(
    session: Session,
    account_id: int,
    *,
    name: str = "事件相机低功耗目标检测",
    description: str = "关注事件相机在边缘端的目标检测精度、时延与功耗。",
    relation_type: str = "primary",
) -> ResearchDirection:
    direction = research_directions.create_direction(
        session,
        account_id,
        name=name,
        description=description,
        relation_type=relation_type,
        excluded_topics=["自动驾驶规划"],
    )
    session.commit()
    return direction


def _add_verified_paper(
    session: Session,
    direction: ResearchDirection,
    *,
    title: str,
    paper_id: int | None = None,
    doi: str | None = None,
) -> DirectionPaperReference:
    ref, _ = direction_papers_create(session, direction, title=title, paper_id=paper_id, doi=doi)
    ref.parse_status = "resolved" if paper_id else "user_only"
    ref.material_level = "abstract" if paper_id else "title_only"
    ref.title = title
    ref.abstract = "Edge event-camera detection abstract." if paper_id else None
    ref.paper_id = paper_id
    ref.canonical_doi = doi
    ref.user_verified_at = datetime.now(UTC)
    session.commit()
    return ref


def direction_papers_create(
    session: Session,
    direction: ResearchDirection,
    *,
    title: str,
    paper_id: int | None,
    doi: str | None,
) -> tuple[DirectionPaperReference, bool]:
    from app.services.direction_papers import create_reference

    return create_reference(
        session,
        direction.owner_account_id,
        direction.id,
        expected_revision=direction.draft_revision,
        input_kind="title",
        raw_input=title,
        dedupe_key=doi or f"title:{title}",
    )


def test_create_patch_and_revision_conflict(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        revision = direction.draft_revision
        updated = research_directions.update_draft(
            session,
            seeded["account_id"],
            direction.id,
            DirectionPatchRequest(
                expected_revision=revision,
                description="关注事件相机在边缘端的目标检测精度、时延与功耗，特别是低功耗方法。",
            ),
        )
        assert updated.draft_revision == revision + 1
        session.commit()
        with pytest.raises(DirectionError) as conflict:
            research_directions.update_draft(
                session,
                seeded["account_id"],
                direction.id,
                DirectionPatchRequest(expected_revision=revision, name="旧版本"),
            )
        assert conflict.value.status_code == 409
        assert conflict.value.code == "revision_conflict"


def test_confirm_with_optional_paper_seals_version(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        _add_verified_paper(session, direction, title="Only one paper", paper_id=seeded["paper_id"])
        direction, version = research_directions.confirm_direction(
            session,
            seeded["account_id"],
            direction.id,
            expected_revision=direction.draft_revision,
            acknowledge_conflicts=False,
        )
        session.commit()
        assert version.version_no == 1
        assert direction.active_version_id == version.id
        assert direction.is_active_primary is True
        profile = research_directions.account_profile(session, seeded["account_id"])
        assert profile["has_confirmed_directions"] is True
        # Legacy portal/Feishu/admin writes must not bypass the confirmed version.
        assert research_directions.legacy_write_blocked(session, "ou_rd") is True
        assert profile["primary_direction_id"] == direction.id
        assert len(profile["directions"]) == 1


def test_basic_direction_confirms_without_ai_or_papers_and_updates(rd_db, seeded, settings):
    with rd_db() as session:
        d = _create(session, seeded["account_id"])
        original = research_directions.payload_of(d)
        _, first = research_directions.confirm_direction(
            session, seeded["account_id"], d.id,
            expected_revision=d.draft_revision, acknowledge_conflicts=False,
        )
        session.commit()
        assert first.structured["normalized_name"] == original["name"]
        assert first.structured["matching_summary"] == original["description"]
        assert first.structured["methods"] == []
        assert first.generation_meta["source"] == "basic"
        updated = "本人修改后的方向描述：研究事件视觉在低功耗边缘设备上的实时目标跟踪。"
        research_directions.update_draft(
            session, seeded["account_id"], d.id,
            DirectionPatchRequest(expected_revision=d.draft_revision, description=updated),
        )
        _, second = research_directions.confirm_direction(
            session, seeded["account_id"], d.id,
            expected_revision=d.draft_revision, acknowledge_conflicts=False,
        )
        session.commit()
        assert second.version_no == 2
        assert second.structured["matching_summary"] == updated
        assert first.structured["matching_summary"] == original["description"]


def test_ai_without_papers_allows_edit_then_direct_confirm(rd_db, seeded, settings):
    with rd_db() as session:
        d = _create(session, seeded["account_id"])
        task, _ = direction_generation.create_task(
            session, seeded["account_id"], d.id, expected_revision=d.draft_revision
        )
        session.commit()

        def generate(context):
            assert context["papers"] == []
            return StructuredDirection(
                normalized_name="事件视觉边缘检测", matching_summary="AI 整理的事件视觉方向说明",
                methods=["SNN"], keywords_en=["event camera"],
            )

        llm = SimpleNamespace(generate_direction_description=generate)
        assert direction_generation.run_generation(session, task.id, llm=llm)["ok"]
        session.commit()
        edited = research_directions.structured_of(d).model_copy(
            update={"matching_summary": "本人核对后的方向摘要，保留原有方法与关键词"}
        )
        research_directions.update_draft(
            session, seeded["account_id"], d.id,
            DirectionPatchRequest(
                expected_revision=d.draft_revision, structured=edited,
                acknowledge_conflicts=True,
            ),
        )
        _, version = research_directions.confirm_direction(
            session, seeded["account_id"], d.id,
            expected_revision=d.draft_revision, acknowledge_conflicts=True,
        )
        session.commit()
        assert version.structured["matching_summary"] == edited.matching_summary
        assert version.structured["methods"] == ["SNN"]
        assert version.structured["keywords_en"] == ["event camera"]


def test_edit_does_not_replace_active_version_until_confirmed(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        direction = _confirm_with_two_papers(session, direction, seeded["paper_id"])
        first_active = direction.active_version_id
        research_directions.update_draft(
            session,
            seeded["account_id"],
            direction.id,
            DirectionPatchRequest(
                expected_revision=direction.draft_revision,
                description="新的描述内容，但尚未确认，推荐应继续使用旧版。",
            ),
        )
        session.commit()
        refreshed = session.get(ResearchDirection, direction.id)
        assert refreshed is not None
        assert refreshed.active_version_id == first_active
        detail = research_directions.summary_for(session, refreshed)
        assert detail["state"] == "confirmed_with_draft"


def test_primary_switch_demotes_previous_direction(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        first = _create(session, seeded["account_id"], name="主方向 A")
        first = _confirm_with_two_papers(session, first, seeded["paper_id"], suffix="a")
        second = _create(
            session,
            seeded["account_id"],
            name="主方向 B",
            description="另一个方向，用于验证主要方向切换的事务行为。",
        )
        second = _confirm_with_two_papers(session, second, seeded["paper_id"], suffix="b")
        rows = list(
            session.scalars(
                select(ResearchDirection).where(
                    ResearchDirection.owner_account_id == seeded["account_id"]
                )
            )
        )
        primaries = [row for row in rows if row.is_active_primary]
        assert len(primaries) == 1
        assert primaries[0].id == second.id
        demoted = session.get(ResearchDirection, first.id)
        assert demoted is not None and demoted.is_active_primary is False
        versions = list(
            session.scalars(
                select(ResearchDirectionVersion).where(
                    ResearchDirectionVersion.direction_id == first.id
                )
            )
        )
        # A relation-only focus version was published, original version kept.
        assert len(versions) == 2
        assert versions[1].relation_type == "focus"


def test_archive_hides_profile_and_restore_requires_reconfirm(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        direction = _confirm_with_two_papers(session, direction, seeded["paper_id"])
        research_directions.archive_direction(session, seeded["account_id"], direction.id)
        session.commit()
        assert (
            research_directions.account_profile(session, seeded["account_id"])[
                "has_confirmed_directions"
            ]
            is False
        )
        research_directions.restore_direction(session, seeded["account_id"], direction.id)
        session.commit()
        restored = session.get(ResearchDirection, direction.id)
        assert restored is not None
        assert restored.active_version_id is None
        assert restored.archived_at is None


def test_foreign_direction_is_not_found(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        with pytest.raises(DirectionError) as missing:
            research_directions.load_direction(session, seeded["account_id"] + 999, direction.id)
        assert missing.value.status_code == 404


def test_generation_then_confirm_uses_ai_candidate(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        _add_verified_paper(session, direction, title="Paper One", paper_id=seeded["paper_id"])
        task, created = direction_generation.create_task(
            session,
            seeded["account_id"],
            direction.id,
            expected_revision=direction.draft_revision,
        )
        session.commit()
        assert created is True

    fake = SimpleNamespace(
        generate_direction_description=lambda context: StructuredDirection(
            normalized_name="事件相机边缘目标检测",
            overview="关注事件相机在边缘端的低功耗目标检测。",
            methods=["待补充"],
            keywords_zh=["事件相机", "目标检测"],
            keywords_en=["event camera", "object detection"],
            boundaries="不包含自动驾驶规划。",
            representative_papers=[{"ref_id": 1, "title": "Paper One"}],
            matching_summary="事件相机、边缘端、低功耗目标检测。",
            pending_items=["请补充所关注的具体方法"],
            field_basis={"normalized_name": {"source": "user_description", "ref_ids": []}},
        )
    )
    # Representative paper id must exist in this direction.
    with rd_db() as session:
        ref = session.scalar(
            select(DirectionPaperReference).where(
                DirectionPaperReference.direction_id == direction.id
            )
        )
        assert ref is not None
        fake.generate_direction_description = lambda context: StructuredDirection(
            normalized_name="事件相机边缘目标检测",
            overview="关注事件相机在边缘端的低功耗目标检测。",
            methods=["待补充"],
            keywords_zh=["事件相机", "目标检测"],
            keywords_en=["event camera", "object detection"],
            boundaries="不包含自动驾驶规划。",
            representative_papers=[{"ref_id": ref.id, "title": "Paper One"}],
            matching_summary="事件相机、边缘端、低功耗目标检测。",
            pending_items=["请补充所关注的具体方法"],
            field_basis={"normalized_name": {"source": "user_description", "ref_ids": []}},
        )
        result = direction_generation.run_generation(session, task.id, llm=fake)
        session.commit()
        assert result["ok"] is True
        refreshed = session.get(ResearchDirection, direction.id)
        assert refreshed is not None
        assert refreshed.draft_status == DRAFT_STATUS_READY
        assert refreshed.generated_revision == refreshed.draft_revision
        _add_verified_paper(session, refreshed, title="Paper Two", doi="10.1000/example.two")
        with pytest.raises(DirectionError) as stale:
            research_directions.confirm_direction(
                session,
                seeded["account_id"],
                direction.id,
                expected_revision=refreshed.draft_revision,
                acknowledge_conflicts=False,
            )
        assert stale.value.code == "stale_candidate"
        # Explicit manual review preserves the entire displayed candidate.
        research_directions.update_draft(
            session,
            seeded["account_id"],
            direction.id,
            DirectionPatchRequest(
                expected_revision=refreshed.draft_revision,
                structured=research_directions.structured_of(refreshed),
                acknowledge_conflicts=True,
            ),
        )
        refreshed, version = research_directions.confirm_direction(
            session,
            seeded["account_id"],
            direction.id,
            expected_revision=refreshed.draft_revision,
            acknowledge_conflicts=False,
        )
        session.commit()
        assert version.generation_meta["source"] == "manual"
        assert version.structured["normalized_name"] == "事件相机边缘目标检测"
        assert version.structured["matching_summary"] == "事件相机、边缘端、低功耗目标检测。"


def test_seed_paper_ids_are_excluded_from_new_recommendations(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        direction = _confirm_with_two_papers(session, direction, seeded["paper_id"])
        seeds = research_directions.seed_paper_ids_by_open_id(
            session, {"ou_rd"}, [seeded["paper_id"]]
        )
        assert seeds["ou_rd"] == {seeded["paper_id"]}


def _manual_description(session: Session, direction: ResearchDirection) -> None:
    payload = research_directions.payload_of(direction)
    research_directions.update_draft(
        session,
        direction.owner_account_id,
        direction.id,
        DirectionPatchRequest(
            expected_revision=direction.draft_revision,
            structured=StructuredDirection(
                normalized_name=str(payload["name"]),
                matching_summary=str(payload["description"]),
            ),
            acknowledge_conflicts=True,
        ),
    )
    session.commit()


def _confirm_with_two_papers(
    session: Session,
    direction: ResearchDirection,
    paper_id: int,
    *,
    suffix: str = "one",
) -> ResearchDirection:
    _add_verified_paper(session, direction, title=f"Paper {suffix}", paper_id=paper_id)
    _add_verified_paper(
        session,
        direction,
        title=f"Paper {suffix} survey",
        doi=f"10.1000/{suffix}",
    )
    _manual_description(session, direction)
    direction, _ = research_directions.confirm_direction(
        session,
        direction.owner_account_id,
        direction.id,
        expected_revision=direction.draft_revision,
        acknowledge_conflicts=False,
    )
    session.commit()
    return direction


def test_match_uses_direction_hits_and_direction_level_exclusions(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        direction = _confirm_with_two_papers(session, direction, seeded["paper_id"])
        profile = session.scalar(select(MemberProfile).where(MemberProfile.open_id == "ou_rd"))
        version = session.get(ResearchDirectionVersion, direction.active_version_id)
        assert profile is not None and version is not None
        context = to_member_context(profile, session, settings)
        assert len(context.directions) == 1

        def analysis_for(paper_title: str) -> PaperAnalysis:
            return PaperAnalysis(
                summary_zh="中文摘要",
                contributions=[],
                method="",
                limitations="",
                keywords=["event camera"],
                matches=[
                    MatchAssessment(
                        member_profile_id=profile.id,
                        score=82,
                        reason="事件相机方向匹配",
                        matched_keywords=["event camera"],
                        direction_hits=[
                            DirectionHit(
                                direction_id=direction.id,
                                direction_version_id=version.id,
                                score=82,
                                reason="该论文使用事件相机做边缘检测",
                                hit_concepts=["event camera", "edge"],
                            )
                        ],
                    )
                ],
            )

        pipeline = PipelineService(
            session,
            settings,
            arxiv_service=SimpleNamespace(),
            arxiv_rss_service=SimpleNamespace(),
            llm_service=SimpleNamespace(),
        )
        now = datetime.now(UTC)
        matched_paper = Paper(
            source="arxiv",
            external_id="2401.10001",
            title="Event Camera Detection at the Edge",
            abstract="Low-power event-camera detection.",
            authors=["Alice"],
            url="https://arxiv.org/abs/2401.10001",
            categories=["cs.CV"],
            published_at=now,
            raw={},
        )
        excluded_paper = Paper(
            source="arxiv",
            external_id="2401.10002",
            title="自动驾驶规划中的事件相机标定",
            abstract="A paper about planning.",
            authors=["Bob"],
            url="https://arxiv.org/abs/2401.10002",
            categories=["cs.CV"],
            published_at=now,
            raw={},
        )
        fallback_paper = Paper(
            source="arxiv",
            external_id="2401.10003",
            title="自动驾驶规划的标定方法",
            abstract="A planning calibration paper.",
            authors=["Dave"],
            url="https://arxiv.org/abs/2401.10003",
            categories=["cs.CV"],
            published_at=now,
            raw={},
        )
        session.add_all([matched_paper, excluded_paper, fallback_paper])
        session.flush()
        pipeline._persist_analysis(
            matched_paper,
            analysis_for(matched_paper.title),
            [profile],
            None,
            None,
            contexts=[context],
        )
        pipeline._persist_analysis(
            excluded_paper,
            analysis_for(excluded_paper.title),
            [profile],
            None,
            None,
            contexts=[context],
        )
        fallback_analysis = analysis_for(fallback_paper.title)
        fallback_analysis.matches[0].direction_hits = []
        fallback_analysis.matches[0].score = 75
        pipeline._persist_analysis(
            fallback_paper,
            fallback_analysis,
            [profile],
            None,
            None,
            contexts=[context],
        )
        session.commit()

        good_match = session.scalar(
            select(PaperMatch).where(PaperMatch.paper_id == matched_paper.id)
        )
        bad_match = session.scalar(
            select(PaperMatch).where(PaperMatch.paper_id == excluded_paper.id)
        )
        assert good_match is not None and bad_match is not None
        assert good_match.score == 82
        assert "事件相机低功耗目标检测" in good_match.reason
        assert bad_match.score == 0
        assert bad_match.match_type == "excluded"
        assert "排除" in bad_match.reason
        hits = list(
            session.scalars(
                select(PaperMatchDirection).where(PaperMatchDirection.match_id == good_match.id)
            )
        )
        assert len(hits) == 1
        assert hits[0].direction_name == "事件相机低功耗目标检测"
        assert hits[0].direction_version_id == version.id
        excluded_hits = list(
            session.scalars(
                select(PaperMatchDirection).where(PaperMatchDirection.match_id == bad_match.id)
            )
        )
        assert excluded_hits == []
        fallback_match = session.scalar(
            select(PaperMatch).where(PaperMatch.paper_id == fallback_paper.id)
        )
        assert fallback_match is not None
        assert fallback_match.score == 0
        assert fallback_match.match_type == "excluded"


def test_seed_paper_is_not_allocated_as_a_new_recommendation(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        direction = _confirm_with_two_papers(session, direction, seeded["paper_id"])
        profile = session.scalar(select(MemberProfile).where(MemberProfile.open_id == "ou_rd"))
        assert profile is not None
        other = Paper(
            source="arxiv",
            external_id="2401.20001",
            title="Other Candidate Paper",
            abstract="A different paper.",
            authors=["Carol"],
            url="https://arxiv.org/abs/2401.20001",
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
        session.add(other)
        session.flush()
        job = JobRun(kind="feishu_digest", chat_id="rd_chat", status="running")
        session.add(job)
        session.flush()
        from app.services.combined_recommendations import combine

        evidence = combine(
            to_member_context(profile, session, settings),
            None,
            "",
            65,
            personal_score=90,
            personal_reason="Synthetic confirmed-direction relevance",
        )[2]
        session.add_all(
            [
                PaperMatch(
                    paper_id=seeded["paper_id"],
                    member_profile_id=profile.id,
                    score=90,
                    reason="seed",
                    matched_keywords=[],
                    match_type="precise",
                    combined_evidence=evidence,
                ),
                PaperMatch(
                    paper_id=other.id,
                    member_profile_id=profile.id,
                    score=80,
                    reason="new",
                    matched_keywords=[],
                    match_type="precise",
                    combined_evidence=evidence,
                ),
            ]
        )
        session.flush()
        allocate_member_recommendations(
            session,
            settings,
            job,
            "rd_chat",
            [profile],
            [seeded["paper_id"], other.id],
            date.today(),
        )
        session.commit()
        recs = list(
            session.scalars(
                select(MemberRecommendation).where(
                    MemberRecommendation.member_profile_id == profile.id
                )
            )
        )
        assert [rec.paper_id for rec in recs] == [other.id]


def test_identical_structured_save_does_not_bump_revision(
    rd_db: sessionmaker[Session], seeded: dict[str, int], settings: Settings
) -> None:
    with rd_db() as session:
        direction = _create(session, seeded["account_id"])
        structured = StructuredDirection(
            normalized_name="事件相机目标检测",
            overview="边缘端低功耗检测。",
        )
        first = research_directions.update_draft(
            session,
            seeded["account_id"],
            direction.id,
            DirectionPatchRequest(
                expected_revision=direction.draft_revision,
                structured=structured,
            ),
        )
        session.commit()
        revision = first.draft_revision
        second = research_directions.update_draft(
            session,
            seeded["account_id"],
            direction.id,
            DirectionPatchRequest(
                expected_revision=revision,
                structured=structured,
            ),
        )
        session.commit()
        assert second.draft_revision == revision
