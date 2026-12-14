"""Independent regression tests for numeric evidence, grounding, and decision model output logic."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.core.config import Settings
from app.schemas.llm import EvidenceItem, PaperDecision
from app.services.claim_grounding import (
    find_numeric_binding_issues,
    find_unsupported_assertions,
    sanitize_numeric_sentences,
    strip_unsupported_assertions,
    ungrounded_numbers,
)
from app.services.llm_service import LlmService
from app.services.paper_decision import (
    _deterministic_text_critic,
    _sanitize_deep_note,
    _strip_invalid_page_refs,
    evaluate_paper_decision,
    inspect_visual_evidence,
)
from app.services.pdf_table_evidence import (
    Cell,
    bind_cell,
    caption_table_label,
    corroborate_table_cells,
    format_table_comparisons,
    matches_table_target,
    page_table_crops,
    salient_table_cell_targets,
)
from app.services.text_grounding import (
    find_shared_overlap_concepts,
    is_term_grounded_in_paper,
    verify_grounded_hits,
)
from tests.test_member_portal import make_paper, make_profile
from tests.test_pdf_table_evidence import _pdf
from tests.test_text_grounding import EVACUATION_ABSTRACT, PREF_SCENE_ABSTRACT, PREF_SCENE_TITLE


def _make_pdf(commands: bytes, *, width: int = 560, height: int = 320) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    key = NameObject
    page[key("/Resources")] = DictionaryObject(
        {
            key("/Font"): DictionaryObject(
                {
                    key("/F1"): DictionaryObject(
                        {
                            key("/Type"): key("/Font"),
                            key("/Subtype"): key("/Type1"),
                            key("/BaseFont"): key("/Helvetica"),
                        }
                    )
                }
            )
        }
    )
    content = DecodedStreamObject()
    content.set_data(commands)
    page.replace_contents(content)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


# ---------------------------------------------------------------------------
# 1. claim_grounding.py regressions
# ---------------------------------------------------------------------------


def test_thousands_separated_numbers_boundary_and_equivalence() -> None:
    # "200" inside "1,200" must NOT ground hallucinated "200%" or "200".
    assert ungrounded_numbers("性能提升200%", "We evaluate on 1,200 samples.") == ["200%"]
    assert ungrounded_numbers("评测200个样本", "We evaluate on 1,200 samples.") == ["200"]
    assert ungrounded_numbers("指标达到234.5", "Total cost is 1,234.5 dollars.") == ["234.5"]

    # Comma-formatted and plain forms of the same number must match in both directions.
    assert ungrounded_numbers("在1200个样本上评估", "We evaluate on 1,200 samples.") == []
    assert ungrounded_numbers("在1,200个样本上评估", "We evaluate on 1200 samples.") == []
    assert ungrounded_numbers("开销为1234.5", "Total cost is 1,234.5 dollars.") == []


def test_numeric_checks_handle_final_periods_and_require_evidence_for_quote_labels() -> None:
    source = "The score was 92.6. The total was 1,200."
    assert not ungrounded_numbers("得分92.6，共1200次。", source)
    assert ungrounded_numbers("得分92.63.", source) == ["92.63"]
    assert find_numeric_binding_issues("摘要原文摘录：准确率99.9%。", source)
    assert not find_numeric_binding_issues("原文定量结果：The score was 92.6.", source)


def test_sanitize_numeric_sentences_empty_source_preserves_text() -> None:
    # Empty title + abstract previously produced norm_source="." and dropped numeric sentences.
    assert (
        sanitize_numeric_sentences("准确率达到92.6%。", title="", abstract="")
        == "准确率达到92.6%。"
    )


def test_multiline_corpus_and_abbreviations_do_not_bleed_across_sentences() -> None:
    # Title containing "Error" without period must not glue onto abstract sentence 1.
    corpus = "Reducing Error in LLM Reasoning\nOur method achieves 92.6% accuracy."
    assert find_numeric_binding_issues("该方法准确率达到92.6%。", corpus) == []

    # Abbreviation "vs." must not split a single sentence in half for "分别" pairing.
    vs_source = "Our model achieves 90.0% vs. 77.0% baseline on the benchmark."
    assert find_numeric_binding_issues("模型与基线分别达到90.0%和77.0%。", vs_source) == []


def test_local_negative_metric_window_and_wider_degrade_window() -> None:
    # Positive metric in a sentence that also mentions "hallucination"/"error" elsewhere must pass.
    mixed = "Our method improves accuracy to 92.6% while avoiding hallucination and error."
    assert find_numeric_binding_issues("该方法将准确率提升至92.6%。", mixed) == []

    # Closer positive verb ("improves") overrides an earlier "reducing" clause.
    clause = "By reducing timeouts, our method improves accuracy to 92.6%."
    assert find_numeric_binding_issues("该方法将准确率提升至92.6%。", clause) == []

    # Real EVACUATION_ABSTRACT has 41 chars between "degrades" and "67.1%": must catch flip.
    degrade_issues = find_numeric_binding_issues(
        "在零样本火情偏移下，策略性能提升至67.1%。", EVACUATION_ABSTRACT
    )
    assert any("性能下降" in msg for msg in degrade_issues)


def test_respectively_bindings_allow_shared_numeric_value_across_metrics() -> None:
    source = (
        "On dataset A, precision and recall are 80.0% and 75.0%, respectively. "
        "On dataset B, recall and precision are 80.0% and 90.0%, respectively."
    )
    assert find_numeric_binding_issues("数据集A精确率为80.0%，数据集B召回率为80.0%。", source) == []
    # Binding 80.0% to an unrelated metric family ("准确率" -> accuracy) is still caught.
    bad = find_numeric_binding_issues("数据集A准确率为80.0%。", source)
    assert bad


def test_strip_unsupported_assertions_aligns_with_find_unsupported_assertions() -> None:
    source_abs = "We evaluate a memory retrieval mechanism on long dialogues."
    raw = "该方法在记忆机制方面取得了重要突破，进行了有益探索，产生了深远影响。"
    assert find_unsupported_assertions(raw, title="Mem", abstract=source_abs)
    cleaned = strip_unsupported_assertions(raw, title="Mem", abstract=source_abs)
    assert find_unsupported_assertions(cleaned, title="Mem", abstract=source_abs) == []


# ---------------------------------------------------------------------------
# 2. text_grounding.py regressions
# ---------------------------------------------------------------------------


def test_verify_grounded_hits_enforces_ascii_word_boundaries_and_prefers_longest_match() -> None:
    title = "RAG and RL for AI Agents"
    abstract = "We combine RAG with RL to build AI agents."
    # Substrings "rag" in "storage", "rl" in "world model", "ai" in "training" must NOT match.
    verified, _ = verify_grounded_hits(
        ["storage", "world model", "training"],
        ["RAG", "RL", "AI"],
        title,
        abstract,
    )
    assert verified == []

    # Longest matching CJK direction term must win over a shorter prefix/substring term.
    verified_cjk, _ = verify_grounded_hits(
        ["分层记忆管理"],
        ["记忆", "分层记忆"],
        "Hierarchical Memory Systems",
        "We design a hierarchical memory framework for agents.",
    )
    assert verified_cjk == ["分层记忆"]


def test_plural_uppercase_acronyms_and_cjk_mixed_acronym_case_sensitivity() -> None:
    assert is_term_grounded_in_paper(
        "VLM",
        "End-Edge-Cloud Split Computing for VLMs",
        "We study collaborative VLMs across devices.",
    )
    # Mixed CJK+uppercase acronym "多模态MAP" must not match lowercase English "map".
    assert not is_term_grounded_in_paper(
        "多模态MAP",
        "Multimodal Feature Map",
        "We compute a multimodal feature map for each frame.",
    )
    assert is_term_grounded_in_paper(
        "多模态MAP",
        "Multimodal Detection",
        "We evaluate multimodal MAP on the detection benchmark.",
    )


def test_find_shared_overlap_concepts_requires_direction_context_presence() -> None:
    overlaps = find_shared_overlap_concepts(
        "Equivariant Graph Transformers for Predicting Molecular Properties",
        "We predict molecular properties across QM9.",
        "计算机视觉 图像分割",
        term_aliases={"分子性质预测": ["molecular property prediction"]},
    )
    assert overlaps == []


# ---------------------------------------------------------------------------
# 3. pdf_table_evidence.py regressions
# ---------------------------------------------------------------------------


def test_roman_numeral_table_v_and_xi_captions_are_detected() -> None:
    assert caption_table_label("TABLE V") == "V"
    assert caption_table_label("Table V: Ablation study") == "V"
    assert caption_table_label("TABLE XI") == "XI"
    assert caption_table_label("Table XIV. Extended results") == "XIV"
    assert caption_table_label("TABLE IIII") is None
    assert caption_table_label("Table In this paper") is None

    roman_v_pdf = _make_pdf(
        b"BT /F1 10 Tf "
        b"1 0 0 1 200 260 Tm (TABLE V) Tj "
        b"1 0 0 1 60 230 Tm (Method) Tj 1 0 0 1 220 230 Tm (Acc) Tj "
        b"1 0 0 1 60 210 Tm (Baseline) Tj 1 0 0 1 220 210 Tm (74.5) Tj "
        b"1 0 0 1 60 190 Tm (Ours) Tj 1 0 0 1 220 190 Tm (88.2) Tj ET"
    )
    crops = page_table_crops(roman_v_pdf, 1)
    assert [label for label, _ in crops] == ["V"]
    item = EvidenceItem(
        source_id="document-1", page=1, locator="Table V", observed="Ours · Acc = 88.2"
    )
    assert [r.observed for r in corroborate_table_cells(roman_v_pdf, [item])] == [
        "Ours · Acc = 88.2"
    ]


def test_two_column_same_band_table_captions_both_detected() -> None:
    two_col_pdf = _make_pdf(
        b"BT /F1 10 Tf "
        b"1 0 0 1 20 260 Tm (Table 1: Left results) Tj "
        b"1 0 0 1 300 260 Tm (Table 2: Right results) Tj "
        b"1 0 0 1 20 232 Tm (Method) Tj 1 0 0 1 160 232 Tm (F1) Tj "
        b"1 0 0 1 300 232 Tm (Method) Tj 1 0 0 1 440 232 Tm (Acc) Tj "
        b"1 0 0 1 20 212 Tm (Ours) Tj 1 0 0 1 160 212 Tm (81.4) Tj "
        b"1 0 0 1 300 212 Tm (Ours) Tj 1 0 0 1 440 212 Tm (92.7) Tj ET"
    )
    crops = page_table_crops(two_col_pdf, 1)
    assert [label for label, _ in crops] == ["1", "2"]
    items = [
        EvidenceItem(
            source_id="document-1", page=1, locator="Table 1", observed="Ours · F1 = 81.4"
        ),
        EvidenceItem(
            source_id="document-1", page=1, locator="Table 2", observed="Ours · Acc = 92.7"
        ),
    ]
    corroborated = corroborate_table_cells(two_col_pdf, items)
    assert [r.observed for r in corroborated] == ["Ours · F1 = 81.4", "Ours · Acc = 92.7"]


def test_hyphenated_proposed_method_matches_ours_in_comparisons_and_salient_targets() -> None:
    title = "G-Memory: Tracing Hierarchical Memory for Multi-Agent Systems"
    abstract = "We propose G-Memory, a hierarchical memory architecture for multi-agent teams."
    items = [
        EvidenceItem(
            source_id="document-1", page=4, locator="Table 1", observed="G-Memory · Acc = 84.5"
        ),
        EvidenceItem(
            source_id="document-1", page=4, locator="Table 1", observed="Baseline · Acc = 71.0"
        ),
    ]
    comps = format_table_comparisons(items, paper_title=title, paper_abstract=abstract)
    assert len(comps) == 1
    assert comps[0]["ours_row"] == "G-Memory"
    assert comps[0]["baseline_row"] == "Baseline"
    assert comps[0]["delta"] == "+13.5"

    pdf_bytes = _make_pdf(
        b"BT /F1 10 Tf "
        b"1 0 0 1 40 260 Tm (Table 1: Main comparison) Tj "
        b"1 0 0 1 60 230 Tm (Method) Tj 1 0 0 1 220 230 Tm (Acc) Tj "
        b"1 0 0 1 60 210 Tm (Baseline) Tj 1 0 0 1 220 210 Tm (71.0) Tj "
        b"1 0 0 1 60 190 Tm (G-Memory) Tj 1 0 0 1 220 190 Tm (84.5) Tj ET"
    )
    targets = salient_table_cell_targets(
        pdf_bytes, 1, paper_title=title, paper_abstract=abstract, max_targets=2, pair_baseline=True
    )
    assert [target[1] for _, target in targets] == ["G-Memory", "Baseline"]


def test_format_table_comparisons_decimal_precision_units_and_ablation_priority() -> None:
    # 0-1 scale decimals must not collapse to "+0.0" / "-0.0".
    small_pos = format_table_comparisons(
        [
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Ours · AUC = 0.86"
            ),
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Base · AUC = 0.84"
            ),
        ]
    )
    assert small_pos[0]["delta"] == "+0.02"

    small_neg = format_table_comparisons(
        [
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Ours · AUC = 0.84"
            ),
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Base · AUC = 0.86"
            ),
        ]
    )
    assert small_neg[0]["delta"] == "-0.02"

    # Float artifact: 1.2 - 0.2 == 0.9999999999999999 must render as "+1", not "+1.0".
    exact_int = format_table_comparisons(
        [
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Ours · Score = 1.2"
            ),
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Base · Score = 0.2"
            ),
        ]
    )
    assert exact_int[0]["delta"] == "+1"

    # Incompatible units (ms vs s) must never subtract raw magnitudes.
    unit_mismatch = format_table_comparisons(
        [
            EvidenceItem(
                source_id="document-1",
                page=2,
                locator="Table 1",
                observed="Ours · Latency = 800 ms",
            ),
            EvidenceItem(
                source_id="document-1", page=2, locator="Table 1", observed="Base · Latency = 1.2 s"
            ),
        ]
    )
    assert unit_mismatch[0]["delta"] == ""
    assert "差值" not in unit_mismatch[0]["summary"]

    # Prefer external baseline over Ours' own ablation row when both exist.
    ablation_vs_base = format_table_comparisons(
        [
            EvidenceItem(
                source_id="document-1", page=3, locator="Table 2", observed="Ours · F1 = 88.0"
            ),
            EvidenceItem(
                source_id="document-1",
                page=3,
                locator="Table 2",
                observed="Ours w/o Gate · F1 = 84.0",
            ),
            EvidenceItem(
                source_id="document-1", page=3, locator="Table 2", observed="ReAct · F1 = 75.0"
            ),
        ]
    )
    assert ablation_vs_base[0]["baseline_row"] == "ReAct"
    assert ablation_vs_base[0]["delta"] == "+13"


def test_bind_cell_normalizes_unicode_times_fullwidth_and_three_part_metrics() -> None:
    rows = [
        [Cell("Table 1: Speed and accuracy", 10, 260, 250, 262)],
        [
            Cell("Method", 10, 70, 220, 232),
            Cell("Speedup", 120, 180, 220, 232),
            Cell("Acc", 210, 250, 220, 232),
        ],
        [
            Cell("Ours", 10, 50, 200, 212),
            Cell("2.5×", 130, 170, 200, 212),
            Cell("92.6%", 210, 250, 200, 212),
        ],
    ]
    # ASCII "x" matches Unicode "×", and extra space after "=" is tolerated.
    item_x = EvidenceItem(
        source_id="document-1", page=1, locator="Table 1", observed="Ours · Speedup =  2.5x"
    )
    assert bind_cell(item_x, rows) == "Ours · Speedup = 2.5x"

    # Fullwidth percent "％" normalizes via NFKC.
    item_pct = EvidenceItem(
        source_id="document-1", page=1, locator="Table 1", observed="Ours · Acc = 92.6％"
    )
    assert bind_cell(item_pct, rows) == "Ours · Acc = 92.6%"

    # 3-part slash-separated metric matches focus containing all parts.
    item_3part = EvidenceItem(
        source_id="document-1", page=1, locator="Table 1", observed="Ours · MMLU / Acc / F1 = 80.5"
    )
    assert matches_table_target(item_3part, "1", "Table 1, Ours, MMLU / Acc / F1") is True


# ---------------------------------------------------------------------------
# 4. paper_decision.py regressions
# ---------------------------------------------------------------------------


def test_deterministic_critic_does_not_bleed_across_key_results_items() -> None:
    decision = PaperDecision(
        tier="daily_digest",
        raw_relevance=85,
        summary_zh="在756个CUPID实例上，场景引导检索取得60.24%的精确率和56.78%的F1，跨上下文不匹配率为3.97%。",
        core_method="四维度上下文偏好适用性框架",
        key_results=[
            "精确率与F1分别达到60.24%和56.78%",
            "在756个实例上跨上下文不匹配率为3.97%",
        ],
        must_read_reason="在756个实例上评估偏好检索效果。",
        topic_fit=[],
        evidence=[],
        critic_passed=False,
        critic_reason="",
    )
    issues = _deterministic_text_critic(
        decision,
        title=PREF_SCENE_TITLE,
        abstract=PREF_SCENE_ABSTRACT,
        direction_terms=[],
        verified_observations=[],
    )
    assert issues == []


def test_evaluate_paper_decision_filters_bad_key_results_without_confirmed_directions() -> None:
    paper = make_paper(1, "Event cameras")
    paper.abstract = "Method A uses event cameras and achieves 82.5% accuracy."
    llm = Mock(spec=LlmService)
    llm.last_call_metadata = {}
    llm.model_in_use.side_effect = lambda *, vision=False: "vision" if vision else "text"
    llm.assess_paper_decision.return_value = {
        "tier": "daily_digest",
        "raw_relevance": 82,
        "summary_zh": "方法A利用事件相机实现了82.5%的准确率。",
        "core_method": "事件相机重建",
        "key_results": ["幻觉准确率达到99.9%", "事件相机准确率达到82.5%"],
        "must_read_reason": "",
        "topic_fit": ["Event cameras"],
        "evidence": [
            {
                "source_id": "abstract",
                "page": None,
                "locator": "Abstract",
                "observed": "achieves 82.5% accuracy",
            }
        ],
    }
    llm.critic_paper_decision.return_value = {"critic_passed": True, "critic_reason": "通过"}

    result = evaluate_paper_decision(
        llm,
        paper=paper,
        profile=make_profile(1, "group"),
        raw_relevance=82,
        summary_zh="方法A利用事件相机实现了82.5%的准确率。",
        core_method="事件相机重建",
        key_results=["事件相机准确率达到82.5%"],
        reason="与事件相机相关。",
        profile_version="v1",
        settings=Settings(_env_file=None, llm_provider="ollama"),
        confirmed_directions=None,
    )
    assert result["deliverable"] is True
    assert result["decision"]["key_results"] == ["事件相机准确率达到82.5%"]


def test_inspect_visual_evidence_dedupes_and_followup_avoids_duplicate_paired_results() -> None:
    pdf_bytes = _pdf(False)
    paper = make_paper(2, "Transformer")
    paper.abstract = "We evaluate Transformer base and Transformer big on translation."
    llm = Mock(spec=LlmService)
    llm.last_call_metadata = {}
    llm.model_in_use.side_effect = lambda *, vision=False: "openbmb/minicpm-v4.7:1b"
    # Simulate VLM returning the exact same cell on every single-cell crop call.
    llm.inspect_paper_visuals.return_value = {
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
    confirmed, _, _ = inspect_visual_evidence(llm, paper, pdf_bytes, [1])
    assert len(confirmed) == 1

    # Verify followup_enabled paired comparisons do not re-append raw paired cell strings,
    # and >16 visual items / >8 results never crash PaperDecision validation.
    tag = "openbmb/minicpm-v4.7:1b"
    settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        minicpm_text_model=tag,
        minicpm_vision_model=tag,
        ollama_base_url="http://127.0.0.1:11434",
    )
    paired_items = [
        EvidenceItem(
            source_id="document-1", page=1, locator="Table 1", observed="Ours · Acc = 91.6"
        ),
        EvidenceItem(
            source_id="document-1", page=1, locator="Table 1", observed="Base · Acc = 78.2"
        ),
        *[
            EvidenceItem(
                source_id="document-1",
                page=1,
                locator="Table 1",
                observed=f"Model{i} · F1 = {70 + i}.0",
            )
            for i in range(18)
        ],
    ]
    llm.assess_paper_decision.return_value = {
        "tier": "daily_digest",
        "raw_relevance": 90,
        "summary_zh": "Transformer 翻译实验评估。",
        "core_method": "Transformer",
        "key_results": [],
        "must_read_reason": "",
        "topic_fit": ["Transformer"],
        "evidence": [
            {
                "source_id": "abstract",
                "page": None,
                "locator": "Abstract",
                "observed": "We evaluate Transformer base and Transformer big on translation.",
            }
        ],
    }
    llm.critic_grounded_evidence.return_value = {"critic_passed": True, "critic_reason": "通过"}
    with (
        patch(
            "app.services.paper_decision.inspect_with_followup",
            return_value=(paired_items, "已核对表格行、列与数值", tag),
        ),
        patch(
            "app.services.paper_documents.visible_page_text",
            return_value={1: "Table 1\nOurs 91.6\nBase 78.2"},
        ),
    ):
        res = evaluate_paper_decision(
            llm,
            paper=paper,
            profile=make_profile(1, "group"),
            raw_relevance=90,
            summary_zh="Transformer 翻译实验评估。",
            core_method="Transformer",
            key_results=[],
            reason="翻译实验。",
            profile_version="v1",
            settings=settings,
            pdf_bytes=pdf_bytes,
            visual_pages=[1],
            max_pdf_pages=1,
        )
    assert res["deliverable"] is True
    assert res["decision"]["tier"] == "must_read"
    assert len(res["decision"]["evidence"]) <= 16
    assert len(res["decision"]["key_results"]) <= 8
    # Paired raw strings must NOT be duplicated alongside the comparison summary.
    assert any("Ours = 91.6 vs Base = 78.2" in kr for kr in res["decision"]["key_results"])
    assert "Ours · Acc = 91.6" not in res["decision"]["key_results"]
    assert "Base · Acc = 78.2" not in res["decision"]["key_results"]


def test_requested_table_prioritizes_caption_page_over_earlier_prose_mentions() -> None:
    paper = make_paper(3, "Memory Benchmark")
    paper.abstract = "We evaluate our memory system across benchmarks."
    llm = Mock(spec=LlmService)
    llm.last_call_metadata = {}
    llm.model_in_use.side_effect = lambda *, vision=False: "vision" if vision else "text"
    llm.assess_paper_decision.return_value = {
        "tier": "must_read",
        "raw_relevance": 90,
        "summary_zh": "论文评估了记忆系统在不同基准上的表现。",
        "core_method": "记忆系统",
        "key_results": ["在基准上评估记忆系统"],
        "must_read_reason": "提供详细实验对比。",
        "topic_fit": ["Memory Benchmark"],
        "evidence": [
            {
                "source_id": "abstract",
                "page": None,
                "locator": "Abstract",
                "observed": "We evaluate our memory system across benchmarks.",
            }
        ],
    }
    llm.critic_paper_decision.return_value = {"critic_passed": True, "critic_reason": "通过"}

    fake_doc = SimpleNamespace(
        id=99,
        coverage={"pages": 8, "visual_pages": [1]},
        segments=[
            {"page": 2, "text": "As summarized in Table 1, our method improves speed."},
            {"page": 3, "text": "We discuss Table 1 setup in Section 3."},
            {"page": 4, "text": "Further analysis of Table 1 is provided below."},
            {"page": 6, "text": "Table 1: Main benchmark comparison\nMethod Acc\nOurs 91.0"},
        ],
    )
    inspected_pages: list[int] = []

    def fake_inspect(_llm, _paper, _pdf, pages, **_kwargs):
        inspected_pages.extend(pages)
        return (
            [
                EvidenceItem(
                    source_id="document-1", page=6, locator="Table 1", observed="Ours · Acc = 91.0"
                )
            ],
            "已核对表格行、列与数值",
            "vision",
        )

    with patch("app.services.paper_decision.inspect_visual_evidence", side_effect=fake_inspect):
        res = evaluate_paper_decision(
            llm,
            paper=paper,
            profile=make_profile(1, "group"),
            raw_relevance=90,
            summary_zh="论文评估了记忆系统在不同基准上的表现。",
            core_method="记忆系统",
            key_results=["在基准上评估记忆系统"],
            reason="详细实验对比。",
            profile_version="v1",
            settings=Settings(_env_file=None, llm_provider="ollama"),
            load_pdf=lambda: (fake_doc, b"%PDF-1.4"),
            requested_table="1",
        )
    # Page 6 (actual caption) MUST come first, not dropped behind prose mentions on pages 2, 3, 4!
    assert inspected_pages[0] == 6
    assert res["deliverable"] is True


def test_sanitize_deep_note_strips_extended_page_refs_and_empty_after_strip() -> None:
    cleaned_refs = _strip_invalid_page_refs(
        "见 [P.3]、[p.99]、[P. 12]、[P.2-P.99] 与第 99-105 页以及第 4 页。", page_count=8
    )
    assert "[P.3]" in cleaned_refs
    assert "第 4 页" in cleaned_refs
    assert "99" not in cleaned_refs
    assert "12" not in cleaned_refs
    assert "105" not in cleaned_refs

    # A line whose only CJK content was unsupported puffery must become empty instead of "。".
    note = _sanitize_deep_note(
        {
            "one_liner": "本文提出一种记忆检索方法以降低多轮对话延迟。",
            "problem_statement": "取得了重大突破，产生了深远影响 [p.99]。",
            "method_breakdown": ["第一阶段 [P.2]：基于历史上下文筛选相关记忆。"],
            "experimental_setup": "",
            "main_findings": [],
            "limitations": [],
            "direction_takeaways": [],
        },
        title="Memory Retrieval",
        full_corpus="We propose a memory retrieval method for multi-turn dialogue.",
        direction_terms=[],
        term_aliases=None,
        figure_captions=[],
        page_count=6,
    )
    assert note is not None
    assert note["problem_statement"] == ""
    assert note["one_liner"]
