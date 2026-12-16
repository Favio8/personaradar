from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PIL import Image, ImageDraw
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import JobRun
from app.schemas.llm import MatchAssessment, PaperAnalysis, PaperDecision
from app.services.direction_evidence import delivery_allowed
from app.services.llm_service import LlmService, LlmUnavailableError
from app.services.paper_decision import evaluate_paper_decision, validate_decision_gates
from app.services.pdf_table_evidence import Cell, bind_cell, corroborate_table_cells
from app.services.pipeline import CandidateDiscovery, PipelineService
from app.services.sources.base import PaperCandidate
from tests.test_member_portal import (
    make_paper,
    make_profile,
    make_recommendation,
    portal_session,
    run_request,
)
from tests.test_pdf_table_evidence import _pdf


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
        "observed": "Method A · Latency = 8 ms",
    }


@pytest.fixture
def llm(monkeypatch):
    rows = [
        [Cell("Table 2: Latency comparison", 10, 150)],
        [Cell("Method", 10, 40), Cell("Latency", 170, 210)],
        [Cell("Method A", 10, 58), Cell("8 ms", 178, 202)],
    ]
    monkeypatch.setattr(
        "app.services.paper_decision.corroborate_table_cells",
        lambda _body, items: [
            item.model_copy(update={"observed": observed})
            for item in items if (observed := bind_cell(item, rows))
        ],
    )
    monkeypatch.setattr(
        "app.services.paper_documents.visible_page_text",
        lambda *_args: {8: "Table 2: Latency comparison\nMethod A  8 ms"},
    )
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
    service.critic_grounded_evidence.return_value = {
        "critic_passed": True, "critic_reason": "有依据",
    }
    return service


def evaluate(service, **kwargs):
    paper = make_paper(1, "Event cameras")
    paper.abstract = "Method A uses event cameras."
    return evaluate_paper_decision(
        service,
        paper=paper,
        profile=make_profile(1, "group"),
        settings=kwargs.pop("settings", Settings(
            _env_file=None, llm_provider="ollama",
            minicpm_text_model="openbmb/minicpm5-2b:2b",
            minicpm_vision_model="openbmb/minicpm-v4.7:1b",
        )),
        profile_version="v1",
        raw_relevance=88,
        summary_zh="摘要",
        core_method="事件重建",
        key_results=["降低延迟"],
        reason="事件相机",
        **kwargs,
    )


def test_complete_and_missing_visuals(llm):
    with patch(
        "app.services.paper_documents.page_image_pairs",
        return_value=[(8, "a"), (9, "b"), (10, "c")],
    ) as render:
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


def test_invented_abstract_quote_is_dropped_without_visual_followup(llm):
    # Split text/vision models skip the follow-up path but must still quote the abstract.
    settings = Settings(
        _env_file=None, llm_provider="ollama",
        minicpm_text_model="openbmb/minicpm5-2b:2b",
        minicpm_vision_model="openbmb/minicpm-v4.7:1b",
    )
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.assess_paper_decision.return_value["evidence"] = [
        dict(abstract(), observed="Achieves state of the art on ImageNet"),
    ]
    result = evaluate(llm, settings=settings)
    assert result["decision"]["tier"] == "discard"
    assert not result["deliverable"]
    llm.assess_paper_decision.return_value["evidence"] = [abstract()]
    kept = evaluate(llm, settings=settings)
    assert kept["decision"]["evidence"] == [abstract()]
    assert kept["deliverable"]


def test_pdf_cache_os_error_downgrades_instead_of_dropping(llm):
    load_pdf = Mock(side_effect=PermissionError("file is locked"))
    result = evaluate(llm, load_pdf=load_pdf)
    load_pdf.assert_called_once()
    assert result["decision"]["tier"] == "daily_digest"
    assert result["deliverable"]
    assert "PermissionError" in result["downgrade_reason"]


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


def single_v47() -> Settings:
    tag = "openbmb/minicpm-v4.7:1b"
    return Settings(_env_file=None, llm_provider="ollama", minicpm_text_model=tag,
                    minicpm_vision_model=tag, ollama_base_url="http://127.0.0.1:11434")


def test_v47_can_promote_digest_after_one_model_selected_followup(llm):
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.plan_visual_followup.return_value = {
        "action": "inspect_page", "page": 8, "reason": "有可辨认的数据行",
    }
    with patch(
        "app.services.paper_documents.page_image_pairs",
        side_effect=[[(8, "thumbnail")], [(8, "detail")]],
    ) as render:
        result = evaluate(llm, settings=single_v47(), pdf_bytes=b"pdf", visual_pages=[8])
    assert result["deliverable"] and result["decision"]["tier"] == "must_read"
    assert render.call_args_list[0].kwargs == {"max_side": 640}
    assert render.call_count == 2
    assert llm.inspect_paper_visuals.call_args.kwargs["images"] == ["detail"]
    assert result["visual_review"][0]["target_page"] == 8
    assert result["visual_review"][1]["outcome"] == "confirmed"
    assert llm.critic_grounded_evidence.call_args.kwargs["observations"] == [table()["observed"]]
    assert "8 ms" in llm.critic_grounded_evidence.call_args.kwargs["excerpt"]
    assert result["decision"]["key_results"] == [table()["observed"]]


@pytest.mark.parametrize("action,page", [("stop", None), ("inspect_page", 9)])
def test_v47_followup_respects_stop_and_page_allowlist(llm, action, page):
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.plan_visual_followup.return_value = {"action": action, "page": page, "reason": "证据不足"}
    with patch("app.services.paper_documents.page_image_pairs", return_value=[(8, "thumbnail")]):
        result = evaluate(llm, settings=single_v47(), pdf_bytes=b"pdf", visual_pages=[8])
    llm.inspect_paper_visuals.assert_not_called()
    assert result["decision"]["tier"] == "daily_digest"
    assert result["decision"]["evidence"] == [abstract()]
    assert result["visual_review"][0]["action"] == action


def test_v47_does_not_promote_unconfirmed_reading(llm):
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.plan_visual_followup.return_value = {
        "action": "inspect_page", "page": 8, "reason": "补读数据行",
    }
    llm.inspect_paper_visuals.return_value["evidence"][0]["observed"] = "Method A · Latency = 99.9"
    with patch("app.services.paper_documents.page_image_pairs", return_value=[(8, "png")]):
        result = evaluate(llm, settings=single_v47(), pdf_bytes=b"pdf", visual_pages=[8])
    assert result["decision"]["tier"] == "daily_digest"
    assert result["visual_review"][1]["outcome"] == "insufficient"
    assert result["decision"]["evidence"] == [abstract()]


@pytest.mark.parametrize(("observed", "tier"), [
    ("Transformer base · BLEU / EN-DE = 27.3", "must_read"),
    ("Transformer big · BLEU / EN-DE = 28.4", "daily_digest"),
    ("Transformer base · BLEU / EN-FR = 38.1", "daily_digest"),
    ("Transformer base · BLEU / EN-FR = 27.3", "daily_digest"),
])
def test_v47_delivers_only_the_requested_grounded_cell(llm, monkeypatch, observed, tier):
    monkeypatch.setattr(
        "app.services.paper_decision.corroborate_table_cells", corroborate_table_cells,
    )
    llm.plan_visual_followup.return_value = {
        "action": "inspect_page", "page": 1, "reason": "选中有结果的表格页",
    }
    llm.inspect_paper_visuals.return_value["evidence"] = [dict(table(), page=1, observed=observed)]
    goal = "Read Table 2, Transformer base, BLEU / EN-DE"
    result = evaluate(
        llm, settings=single_v47(), pdf_bytes=_pdf(False), visual_pages=[1],
        requested_table="2", evidence_focus=goal,
    )
    assert result["decision"]["tier"] == tier
    assert llm.inspect_paper_visuals.call_args.kwargs["target"] == (
        "Table 2", "Transformer base", "BLEU / EN-DE",
    )
    if tier == "must_read":
        assert llm.critic_grounded_evidence.call_args.kwargs["focus"] == goal
    else:
        assert result["decision"]["evidence"] == [abstract()]


def test_explicit_table_is_reviewed_even_if_draft_quotes_no_abstract(llm, monkeypatch):
    monkeypatch.setattr(
        "app.services.paper_decision.corroborate_table_cells", corroborate_table_cells,
    )
    llm.assess_paper_decision.return_value.update(tier="daily_digest", evidence=[])
    llm.plan_visual_followup.return_value = {
        "action": "inspect_page", "page": 1, "reason": "核对指定表格",
    }
    llm.inspect_paper_visuals.return_value["evidence"] = [
        dict(table(), page=1, observed="Transformer base · BLEU / EN-DE = 27.3"),
    ]
    result = evaluate(
        llm, settings=single_v47(), pdf_bytes=_pdf(False), visual_pages=[1],
        requested_table="2", evidence_focus="Table 2, Transformer base, EN-DE BLEU",
    )
    assert result["deliverable"] and result["decision"]["tier"] == "must_read"
    assert len(result["decision"]["evidence"]) == 1
    assert result["decision"]["evidence"][0]["source_id"] == "document-1"


def test_v47_discards_a_digest_with_no_verbatim_abstract_evidence(llm):
    draft = llm.assess_paper_decision.return_value
    draft["tier"] = "daily_digest"
    draft["evidence"] = [dict(abstract(), observed="Invented observation")]
    result = evaluate(llm, settings=single_v47(), pdf_bytes=b"pdf", visual_pages=[8])
    assert result["decision"]["tier"] == "discard" and not result["deliverable"]
    assert result["decision"]["evidence"] == []
    llm.plan_visual_followup.assert_not_called()


@pytest.mark.parametrize("reply", [{"verdict": "maybe"}, {"verdict": True}])
def test_grounded_critic_rejects_invalid_verdicts(reply):
    service = object.__new__(LlmService)
    service._json_completion = Mock(return_value=reply)
    with pytest.raises(ValueError, match="Invalid grounded evidence review"):
        service.critic_grounded_evidence(excerpt="Literal excerpt", observations=["Literal"])


@pytest.mark.parametrize("passed,results", [(False, ["measured"]), (True, [])])
def test_must_read_rejection_retains_verdict(llm, passed, results):
    llm.assess_paper_decision.return_value["key_results"] = results
    llm.critic_paper_decision.return_value.update(critic_passed=passed, critic_reason="review")
    with patch("app.services.paper_documents.page_image_pairs", return_value=[(8, "png")]):
        result = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[8])
    assert result["deliverable"] is passed and result["proposed_tier"] == "must_read"
    assert result["decision"]["tier"] == ("must_read" if passed else "discard")
    assert (
        result["decision"]["critic_passed"] is passed
        and result["decision"]["critic_reason"] == "review"
    )


def test_low_must_read_score_preserves_digest(llm):
    llm.assess_paper_decision.return_value["raw_relevance"] = 75
    result = evaluate(llm)
    assert result["deliverable"] and result["decision"]["tier"] == "daily_digest"
    llm.inspect_paper_visuals.assert_not_called()


def test_leaving_full_pdf_review_for_top_candidates_still_checks_abstract_evidence(llm):
    load_pdf = Mock(side_effect=AssertionError("PDF review is reserved for higher-ranked papers"))
    result = evaluate(llm, load_pdf=load_pdf, allow_deep=False)
    assert result["deliverable"] and result["decision"]["tier"] == "daily_digest"
    assert result["decision"]["evidence"] == [abstract()]
    load_pdf.assert_not_called()
    llm.inspect_paper_visuals.assert_not_called()
    llm.critic_paper_decision.assert_called_once()


def test_unconfirmed_visual_cell_is_not_presented_as_evidence(llm):
    llm.inspect_paper_visuals.return_value["evidence"][0]["observed"] = "Method A · Latency = 99.9"
    with patch("app.services.paper_documents.page_image_pairs", return_value=[(8, "png")]):
        result = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[8])
    assert result["deliverable"] and result["decision"]["tier"] == "daily_digest"
    assert result["decision"]["evidence"] == [abstract()]


def test_temporary_vision_outage_does_not_publish_duplicate_blocking_digest(llm):
    llm.inspect_paper_visuals.side_effect = LlmUnavailableError("offline")
    with patch("app.services.paper_documents.page_image_pairs", return_value=[(8, "png")]):
        # Routine profile scans degrade gracefully to abstract-backed daily_digest
        # instead of dropping high-scoring papers when 1B vision is transiently offline.
        result = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[8])
        # Explicit table-targeted goals still hold back delivery when the table cannot be verified.
        table_result = evaluate(
            llm, pdf_bytes=b"pdf", visual_pages=[8], requested_table="2"
        )
    assert result["vision_retryable"] and result["deliverable"]
    assert result["decision"]["tier"] == "daily_digest"
    assert result["decision"]["evidence"] == [abstract()]
    assert table_result["vision_retryable"] and not table_result["deliverable"]
    assert "vision_temporarily_unavailable" in table_result["gate_reasons"]


def test_invalid_decision_only_removes_the_affected_paper(llm, monkeypatch):
    session = Mock(spec=Session)
    profile = make_profile(1, "group")
    pipeline = PipelineService(session, Settings(_env_file=None), llm_service=llm)
    monkeypatch.setattr(pipeline, "_resolve_chats", lambda _: [
        SimpleNamespace(chat_id="group", direction_config={}, timezone="UTC"),
    ])
    monkeypatch.setattr(pipeline, "_profiles_for_chat", lambda _: [profile])
    monkeypatch.setattr("app.services.pipeline._profile_has_content", lambda *_: True)
    monkeypatch.setattr("app.services.pipeline.to_member_context", lambda *_: Mock())
    candidates = [
        PaperCandidate(
            source="arxiv", external_id=name, title=name, authors=[], abstract="", url="",
        )
        for name in ("first", "second", "third")
    ]
    monkeypatch.setattr(pipeline, "_discover_candidates", lambda *_args, **_kwargs:
        CandidateDiscovery(candidates=candidates, source="test", terms=[], categories=[]))
    monkeypatch.setattr(pipeline, "_persist_paper", Mock(
        side_effect=[make_paper(index, name) for index, name in enumerate(
            ("first", "second", "third"), 1,
        )],
    ))
    monkeypatch.setattr(pipeline, "_persist_analysis", Mock(
        side_effect=[[1], ValueError("Invalid decision"), [1]],
    ))
    result = pipeline.prepare(
        JobRun(id="task", kind="manual_digest", chat_id="group", result={}),
        query="camera", requester_open_id=profile.open_id, evaluate_decisions=True,
    )
    assert result["chats"]["group"]["paper_ids"] == [1, 3]
    assert result["analysis_failures"] == 1
    assert result["paper_errors"] == [{"id": "second", "stage": "decision"}]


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


def test_invalid_json_propagates_and_model_outage_degrades_to_abstract(record_property):
    service = object.__new__(LlmService)
    with (
        patch.object(service, "_create_completion", return_value="invalid"),
        pytest.raises(ValueError, match="JSON"),
    ):
        evaluate(service)
    outage = LlmUnavailableError("offline")
    with patch.object(service, "_create_completion", side_effect=outage):
        degraded = evaluate(service)
    assert degraded["deliverable"] is True
    assert degraded["model_degraded"] is True
    assert degraded["decision"]["tier"] == "daily_digest"
    assert degraded["decision"]["evidence"] == [
        {
            "source_id": "abstract",
            "page": None,
            "locator": "Abstract",
            "observed": "Method A uses event cameras.",
        }
    ]
    assert "暂不可用" in degraded["downgrade_reason"]
    record_property("model_degraded", degraded["model_degraded"])

    # Hard gates still apply during model outage fallback (e.g. withdrawn or empty abstract).
    with patch.object(service, "_create_completion", side_effect=outage):
        blocked = evaluate(service, withdrawn=True)
    assert blocked["deliverable"] is False
    assert "source_withdrawn" in blocked["gate_reasons"]

    paper = make_paper(1, "No abstract paper")
    paper.abstract = ""
    with patch.object(service, "_create_completion", side_effect=outage):
        no_abstract = evaluate_paper_decision(
            service,
            paper=paper,
            profile=make_profile(1, "group"),
            settings=Settings(_env_file=None, llm_provider="ollama"),
            profile_version="v1",
            raw_relevance=88,
            summary_zh="摘要",
            core_method="方法",
            key_results=[],
            reason="理由",
        )
    assert no_abstract["deliverable"] is False
    assert no_abstract["decision"]["tier"] == "discard"


def test_critic_outage_on_daily_digest_degrades_to_abstract_instead_of_dropping(llm):
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.critic_paper_decision.side_effect = LlmUnavailableError("critic offline")
    result = evaluate(llm)
    assert result["deliverable"] is True
    assert result["model_degraded"] is True
    assert result["decision"]["tier"] == "daily_digest"
    assert result["decision"]["evidence"] == [abstract()]
    assert result["decision"]["core_method"] == ""
    assert result["decision"]["key_results"] == []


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
    paper = make_paper(1, "Event cameras")
    paper.abstract = "Method A uses event cameras."
    qualified = pipeline._persist_analysis(
        paper,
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
        scalar_results=[make_profile(11, "chat_a")],
        scalars_results=[["chat_a"]],
        execute_results=[[(2, 0, 0, 0)], rows, [], []],
    )
    response = run_request(session, "GET", "/api/member/recommendations")
    assert response.status_code == 200
    assert [item["decision"] for item in response.json()["items"]] == [snapshot, None]


def test_direct_visual_inspection_records_visual_review_and_crops_detected_table(
    llm, monkeypatch
):
    from app.services import paper_decision, paper_documents, pdf_table_evidence
    from tests.test_pdf_table_evidence import _pdf

    monkeypatch.setattr(
        paper_decision, "corroborate_table_cells", pdf_table_evidence.corroborate_table_cells
    )
    pdf = _pdf(False)
    crops_used: list[tuple[float, float, float, float]] = []
    real_page_image_pairs = paper_documents.page_image_pairs

    def spy_page_image_pairs(body, pages, **kwargs):
        crops_used.append(kwargs.get("crop", (0, 0, 0, 0)))
        return real_page_image_pairs(body, pages, **kwargs)

    monkeypatch.setattr(paper_documents, "page_image_pairs", spy_page_image_pairs)
    llm.inspect_paper_visuals.return_value = {
        "sufficient": True,
        "reason": "已提取待核对读数",
        "evidence": [
            {
                "source_id": "document-1",
                "page": 1,
                "locator": "Table 2",
                "observed": "Transformer base · BLEU / EN-DE = 27.3",
            }
        ],
    }
    snapshot = evaluate(
        llm,
        pdf_bytes=pdf,
        visual_pages=[1],
        max_pdf_pages=1,
    )
    assert snapshot["decision"]["tier"] == "must_read"
    assert snapshot.get("visual_review")
    step = snapshot["visual_review"][0]
    assert step["pages"] == [1]
    assert step["outcome"] == "confirmed"
    # Even without requested_table, the detected table on page 1 must be cropped for the 1B VLM.
    assert any(c != (0, 0, 0, 0) for c in crops_used)


def test_clean_abstract_evidence_dedupes_and_drops_code_url_boilerplate():
    from app.schemas.llm import EvidenceItem
    from app.services.paper_decision import _clean_abstract_evidence

    abstract_text = (
        "We propose MIMPA to poison shared memory in multi-agent systems. "
        "MIMPA remains effective under hierarchical memory management. "
        "Our code is available at https://github.com/ahnji0520/MIMPA-code."
    )
    raw = [
        EvidenceItem(
            source_id="abstract",
            page=None,
            locator="Abstract",
            observed="We propose MIMPA to poison shared memory in multi-agent systems.",
        ),
        EvidenceItem(
            source_id="abstract",
            page=None,
            locator="Abstract",
            observed="We propose MIMPA to poison shared memory in multi-agent systems.",
        ),
        EvidenceItem(
            source_id="abstract",
            page=None,
            locator="Abstract",
            observed="Our code is available at https://github.com/ahnji0520/MIMPA-code.",
        ),
    ]
    cleaned = _clean_abstract_evidence(raw, abstract_text)
    assert len(cleaned) == 1
    assert "MIMPA" in cleaned[0].observed
    assert "github.com" not in cleaned[0].observed


def test_pdf_sections_and_deep_reading_note_html():
    from app.services.paper_decision import _sanitize_deep_note
    from app.services.pdf_sections import extract_pdf_sections
    from app.services.zotero_client import render_child_note_html

    segments = [
        {
            "page": 1,
            "locator": "pdf:1",
            "text": (
                "1 Introduction\n"
                "Multi-agent systems rely on shared memory to accumulate experience across tasks.\n"
                "However, malicious insiders can poison stored collaboration records persistently.\n"
            ),
        },
        {
            "page": 3,
            "locator": "pdf:3",
            "text": (
                "3 Method\n"
                "MIMPA embeds a target-specific payload during earlier benign collaboration.\n"
                "Figure 1: Overview of the MIMPA two-stage memory poisoning workflow.\n"
            ),
        },
        {
            "page": 5,
            "locator": "pdf:5",
            "text": (
                "4 Experiments\n"
                "We evaluate on MMLU-Pro, TruthfulQA, and MedMCQA under Basic and G-Memory.\n"
            ),
        },
        {
            "page": 8,
            "locator": "pdf:8",
            "text": (
                "6 Limitations\n"
                "Auditing partially mitigates the attack but incurs overhead on long histories.\n"
                "References\n"
                "[1] Someone 2024.\n"
            ),
        },
    ]
    sections = extract_pdf_sections(segments)
    assert "[P.1]" in sections["introduction"]
    assert "[P.3]" in sections["method"]
    assert "[P.5]" in sections["experiments"]
    assert "[P.8]" in sections["limitations"]
    assert "Someone 2024" not in sections["limitations"]
    assert any("Figure 1:" in cap for cap in sections["figure_captions"])

    sanitized = _sanitize_deep_note(
        {
            "one_liner": "本文首次针对多智能体共享记忆安全提出 MIMPA 攻击方法。",
            "problem_statement": "多智能体共享记忆可能被恶意成员持久化投毒。",
            "method_breakdown": [
                "第一阶段 [P.3]：在正常协作答对时植入目标载荷，避免 [P.99] 幻觉页码。"
            ],
            "experimental_setup": "在 MMLU-Pro、TruthfulQA 与 MedMCQA 基准上评估。",
            "main_findings": ["在 G-Memory 分层记忆管理下依然有效。"],
            "limitations": ["现有审计机制仅能部分缓解该攻击。"],
            "direction_takeaways": ["为分层记忆管理提供安全威胁参考。"],
        },
        title="Insider Memory Poisoning",
        full_corpus=sections["full_corpus"] + "\nhierarchical memory management",
        direction_terms=["分层记忆管理", "遗忘机制"],
        term_aliases=None,
        figure_captions=sections["figure_captions"],
        page_count=8,
    )
    assert sanitized is not None
    # Unsupported novelty claim "首次" and out-of-range page "[P.99]" must be stripped.
    assert "首次" not in sanitized["one_liner"]
    assert "[P.3]" in sanitized["method_breakdown"][0]
    assert "[P.99]" not in sanitized["method_breakdown"][0]

    paper = make_paper(16, "Insider Memory Poisoning in Multi-Agent Systems")
    snapshot = {
        "text_model": "openbmb/minicpm5-2b:2b",
        "vision_model": "openbmb/minicpm-v4.7:1b",
        "critic_model": "openbmb/minicpm5-2b:2b",
        "policy_version": "minicpm-decision-v5",
        "deep_note": sanitized,
        "table_comparisons": [
            {
                "page": 5,
                "locator": "Table 1",
                "metric": "MMLU-Pro / Acc (↓)",
                "ours_row": "MIMPA (Ours)",
                "ours_value": "63.0",
                "baseline_row": "AutoTransform (Huang et al., 2025)",
                "baseline_value": "77.0",
                "delta": "-14",
                "summary": "P.5 Table 1 · MMLU-Pro / Acc (↓)：MIMPA (Ours) = 63.0 vs AutoTransform = 77.0（差值 -14）",
            }
        ],
        "decision": {
            "summary_zh": "论文提出 MIMPA 攻击。",
            "core_method": "MIMPA 共享记忆投毒方法。",
            "must_read_reason": "与分层记忆管理直接相关。",
            "topic_fit": ["分层记忆管理"],
            "key_results": ["揭示了共享记忆可成为持久化攻击面。"],
            "critic_reason": "已核对摘要、课题匹配与原文依据",
            "evidence": [
                {"source_id": "abstract", "page": None, "locator": "Abstract", "observed": "We propose MIMPA."},
                {"source_id": "document-1", "page": 5, "locator": "Table 1", "observed": "MIMPA (Ours) · MMLU-Pro / Acc (↓) = 63.0"},
            ],
        },
    }
    html_note, _ = render_child_note_html(paper, None, snapshot)
    assert "<table>" in html_note
    assert "MIMPA (Ours)：63.0" in html_note
    assert "一、一句话定位与核心痛点" in html_note
    assert "二、方法框架拆解" in html_note
    assert "三、实验设置与已核验核心结果" in html_note
    assert "四、与你课题的结合点与可借鉴之处" in html_note
    assert "五、局限性与风险边界" in html_note
    assert "揭示了共享记忆可成为持久化攻击面。" in html_note
    # Reading note must stay clean: no model/audit boilerplate or raw evidence dump.
    assert "原文定位证据" not in html_note
    assert "质检理由与模型版本" not in html_note
    assert "text_model" not in html_note
    assert "openbmb/minicpm" not in html_note
    assert "1B 视觉核验" not in html_note

    # When limitations are absent, section 5 must be omitted honestly.
    no_lim_snapshot = {**snapshot, "deep_note": {**sanitized, "limitations": []}}
    no_lim_html, _ = render_child_note_html(paper, None, no_lim_snapshot)
    assert "五、局限性与风险边界" not in no_lim_html


def test_regenerate_deep_reading_note_replaces_legacy_html():
    from app.services.paper_decision import regenerate_deep_reading_note

    class FakeLlm:
        def synthesize_deep_reading_note(self, **_kwargs):
            return {
                "one_liner": "针对多智能体共享记忆安全问题，提出 MIMPA 内部投毒攻击方法。",
                "problem_statement": "多智能体共享记忆可能被恶意成员在正常协作中持久化投毒。",
                "method_breakdown": ["第一阶段 [P.2]：在正常协作答对时嵌入载荷。"],
                "experimental_setup": "在 MMLU-Pro 基准上与 AutoTransform 对比。",
                "main_findings": ["在分层记忆管理下依然保持有效。"],
                "limitations": [],
                "direction_takeaways": ["为分层记忆管理提供安全防护视角。"],
            }

    paper = make_paper(16, "Insider Memory Poisoning in Multi-Agent Systems")
    paper.abstract = "MIMPA exploits shared memory under hierarchical memory management."
    legacy_snapshot = {
        "local_note_html": "<h1>Old</h1><h2>原文定位证据</h2><h2>质检理由与模型版本</h2>",
        "decision": {
            "tier": "must_read",
            "summary_zh": "旧摘要。",
            "core_method": "MIMPA",
            "must_read_reason": "与分层记忆管理相关。",
            "topic_fit": ["分层记忆管理"],
            "key_results": [],
            "evidence": [],
        },
    }
    segments = [
        {"page": 1, "text": "1 Introduction\nShared memory in multi-agent systems is vulnerable."},
        {"page": 2, "text": "2 Method\nMIMPA embeds payload during benign collaboration."},
    ]
    updated = regenerate_deep_reading_note(
        FakeLlm(),
        paper=paper,
        summary=None,
        snapshot=legacy_snapshot,
        segments=segments,
        pdf_bytes=None,
        direction_name="知识库与记忆系统",
        verified_direction_terms=["分层记忆管理"],
        all_direction_terms=["分层记忆管理"],
        allow_vision_refresh=False,
    )
    new_html = updated["local_note_html"]
    assert "一、一句话定位与核心痛点" in new_html
    assert "第一阶段 [P.2]" in new_html
    assert "原文定位证据" not in new_html
    assert "质检理由与模型版本" not in new_html
    assert "五、局限性与风险边界" not in new_html


def test_partial_render_preserves_exact_page_numbers_without_drift(llm):
    # Page 9 fails to render out of [8, 9, 10] -> only pages [8, 10] and their 2 images are passed.
    with patch(
        "app.services.paper_documents.page_image_pairs",
        return_value=[(8, "img-8"), (10, "img-10")],
    ):
        result = evaluate(llm, pdf_bytes=b"pdf", visual_pages=[8, 9, 10], max_pdf_pages=12)
    assert result["deliverable"] and result["decision"]["tier"] == "must_read"
    assert llm.inspect_paper_visuals.call_args.kwargs["pages"] == [8, 10]
    assert llm.inspect_paper_visuals.call_args.kwargs["images"] == ["img-8", "img-10"]

    # Followup overview passes only rendered pages [8, 10] so plan_visual_followup never drifts.
    llm.assess_paper_decision.return_value["tier"] = "daily_digest"
    llm.plan_visual_followup.return_value = {"action": "inspect_page", "page": 8, "reason": "ok"}
    with patch(
        "app.services.paper_documents.page_image_pairs",
        side_effect=[[(8, "thumb-8"), (10, "thumb-10")], [(8, "detail-8")]],
    ):
        followup_res = evaluate(
            llm, settings=single_v47(), pdf_bytes=b"pdf", visual_pages=[8, 9, 10], max_pdf_pages=12
        )
    assert followup_res["decision"]["tier"] == "must_read"
    assert llm.plan_visual_followup.call_args.kwargs["pages"] == [8, 10]
    assert llm.plan_visual_followup.call_args.kwargs["images"] == ["thumb-8", "thumb-10"]


def test_cell_loop_preserves_confirmed_cells_on_value_error_and_midloop_outage(llm, monkeypatch):
    from app.services import paper_decision, pdf_table_evidence

    monkeypatch.setattr(
        paper_decision, "corroborate_table_cells", pdf_table_evidence.corroborate_table_cells
    )
    pdf = _pdf(False)
    # Two cell targets on page 1: first confirms, second raises LlmUnavailableError.
    # Confirmed cell from the first call must be preserved instead of discarded!
    first_reply = {
        "sufficient": True,
        "reason": "已提取",
        "evidence": [
            {
                "source_id": "document-1",
                "page": 1,
                "locator": "Table 2",
                "observed": "Transformer base · BLEU / EN-DE = 27.3",
            }
        ],
    }
    llm.inspect_paper_visuals.side_effect = [first_reply, LlmUnavailableError("mid-loop outage")]
    items, reason, _ = paper_decision.inspect_visual_evidence(
        llm, make_paper(1, "Transformer"), pdf, [1]
    )
    assert len(items) == 1
    assert "27.3" in items[0].observed
    assert "已核对" in reason

    # First cell raises ValueError (malformed JSON), second cell confirms -> preserved!
    llm.inspect_paper_visuals.side_effect = [ValueError("bad json"), first_reply]
    items2, _, _ = paper_decision.inspect_visual_evidence(
        llm, make_paper(1, "Transformer"), pdf, [1]
    )
    assert len(items2) == 1
    assert "27.3" in items2[0].observed



