from datetime import UTC, datetime
from unittest.mock import Mock

from app.core.config import Settings
from app.db.models import MemberRecommendation, Paper
from app.services import zotero_notes


def test_notes_render_the_requested_outline_and_reject_internal_artifacts(monkeypatch):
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
        "emotion threshold · Emotion threshold = 0.50",
        "EMMA (pma) · AAS(†) = 97.2",
        "来源 document-1 · 页码 6 · 位置 Figure 3 · 观察",
        "text_model: openbmb/minicpm5-2b:2b",
        "vision_model: openbmb/minicpm-v4.7:1b",
        "critic_model: openbmb/minicpm5-2b:2b",
        "policy_version: minicpm-decision-v1",
    ]
    rec = MemberRecommendation(reason=reason + "\n" + "\n".join(artifacts))
    snapshot = {"local_note_html": " ".join(artifacts), "decision": {"must_read_reason": reason}}
    context = zotero_notes.build_note_context(Mock(), paper, None, snapshot)
    llm = Mock()
    llm.draft_zotero_reading_fields.return_value = [
        {
            "field": "problem",
            "text": "研究外部记忆是否能提高检索效率。",
            "support": "We use external memory.",
        },
        {
            "field": "findings",
            "text": "在 32 项任务中，检索时间减少了 20%。",
            "support": "On 32 tasks this reduced retrieval time by 20%.",
        },
        {
            "field": "baselines",
            "text": "对比了 97.2 个基准。",
            "support": "We use external memory.",
        },
        {"field": "ablation", "text": "进行消融对照。", "support": "An imaginary setup."},
        {
            "field": "minimal_experiment",
            "text": "在自己的语料上测一次有无外部记忆的检索耗时。",
            "support": "We use external memory.",
        },
    ]
    monkeypatch.setattr(zotero_notes, "LlmService", Mock(return_value=llm))
    settings = Settings(_env_file=None, llm_provider="ollama")
    reading = zotero_notes.prepare_reading_note(context, settings)
    recommendation = zotero_notes.recommendation_note(rec, snapshot)
    assert all(f"<h2>{index}." in reading for index in range(10))
    assert "Memory &lt;Toolkit&gt;" in reading
    assert "阅读日期：</li>" in reading
    assert "待全文核对" in reading
    assert "在 32 项任务中，检索时间减少了 20%。" in reading
    assert "待验证想法" in reading
    assert "97.2" not in reading
    assert "进行消融对照" not in reading
    assert recommendation.count(reason) == 1
    assert all(text not in reading + recommendation for text in artifacts)
