from datetime import UTC, datetime
from unittest.mock import Mock

from app.core.config import Settings
from app.db.models import MemberRecommendation, Paper
from app.services import zotero_notes


def test_notes_render_five_section_outline_and_reject_internal_artifacts(monkeypatch):
    source = "We use external memory. On 32 tasks this reduced retrieval time by 20%."
    paper = Paper(
        title="Memory <Toolkit>",
        source="arxiv",
        abstract=source,
        authors=["A. Author"],
        published_at=datetime(2026, 12, 2, tzinfo=UTC),
        url="https://arxiv.org/abs/2612.00001",
    )
    reason = "这篇论文与你的知识库方向相关。"
    artifacts = [
        "exact_match",
        "direct_match",
        "emotion threshold · Emotion threshold = 0.50",
        "EMMA (pma) · AAS(†) = 97.2",
        "来源 document-1 · 页码 6 · 位置 Figure 3 · 观察",
        "text_model: openbmb/minicpm5-2b:2b",
        "vision_model: openbmb/minicpm-v4.7:1b",
        "critic_model: openbmb/minicpm5-2b:2b",
        "policy_version: minicpm-decision-v1",
    ]
    rec = MemberRecommendation(reason=reason + "\n" + "\n".join(artifacts))
    snapshot = {
        "local_note_html": " ".join(artifacts),
        "decision": {
            "must_read_reason": reason,
            "core_method": "direct_match",
            "summary_zh": "论文提出外部记忆检索工具包。",
            "topic_fit": ["外部记忆"],
        },
    }
    context = zotero_notes.build_note_context(Mock(), paper, rec, snapshot)
    assert context["core_method"] == ""

    llm = Mock()
    llm.synthesize_deep_reading_note.return_value = {
        "one_liner": "针对检索耗时问题，提出外部记忆工具包以加速任务执行。",
        "problem_statement": "传统模型缺乏外部记忆机制，导致多任务检索效率偏低。",
        "method_breakdown": ["引入外部记忆索引模块，减少重复检索计算。"],
        "experimental_setup": "在 32 项任务上进行检索耗时对比评估。",
        "main_findings": ["在 32 项任务中，检索时间减少了 20%。"],
        "limitations": ["尚未验证超大规模语料场景下的存储开销。"],
        "direction_takeaways": ["可借鉴其外部记忆索引结构用于个人知识库。"],
    }
    monkeypatch.setattr(zotero_notes, "LlmService", Mock(return_value=llm))
    settings = Settings(_env_file=None, llm_provider="ollama")
    reading = zotero_notes.prepare_reading_note(context, settings)
    recommendation = zotero_notes.recommendation_note(rec, snapshot)

    assert reading.startswith("<h1>阅读笔记</h1>")
    assert "Memory &lt;Toolkit&gt;" in reading
    assert "一、一句话定位与核心痛点" in reading
    assert "二、方法框架拆解" in reading
    assert "三、实验设置与已核验核心结果" in reading
    assert "四、与你课题的结合点与可借鉴之处" in reading
    assert "五、局限性与风险边界" in reading
    assert "32 项任务中" in reading and "检索时间减少了 20%" in reading
    assert "待全文核对" not in reading
    assert "待核对" not in reading
    assert recommendation.count(reason) == 1
    assert all(text not in reading + recommendation for text in artifacts)


def test_prepare_reading_note_reuses_existing_deep_note_without_calling_llm(monkeypatch):
    paper = Paper(
        title="Reusable Deep Note Paper",
        source="arxiv",
        abstract="We propose a tree memory method.",
        authors=["Qixuan Sun"],
        published_at=datetime(2026, 12, 11, tzinfo=UTC),
        url="https://arxiv.org/abs/2612.14626",
    )
    snapshot = {
        "deep_note": {
            "one_liner": "提出多粒度树状记忆以保持长程对话的时间局部性。",
            "problem_statement": "扁平向量检索破坏了长程对话中的时间局部性。",
            "method_breakdown": ["构建多粒度层次树索引，按时间窗口聚合记忆节点。"],
            "experimental_setup": "在长程对话基准上与扁平检索基线对比。",
            "main_findings": ["显著提升跨会话时间推理一致性。"],
            "limitations": [],
            "direction_takeaways": ["可直接参考其时间局部性分层结构。"],
        },
        "table_comparisons": [
            {
                "page": 6,
                "locator": "Table 1",
                "metric": "F1",
                "ours_row": "TreeMem",
                "ours_value": "64.2",
                "baseline_row": "FlatRAG",
                "baseline_value": "58.1",
                "delta": "+6.1",
                "summary": "P.6 Table 1 · F1：TreeMem = 64.2 vs FlatRAG = 58.1（差值 +6.1）",
            }
        ],
        "decision": {
            "summary_zh": "论文提出多粒度树状记忆。",
            "core_method": "Multi-Granular Tree Memory",
            "must_read_reason": "直接契合对话代理长期记忆课题。",
            "topic_fit": ["长期记忆"],
        },
    }
    context = zotero_notes.build_note_context(Mock(), paper, None, snapshot)
    llm_cls = Mock()
    monkeypatch.setattr(zotero_notes, "LlmService", llm_cls)
    reading = zotero_notes.prepare_reading_note(
        context, Settings(_env_file=None, llm_provider="ollama")
    )
    assert llm_cls.call_count == 0
    assert "提出多粒度树状记忆以保持长程对话的时间局部性。" in reading
    assert "<table>" in reading and "TreeMem：64.2" in reading
    assert "五、局限性与风险边界" not in reading
    assert "待全文核对" not in reading


def test_prepare_reading_note_falls_back_cleanly_when_llm_fails(monkeypatch):
    paper = Paper(
        title="Project Spear",
        source="crossref",
        abstract="Project Spear builds a RAG digital memory assistant with access control.",
        authors=["Muhammed Suhail TS"],
        published_at=datetime(2026, 12, 2, tzinfo=UTC),
        url="https://doi.org/10.48175/ijarsct-40915",
    )
    snapshot = {
        "decision": {
            "summary_zh": "Project Spear 是一个基于 RAG 的数字记忆助手，带安全访问控制。",
            "core_method": "direct_match",
            "must_read_reason": "与大模型知识库与记忆系统方向直接相关。",
            "topic_fit": ["RAG", "数字记忆助手"],
        }
    }
    context = zotero_notes.build_note_context(Mock(), paper, None, snapshot)
    failing_llm = Mock()
    failing_llm.synthesize_deep_reading_note.side_effect = TimeoutError("ollama timeout")
    monkeypatch.setattr(zotero_notes, "LlmService", Mock(return_value=failing_llm))

    reading = zotero_notes.prepare_reading_note(
        context, Settings(_env_file=None, llm_provider="ollama")
    )
    assert "Project Spear 是一个基于 RAG 的数字记忆助手，带安全访问控制。" in reading
    assert "与大模型知识库与记忆系统方向直接相关。" in reading
    assert "direct_match" not in reading
    assert "待全文核对" not in reading
    assert "待核对" not in reading


def test_render_child_note_html_rejects_unsafe_meta_url_schemes():
    from app.services.zotero_client import render_child_note_html

    paper = Paper(
        title="Safe Link Study",
        source="arxiv",
        abstract="We test URL sanitization in child notes.",
        authors=["Alice"],
        published_at=datetime(2026, 5, 1, tzinfo=UTC),
        url="https://arxiv.org/abs/2605.00001",
    )
    html_bad, _ = render_child_note_html(
        paper,
        None,
        {},
        use_saved=False,
        include_meta=True,
        meta={
            "paper_url": "javascript:alert(1)",
            "code_url": "http://127.0.0.1/internal-repo",
        },
    )
    assert "javascript:" not in html_bad
    assert "127.0.0.1" not in html_bad
    assert "<a href=" not in html_bad

    html_good, _ = render_child_note_html(
        paper,
        None,
        {},
        use_saved=False,
        include_meta=True,
        meta={
            "paper_url": "https://arxiv.org/abs/2605.00001",
            "code_url": "https://github.com/example/repo",
        },
    )
    assert '<a href="https://arxiv.org/abs/2605.00001">' in html_good
    assert '<a href="https://github.com/example/repo">' in html_good
