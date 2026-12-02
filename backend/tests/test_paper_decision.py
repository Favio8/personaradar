from io import BytesIO
from unittest.mock import Mock, patch

import pytest
from PIL import Image, ImageDraw
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.schemas.llm import MatchAssessment, PaperAnalysis, PaperDecision
from app.services.direction_evidence import delivery_allowed
from app.services.llm_service import LlmService, LlmUnavailableError
from app.services.paper_decision import evaluate_paper_decision, validate_decision_gates
from app.services.pipeline import PipelineService
from tests.test_member_portal import (
    make_paper,
    make_profile,
    make_recommendation,
    portal_session,
    run_request,
)


def abstract():
    return {
        "source_id": "abstract",
        "page": None,
        "locator": "Abstract",
        "observed": "Uses event cameras",
    }


def table():
    return {
        "source_id": "document-1",
        "page": 8,
        "locator": "Table 2",
        "observed": "Latency comparison",
    }


@pytest.fixture
def llm():
    service = Mock(spec=LlmService)
    service.last_call_metadata = {}
    service.model_in_use.side_effect = lambda *, vision=False: "vision" if vision else "text"
    service.assess_paper_decision.return_value = {
        "tier": "must_read",
        "raw_relevance": 88,
        "summary_zh": "事件相机研究",
        "core_method": "Event reconstruction",
        "key_results": ["Lower latency"],
        "must_read_reason": "Latency evaluation",
        "topic_fit": ["Event cameras"],
        "evidence": [abstract()],
    }
    service.inspect_paper_visuals.return_value = {
        "sufficient": True,
        "reason": "可辨认",
        "evidence": [table()],
    }
    service.critic_paper_decision.return_value = {"critic_passed": True, "critic_reason": "有依据"}
    return service


def evaluate(service, **kwargs):
    return evaluate_paper_decision(
        service,
        paper=make_paper(1, "Event cameras"),
        profile=make_profile(1, "group"),
        settings=Settings(_env_file=None),
        profile_version="v1",
        raw_relevance=88,
        summary_zh="摘要",
        core_method="事件重建",
        key_results=["降低延迟"],
        reason="事件相机",
        **kwargs,
    )


def test_complete_and_missing_visuals(llm):
    with patch("app.services.paper_documents.page_images", return_value=["a", "b", "c"]) as render:
        llm.inspect_paper_visuals.return_value["evidence"] += [
            dict(table(), page=12),
            dict(table(), source_id="other"),
        ]
        full = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[0, 8, 8, 9, 10, 12], max_pdf_pages=12)
        render.assert_called_once_with(b"pdf", [8, 9, 10])
        llm.inspect_paper_visuals.assert_called_once_with(
            paper_title="Event cameras",
            source_id="document-1",
            pages=[8, 9, 10],
            images=["a", "b", "c"],
        )
        assert full["deliverable"] and full["decision"]["tier"] == "must_read"
        assert full["decision"]["evidence"] == [abstract(), table()]
        assert full["vision_model"] == "vision"
        llm.inspect_paper_visuals.return_value = {
            "sufficient": False,
            "reason": "表格不可读",
            "evidence": [],
        }
        missing = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[8])
    assert missing["deliverable"] and missing["decision"]["tier"] == "daily_digest"
    assert missing["decision"]["evidence"] == [abstract()] and missing["downgrade_reason"]
    assert evaluate(llm)["decision"]["tier"] == "daily_digest"


@pytest.mark.parametrize("tier", ["daily_digest", "discard"])
def test_abstract_tiers(llm, tier):
    llm.assess_paper_decision.return_value["tier"] = tier
    load_pdf = Mock(side_effect=AssertionError("No full text needed for this tier"))
    result = evaluate(llm, load_pdf=load_pdf)
    load_pdf.assert_not_called()
    assert result["proposed_tier"] == tier and result["deliverable"] == (tier == "daily_digest")
    llm.inspect_paper_visuals.assert_not_called()
    if tier == "discard":
        llm.critic_paper_decision.assert_not_called()
        assert not delivery_allowed(
            Mock(), Mock(), Mock(), Mock(), [], combined_evidence={"decision_snapshot": result}
        )


@pytest.mark.parametrize("passed,results", [(False, ["measured"]), (True, [])])
def test_must_read_rejection_retains_verdict(llm, passed, results):
    llm.assess_paper_decision.return_value["key_results"] = results
    llm.critic_paper_decision.return_value.update(critic_passed=passed, critic_reason="review")
    with patch("app.services.paper_documents.page_images", return_value=["png"]):
        result = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[8])
    assert not result["deliverable"] and result["proposed_tier"] == "must_read"
    assert result["decision"]["tier"] == "discard"
    assert (
        result["decision"]["critic_passed"] is passed
        and result["decision"]["critic_reason"] == "review"
    )


@pytest.mark.parametrize(
    "invalid",
    [
        dict(table(), page=9),
        dict(table(), source_id="other"),
        dict(abstract(), page=1),
        dict(table(), page=None),
    ],
)
def test_hard_gates(invalid, record_property):
    decision = PaperDecision(
        tier="discard", raw_relevance=64, summary_zh="摘要", evidence=[invalid]
    )
    ok, reasons = validate_decision_gates(
        decision,
        allowed_sources={"abstract": None, "document-1": 8},
        raw_threshold=65,
        negative_keywords=["CAMERA"],
        corpus="camera",
        withdrawn=True,
        duplicate=True,
        expected_profile_version="v1",
        actual_profile_version="v2",
    )
    record_property("gate", dict(deliverable=ok, reasons=reasons, reference=invalid))
    assert not ok and reasons == [
        "source_withdrawn",
        "duplicate_paper",
        "profile_version_mismatch",
        "negative_keyword_matched",
        "below_raw_threshold",
        "tier_discarded",
        "critic_failed",
        "invalid_evidence_reference",
    ]


def test_must_read_threshold_and_fulltext(llm):
    decision = PaperDecision.model_validate(
        {**llm.assess_paper_decision.return_value, "critic_passed": True, "raw_relevance": 79}
    )
    assert validate_decision_gates(
        decision,
        allowed_sources={"abstract": None},
        raw_threshold=65,
        negative_keywords=[],
        corpus="",
    ) == (False, ["must_read_below_threshold", "must_read_missing_fulltext_evidence"])


def test_invalid_json_and_model_outage_propagate(record_property):
    service = object.__new__(LlmService)
    with (
        patch.object(service, "_create_completion", return_value="invalid"),
        pytest.raises(ValueError, match="JSON"),
    ):
        evaluate(service)
    outage = LlmUnavailableError("offline")
    with (
        patch.object(service, "_create_completion", side_effect=outage),
        pytest.raises(LlmUnavailableError) as caught,
    ):
        evaluate(service)
    assert caught.value is outage
    record_property("model_error", type(caught.value).__name__)


def test_render_real_pdf_page_for_inspection(llm):
    pages = [Image.new("RGB", (320, 120), "white") for _ in range(8)]
    draw = ImageDraw.Draw(pages[7])
    draw.text((10, 10), "Table 2. Latency comparison", fill="black")
    draw.text((10, 45), "Method A    8 ms", fill="black")
    stream = BytesIO()
    pages[0].save(stream, format="PDF", save_all=True, append_images=pages[1:])
    snapshot = evaluate(llm, pdf_bytes=stream.getvalue(), visual_pages=[8], max_pdf_pages=8)
    call = llm.inspect_paper_visuals.call_args.kwargs
    assert call["pages"] == [8] and call["images"][0].startswith("data:image/png;base64,")
    assert snapshot["deliverable"] and snapshot["decision"]["evidence"][-1] == table()


@pytest.mark.parametrize("critic_passed", [True, False])
def test_persist_match_snapshot_and_qualification(llm, critic_passed):
    session = Mock(spec=Session)
    session.scalar.return_value = None
    session.scalars.return_value = []
    session.execute.return_value.all.return_value = []
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.critic_paper_decision.return_value["critic_passed"] = critic_passed
    pipeline = PipelineService(
        session, Settings(_env_file=None), llm_service=llm, feishu_service=Mock()
    )
    analysis = PaperAnalysis(
        summary_zh="摘要", matches=[MatchAssessment(member_profile_id=1, score=88, reason="match")]
    )
    qualified = pipeline._persist_analysis(
        make_paper(1, "Event cameras"),
        analysis,
        [make_profile(1, "group")],
        None,
        None,
        chat_id="group",
        evaluate_decisions=True,
    )
    assert qualified == ([1] if critic_passed else [])
    upsert = session.execute.call_args_list[1].args[0].compile(dialect=postgresql.dialect())
    stored = upsert.params["combined_evidence_m0"]["decision_snapshot"]
    assert (
        stored["deliverable"] is critic_passed
        and stored["decision"]["critic_passed"] is critic_passed
    )


def test_portal_returns_saved_decision_and_legacy_null(llm):
    snapshot = evaluate(llm)
    rows = [
        (
            make_recommendation(i, 11, "chat_a", i, combined_evidence=value),
            make_paper(i, "Title"),
            None,
            "群",
        )
        for i, value in enumerate([{"decision_snapshot": snapshot}, {}], 1)
    ]
    session = portal_session(
        scalar_results=[make_profile(11, "chat_a"), 2],
        scalars_results=[["chat_a"]],
        execute_results=[rows, [], []],
    )
    response = run_request(session, "GET", "/api/member/recommendations")
    assert response.status_code == 200
    assert [item["decision"] for item in response.json()["items"]] == [snapshot, None]
