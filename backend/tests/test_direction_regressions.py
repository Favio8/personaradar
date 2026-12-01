"""Regression coverage for published content, identity and delivery semantics.

All storage is a random disposable PostgreSQL schema; model/network adapters are
substituted. These assert correct behavior, not the former audit defects.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import select

from app.db.models import (
    JobRun,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperMatch,
    PaperSummary,
)
from app.db.models_research_directions import PaperMatchDirection, ResearchDirection
from app.schemas.research_directions import DirectionPatchRequest, StructuredDirection
from app.services import direction_generation as gen
from app.services import direction_papers as papers
from app.services import research_directions as rd
from app.services.pipeline import PipelineService
from app.services.recommendations import allocate_member_recommendations
from tests import test_research_directions as direction_fixtures
from tests.test_research_directions import (
    _add_verified_paper,
    _create,
    _manual_description,
)

rd_db = direction_fixtures.rd_db
seeded = direction_fixtures.seeded
settings = direction_fixtures.settings

pytestmark = pytest.mark.integration


def ready(session, account_id, *, name="事件相机边缘检测", relation="focus"):
    direction = _create(session, account_id, name=name, relation_type=relation)
    _add_verified_paper(session, direction, title="Seed A", doi="10.1000/seed.a")
    _add_verified_paper(session, direction, title="Seed B", doi="10.1000/seed.b")
    return direction


def generated(session, account_id):
    direction = ready(session, account_id)
    task, _ = gen.create_task(
        session, account_id, direction.id, expected_revision=direction.draft_revision
    )
    session.commit()
    llm = SimpleNamespace(
        generate_direction_description=lambda ctx: StructuredDirection(
            normalized_name="事件检测",
            methods=["SNN"],
            matching_summary="SNN event detection at the edge",
            keywords_en=["event camera"],
            field_basis={
                "methods": {"source": "paper_metadata", "ref_ids": [ctx["papers"][0]["ref_id"]]}
            },
        )
    )
    assert gen.run_generation(session, task.id, llm=llm)["ok"]
    session.commit()
    return direction


def publish(session, direction):
    _manual_description(session, direction)
    _, version = rd.confirm_direction(
        session,
        direction.owner_account_id,
        direction.id,
        expected_revision=direction.draft_revision,
        acknowledge_conflicts=False,
    )
    session.commit()
    return version


@pytest.mark.parametrize("invalid_kind", ["keyword_basis", "foreign_citation", "foreign_basis"])
def test_invalid_model_result_never_becomes_success(rd_db, seeded, settings, invalid_kind):
    with rd_db() as session:
        d = ready(session, seeded["account_id"])
        version = publish(session, d)
        before = rd.structured_of(d).model_dump()
        task, _ = gen.create_task(
            session, seeded["account_id"], d.id, expected_revision=d.draft_revision
        )
        session.commit()
        invalid = {"normalized_name": "不应保存的结果", "matching_summary": "无效候选"}
        if invalid_kind == "keyword_basis":
            invalid["field_basis"] = {"低功耗": {"source": "user_description"}}
        elif invalid_kind == "foreign_citation":
            invalid["representative_papers"] = [{"ref_id": 999999, "title": "外部引用"}]
        else:
            invalid["field_basis"] = {"methods": {"source": "paper_metadata", "ref_ids": [999999]}}
        # Re-parse so values use their actual nested models, as the LLM adapter does.
        invalid = StructuredDirection.model_validate(invalid)
        llm = SimpleNamespace(generate_direction_description=Mock(return_value=invalid))
        result = gen.run_generation(session, task.id, llm=llm)
        session.commit()
        assert result == {"ok": False, "error": "invalid_output"}
        assert llm.generate_direction_description.call_count == 2
        assert task.status == "failed" and task.result == {}
        assert rd.structured_of(d).model_dump() == before
        assert d.active_version_id == version.id


def test_invalid_first_result_can_be_repaired(rd_db, seeded, settings):
    with rd_db() as session:
        d = ready(session, seeded["account_id"])
        task, _ = gen.create_task(
            session, seeded["account_id"], d.id, expected_revision=d.draft_revision
        )
        session.commit()
        invalid = {"normalized_name": "低功耗", "field_basis": {"低功耗": {}}}
        valid = {"normalized_name": "事件视觉", "matching_summary": "以事件相机研究边缘检测"}
        llm = SimpleNamespace(generate_direction_description=Mock(side_effect=[invalid, valid]))
        assert gen.run_generation(session, task.id, llm=llm)["ok"]
        session.commit()
        repair = llm.generate_direction_description.call_args_list[1].args[0]["repair"]
        assert "unknown field" in repair and "低功耗" in repair
        assert rd.structured_of(d).normalized_name == "事件视觉"
        assert task.status == "succeeded"


def test_legacy_keyword_basis_does_not_block_draft_save(rd_db, seeded, settings):
    with rd_db() as session:
        d = generated(session, seeded["account_id"])
        payload = rd.payload_of(d)
        legacy = payload["structured"]
        legacy["field_basis"]["低功耗"] = {"source": "user_description", "ref_ids": []}
        d.draft_payload = {**payload, "structured": legacy}
        session.commit()
        loaded = rd.summary_for(session, d)["draft"]["structured"]
        assert "低功耗" not in loaded["field_basis"]
        assert loaded["methods"] == ["SNN"]
        assert loaded["field_basis"]["methods"]["source"] == "paper_metadata"
        # An already-open old browser still sends its original malformed metadata.
        rd.update_draft(
            session, seeded["account_id"], d.id,
            DirectionPatchRequest(
                expected_revision=d.draft_revision,
                description="更新研究描述，保留已有规范说明与代表论文材料。",
                structured=StructuredDirection.model_validate(legacy),
            ),
        )
        session.commit()
        saved = rd.payload_of(d)["structured"]
        assert "低功耗" not in saved["field_basis"]
        assert saved["methods"] == ["SNN"]
        assert saved["matching_summary"] == legacy["matching_summary"]


def test_stale_candidate_is_rejected_without_losing_content(rd_db, seeded, settings):
    with rd_db() as session:
        d = generated(session, seeded["account_id"])
        rd.update_draft(
            session,
            seeded["account_id"],
            d.id,
            DirectionPatchRequest(
                expected_revision=d.draft_revision,
                description="新的边缘事件视觉研究问题和研究描述，等待重新核对",
            ),
        )
        session.commit()
        with pytest.raises(rd.DirectionError, match="说明尚未核对"):
            rd.confirm_direction(
                session,
                seeded["account_id"],
                d.id,
                expected_revision=d.draft_revision,
                acknowledge_conflicts=False,
            )
        assert rd.structured_of(d).methods == ["SNN"]
        assert d.active_version_id is None
        rd.update_draft(
            session,
            seeded["account_id"],
            d.id,
            DirectionPatchRequest(
                expected_revision=d.draft_revision,
                structured=rd.structured_of(d),
                acknowledge_conflicts=True,
            ),
        )
        _, version = rd.confirm_direction(
            session,
            seeded["account_id"],
            d.id,
            expected_revision=d.draft_revision,
            acknowledge_conflicts=True,
        )
        assert version.structured["methods"] == ["SNN"]
        assert version.structured["matching_summary"] == "SNN event detection at the edge"


def test_identical_reconfirmation_reuses_the_version(rd_db, seeded, settings):
    with rd_db() as session:
        d = generated(session, seeded["account_id"])
        old_revision = d.draft_revision
        _, first = rd.confirm_direction(
            session,
            seeded["account_id"],
            d.id,
            expected_revision=old_revision,
            acknowledge_conflicts=False,
        )
        session.commit()
        for revision in (old_revision, d.draft_revision):
            _, again = rd.confirm_direction(
                session,
                seeded["account_id"],
                d.id,
                expected_revision=revision,
                acknowledge_conflicts=False,
            )
            assert again.id == first.id
            assert again.structured["methods"] == ["SNN"]


def test_same_paper_different_inputs_counts_once(rd_db, seeded, settings):
    with rd_db() as session:
        d = _create(session, seeded["account_id"])
        p = session.get(Paper, seeded["paper_id"])
        p.doi = "10.1000/same"
        for kind, raw in [("doi", p.doi), ("title", p.title)]:
            ref, _ = papers.create_reference(
                session,
                seeded["account_id"],
                d.id,
                expected_revision=d.draft_revision,
                input_kind=kind,
                raw_input=raw,
            )
            papers._apply_paper(ref, p)
            papers.verify_reference(
                session,
                seeded["account_id"],
                d.id,
                expected_revision=d.draft_revision,
                ref_id=ref.id,
                paper_id=None,
                candidate_index=None,
                verified=True,
            )
            session.commit()
        assert rd.summary_for(session, d)["draft"]["verified_paper_count"] == 1
        with pytest.raises(rd.DirectionError) as exc:
            rd.confirm_direction(
                session,
                seeded["account_id"],
                d.id,
                expected_revision=d.draft_revision,
                acknowledge_conflicts=False,
            )
        assert exc.value.code == "unresolved_materials"


def test_draft_seed_does_not_change_recommendations(rd_db, seeded, settings):
    with rd_db() as session:
        d = _create(session, seeded["account_id"])
        _add_verified_paper(session, d, title="Draft seed", paper_id=seeded["paper_id"])
        assert rd.seed_paper_ids_by_open_id(session, {"ou_rd"}, [seeded["paper_id"]]) == {}


def test_current_seed_matches_doi_without_paper_id(rd_db, seeded, settings):
    with rd_db() as session:
        d = ready(session, seeded["account_id"])
        p = session.get(Paper, seeded["paper_id"])
        p.doi = "10.1000/seed.a"
        publish(session, d)
        assert rd.seed_paper_ids_by_open_id(session, {"ou_rd"}, [p.id]) == {"ou_rd": {p.id}}
        refs = rd.draft_refs(session, d.id)
        rd.update_draft(
            session,
            seeded["account_id"],
            d.id,
            DirectionPatchRequest(expected_revision=d.draft_revision, removed_ref_ids=[refs[0].id]),
        )
        _add_verified_paper(session, d, title="Replacement", doi="10.1000/replacement")
        # Until confirmed, v1 still controls seed suppression.
        assert rd.seed_paper_ids_by_open_id(session, {"ou_rd"}, [p.id]) == {"ou_rd": {p.id}}
        publish(session, d)
        assert rd.seed_paper_ids_by_open_id(session, {"ou_rd"}, [p.id]) == {}


def test_changed_method_is_attributed_to_member(rd_db, seeded, settings):
    with rd_db() as session:
        d = generated(session, seeded["account_id"])
        edited = rd.structured_of(d).model_copy(update={"methods": ["Transformer"]})
        rd.update_draft(
            session,
            seeded["account_id"],
            d.id,
            DirectionPatchRequest(expected_revision=d.draft_revision, structured=edited),
        )
        value = rd.structured_of(d)
        assert value.field_basis["methods"].source == "user_edit"
        assert value.field_basis["methods"].ref_ids == []
        assert any("核对匹配摘要" in item for item in value.conflicts)


def test_timeout_cannot_become_late_success(rd_db, seeded, settings):
    with rd_db() as session:
        d = ready(session, seeded["account_id"])
        task, _ = gen.create_task(
            session, seeded["account_id"], d.id, expected_revision=d.draft_revision
        )
        session.commit()

        def slow_model(context):
            with rd_db() as other:
                assert gen.expire_stale_tasks(other, older_than=timedelta(seconds=-1)) == 1
                other.commit()
            return StructuredDirection(normalized_name="迟到结果", matching_summary="不要覆盖超时")

        result = gen.run_generation(
            session, task.id, llm=SimpleNamespace(generate_direction_description=slow_model)
        )
        session.commit()
        assert result["error"] == "stale_worker"
        assert task.status == "failed" and task.error_code == "timeout"
        assert rd.structured_of(d).normalized_name != "迟到结果"


def test_duplicate_worker_does_not_call_model_twice(rd_db, seeded, settings):
    with rd_db() as session:
        d = ready(session, seeded["account_id"])
        task, _ = gen.create_task(
            session, seeded["account_id"], d.id, expected_revision=d.draft_revision
        )
        session.commit()
        second_model = Mock()

        def first_model(context):
            with rd_db() as other:
                result = gen.run_generation(other, task.id, llm=second_model)
                assert result["status"] == "running"
            return StructuredDirection(normalized_name="事件检测", matching_summary="边缘事件检测")

        assert gen.run_generation(
            session, task.id, llm=SimpleNamespace(generate_direction_description=first_model)
        )["ok"]
        second_model.generate_direction_description.assert_not_called()


def test_concurrent_primary_switch_keeps_one_primary(rd_db, seeded, settings):
    with rd_db() as session:
        dirs = [
            ready(session, seeded["account_id"], name="主方向 " + str(i), relation="primary")
            for i in range(2)
        ]
        for d in dirs:
            _manual_description(session, d)
        inputs = [(d.id, d.draft_revision) for d in dirs]

    def confirm(data):
        with rd_db() as session:
            rd.confirm_direction(
                session,
                seeded["account_id"],
                data[0],
                expected_revision=data[1],
                acknowledge_conflicts=False,
            )
            session.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(confirm, inputs))
    with rd_db() as session:
        rows = list(
            session.scalars(
                select(ResearchDirection).where(
                    ResearchDirection.owner_account_id == seeded["account_id"]
                )
            )
        )
        assert sum(row.is_active_primary for row in rows) == 1


def test_local_ambiguity_requires_candidate_selection(rd_db, seeded, settings):
    with rd_db() as session:
        d = _create(session, seeded["account_id"])
        p = session.get(Paper, seeded["paper_id"])
        ref, _ = papers.create_reference(
            session,
            seeded["account_id"],
            d.id,
            expected_revision=d.draft_revision,
            input_kind="title",
            raw_input="Event detection",
        )
        with patch.object(papers, "search_local_title", return_value=[p, p]):
            papers.resolve_reference_entry(session, ref)
        assert ref.parse_status == "ambiguous"
        with pytest.raises(rd.DirectionError) as exc:
            papers.verify_reference(
                session,
                seeded["account_id"],
                d.id,
                expected_revision=d.draft_revision,
                ref_id=ref.id,
                paper_id=None,
                candidate_index=None,
                verified=True,
            )
        assert exc.value.code == "ambiguous"


def test_digest_rechecks_global_exclusion_and_preserves_evidence(rd_db, seeded, settings):
    with rd_db() as session:
        d = ready(session, seeded["account_id"])
        version = publish(session, d)
        profile = session.scalar(select(MemberProfile).where(MemberProfile.open_id == "ou_rd"))
        p = session.get(Paper, seeded["paper_id"])
        job = JobRun(kind="manual_digest", chat_id="rd_chat", status="running")
        session.add(job)
        session.flush()
        match = PaperMatch(
            paper_id=p.id,
            member_profile_id=profile.id,
            score=90,
            reason="v1 event detection",
            matched_keywords=[],
            match_type="precise",
        )
        session.add(match)
        session.add(PaperSummary(paper_id=p.id, summary_zh="事件视觉检测", model="mock"))
        session.flush()
        session.add(
            PaperMatchDirection(
                match_id=match.id,
                direction_id=d.id,
                direction_version_id=version.id,
                direction_name="事件检测 v1",
                score=90,
                hit_concepts=["event"],
                reason="命中检测任务",
            )
        )
        session.flush()
        allocate_member_recommendations(
            session, settings, job, "rd_chat", [profile], [p.id], date.today()
        )
        session.commit()
        rec = session.scalar(select(MemberRecommendation))
        assert rec.direction_evidence[0]["version_id"] == version.id
        pipeline = object.__new__(PipelineService)
        pipeline._session = session
        pipeline._settings = settings
        assert pipeline._build_digest_items(job.id, "rd_chat", [p.id], personalized=True)
        profile.negative_keywords = ["event"]
        session.commit()
        assert pipeline._build_digest_items(job.id, "rd_chat", [p.id], personalized=True) == []
        profile.negative_keywords = []
        rd.archive_direction(session, seeded["account_id"], d.id)
        session.commit()
        assert pipeline._build_digest_items(job.id, "rd_chat", [p.id], personalized=True) == []
        assert rec.direction_evidence[0]["direction_name"] == "事件检测 v1"
