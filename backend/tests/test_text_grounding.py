"""Regression tests for text grounding, two-step paper analysis, and anti-hallucination gates."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, Mock, patch

from app.core.config import Settings
from app.schemas.llm import DirectionContext, MemberContext
from app.services.llm_service import LlmService
from app.services.paper_decision import evaluate_paper_decision
from app.services.sources.base import PaperCandidate
from tests.test_member_portal import make_paper, make_profile

USER_DIRECTION_NAME = "面向大模型的知识库与记忆系统构建"
USER_DIRECTION_KEYWORDS = [
    "轻量级记忆",
    "记忆增强生成",
    "分层记忆管理",
    "遗忘机制",
    "长上下文对话Agent",
    "memory-augmented generation",
    "lightweight memory",
    "hierarchical memory",
    "agent memory",
    "decay-driven forgetting",
]
USER_DIRECTION_METHODS = [
    "对比不同检索策略（Naive RAG vs 构造后检索）的效果",
    "构建分层记忆框架以支持长期交互与动态细节加载",
]

# Real abstract from recommendation id=12 (0.2.41 scan).
RAG_TUTOR_TITLE = (
    "Retrieval-Augmented Generation Tutor for MOOCs: Comparative Evaluation of LLM Architectures"
)
RAG_TUTOR_ABSTRACT = (
    "The use of Large Language Models (LLMs) for Massive Open Online Courses (MOOCs) presents "
    "new opportunities to facilitate context-aware support. In this context, LLMs have two main "
    "limitations: (1) the inability to provide answers relevant to the context of the student "
    "and (2) the risk of providing inaccurate answers. Retrieval-Augmented Generation (RAG) has "
    "been designed to overcome these limitations by combining the retrieval of curated "
    "information with the language processing capabilities of LLMs. However, there is little "
    "evidence on how the choice of deployment architecture and LLM affects the latency, answer "
    "quality, cost and student perception of RAG tutors. This paper presents the design, "
    "multi-LLM evaluation and student perception of RAG-Tutor, a RAG architecture built to serve "
    "as a chatbot for MOOCs. RAG-Tutor was evaluated in an Introduction to Operating Systems "
    "MOOC across three deployment architectures and seven LLMs, using a benchmark of 196 "
    "expert-validated questions. An exploratory study with 30 students examined self-reported "
    "perceptions of satisfaction, trust and explainability. RAG-Tutor demonstrates the "
    "feasibility of RAG systems by showing that: (1) RAG approaches outperform stand-alone "
    "LLMs; (2) not all architectures provide real-time interactions and high-quality answers; "
    "and (3) the choice of LLM has an impact on student perceptions."
)

# Real abstract from recommendation id=10.
EVACUATION_TITLE = (
    "LLM-Guided Multi-Agent Evacuation Coordination via Episodic Memory and Cognitive Task Analysis"
)
EVACUATION_ABSTRACT = (
    "We demonstrate an LLM-guided multi-agent platform for coordinating evacuations during "
    "wildfires. A lightweight Commander agent observes traffic congestion and wildfire spread in "
    "a simulated environment and issues high-level routing decisions that mimic emergency "
    "management actions. User agents receive these decisions, locally observe nearby behavior, "
    "and choose how to evacuate. We design the Commander to be safe, interpretable, and intended "
    "to transfer across settings (number of agents, geographies, wildfire scenarios). On a "
    "synthetic city benchmark with 150 user agents, our reinforcement learning policy achieves "
    "strong in-distribution performance (92.6% evacuation rate) but degrades under a zero-shot "
    "fire shift to 67.1%. The LLM Commander improves the zero-shot evacuation rate to 74.2% "
    "without memory, and up to 82.5% with episodic memory, mainly by reducing agent timeouts. "
    "We also introduce a cognitive task analysis perspective that makes the Commander decision "
    "making process fully auditable by humans. Our interactive demo illustrates these results "
    "and supports debugging, ablations, and future learning for both AI systems and human "
    "operators."
)

# Real abstract from recommendation id=6 (unrelated pediatric clinical paper).
PARACETAMOL_TITLE = (
    "Comparative performance and safety of three large language models in pediatric paracetamol "
    "poisoning management"
)
PARACETAMOL_ABSTRACT = (
    "Paracetamol overdose is a common reason for pediatric poisoning consultations and emergency "
    "department visits. Large language models (LLMs) are increasingly being explored for clinical "
    "decision support, but evidence on pediatric poisoning is scarce. We compared the performance "
    "and safety of three contemporary LLMs for managing pediatric paracetamol poisoning using "
    "guideline-based simulated scenarios. Claude Sonnet 4.6 showed the highest guideline-based "
    "accuracy, key-action performance, and overall quality, with no critical safety errors."
)


def _make_member() -> MemberContext:
    return MemberContext(
        member_profile_id=1,
        open_id="local_scholar",
        research_direction="",
        keywords=["PKB", "Memory"],
        directions=[
            DirectionContext(
                direction_id=1,
                version_id=2,
                version_no=2,
                name=USER_DIRECTION_NAME,
                keywords=USER_DIRECTION_KEYWORDS,
                methods=USER_DIRECTION_METHODS,
                matching_summary="研究大语言模型知识库与记忆系统构建。",
                excluded_topics=[],
            )
        ],
    )


def _ollama_service() -> LlmService:
    settings = Settings(_env_file=None, llm_provider="ollama", single_user_mode=True)
    with patch("app.services.llm_service.build_llm_semaphore", return_value=MagicMock()):
        return LlmService(settings, request_guard=Mock())


def test_step1_paper_summary_never_sees_user_profile_and_rejects_hallucinated_rag_tutor_hits() -> (
    None
):
    """id=12 regression: Step 1 summary must be profile-blind; ungrounded terms must be dropped."""
    service = _ollama_service()
    member = _make_member()
    paper = PaperCandidate(
        source="crossref",
        external_id="10.1000/rag-tutor",
        title=RAG_TUTOR_TITLE,
        authors=["Author A"],
        abstract=RAG_TUTOR_ABSTRACT,
        url="https://example.org/rag-tutor",
    )
    prompts: list[str] = []

    def fake_json_completion(system: str, prompt: str, **_kwargs: object) -> dict[str, object]:
        prompts.append(prompt)
        payload = json.loads(prompt)
        if "reader_profile" not in payload:
            # Step 1: paper-only summary
            return {
                "summary_zh": (
                    "论文提出面向 MOOC 的 RAG-Tutor 聊天机器人架构，"
                    "在操作系统课程的 196 道题上对比了三种部署架构与七个 LLM，"
                    "并通过 30 名学生评估满意度、信任与可解释性。"
                ),
                "method": "RAG-Tutor 多部署架构与多模型检索增强生成评估",
                "contributions": ["在 196 道专家验证问题上对比三种部署架构和七个 LLM"],
                "limitations": "",
                "keywords": ["RAG", "MOOC", "LLM"],
            }
        # Step 2: simulate 2B model hallucinating all 5 direction terms with bogus quotes
        return {
            "score": 85,
            "reason": (
                "论文提出 RAG-Tutor 架构，涉及轻量级记忆管理、分层记忆组织、"
                "长上下文对话Agent设计及遗忘机制研究。"
            ),
            "matched_keywords": ["轻量级记忆", "遗忘机制"],
            "directions": {
                USER_DIRECTION_NAME: {
                    "score": 85,
                    "reason": (
                        "论文提出 RAG-Tutor 架构，探索了轻量级记忆管理、分层记忆组织、"
                        "长上下文对话Agent设计及遗忘机制研究。"
                    ),
                    "grounded_hits": [
                        {"term": "轻量级记忆", "quote": "RAG-Tutor was evaluated"},
                        {"term": "分层记忆管理", "quote": "three deployment architectures"},
                        {"term": "遗忘机制", "quote": "196 expert-validated questions"},
                        {"term": "长上下文对话Agent", "quote": "chatbot for MOOCs"},
                        {"term": "记忆增强生成", "quote": "Retrieval-Augmented Generation (RAG)"},
                    ],
                }
            },
        }

    with patch.object(service, "_json_completion", side_effect=fake_json_completion):
        parsed = service.analyze_paper(paper, [member])

    # Must execute two separate calls: first call MUST NOT contain reader_profile or profile terms.
    assert len(prompts) >= 2
    assert "reader_profile" not in prompts[0]
    assert "轻量级记忆" not in prompts[0]
    assert "遗忘机制" not in prompts[0]
    assert "分层记忆管理" not in prompts[0]

    # None of the 5 memory-specific terms exist in RAG-Tutor's abstract -> all must be dropped.
    hit = parsed.matches[0].direction_hits[0]
    assert hit.hit_concepts == []
    # Score must be capped strictly below must_read threshold (80) when 0 core terms are grounded.
    assert hit.score < 80
    assert parsed.matches[0].score < 80
    # Reason must not retain hallucinated direction terms.
    for bogus in ("轻量级记忆", "分层记忆", "遗忘机制", "长上下文对话", "记忆增强生成"):
        assert bogus not in hit.reason
        assert bogus not in parsed.summary_zh


def test_evacuation_paper_rejects_title_echo_summary_and_lightweight_commander_misattribution() -> (
    None
):
    """id=10 regression: title echo triggers fallback; lightweight Commander != 轻量级记忆."""
    service = _ollama_service()
    member = _make_member()
    paper = PaperCandidate(
        source="arxiv",
        external_id="2612.06777v1",
        title=EVACUATION_TITLE,
        authors=["Author B"],
        abstract=EVACUATION_ABSTRACT,
        url="https://arxiv.org/abs/2612.06777v1",
    )

    def fake_json_completion(system: str, prompt: str, **_kwargs: object) -> dict[str, object]:
        payload = json.loads(prompt)
        if "reader_profile" not in payload:
            # Simulate 2B model echoing the English title as summary_zh.
            return {
                "summary_zh": EVACUATION_TITLE,
                "method": "LLM Commander with episodic memory and cognitive task analysis",
                "contributions": [],
                "limitations": "",
                "keywords": ["episodic memory"],
            }
        return {
            "score": 85,
            "reason": (
                "论文提出LLM Commander作为轻量级记忆系统，还涉及分层记忆管理和遗忘机制的设计。"
            ),
            "matched_keywords": ["轻量级记忆", "agent memory"],
            "directions": {
                USER_DIRECTION_NAME: {
                    "score": 85,
                    "reason": (
                        "论文提出LLM Commander作为轻量级记忆系统，包含 episodic memory 模块，"
                        "还涉及分层记忆管理和遗忘机制的设计。"
                    ),
                    "grounded_hits": [
                        {"term": "轻量级记忆", "quote": "A lightweight Commander agent"},
                        {"term": "分层记忆管理", "quote": "high-level routing decisions"},
                        {"term": "遗忘机制", "quote": "reducing agent timeouts"},
                        {"term": "agent memory", "quote": "up to 82.5% with episodic memory"},
                    ],
                }
            },
        }

    with patch.object(service, "_json_completion", side_effect=fake_json_completion):
        parsed = service.analyze_paper(paper, [member])

    # summary_zh MUST NOT stay equal to the bare English title.
    assert parsed.summary_zh.strip() != EVACUATION_TITLE
    assert "摘要原文摘录" in parsed.summary_zh
    # Only agent memory is grounded; 轻量级记忆/分层记忆管理/遗忘机制 must all be dropped.
    hit = parsed.matches[0].direction_hits[0]
    assert "轻量级记忆" not in hit.hit_concepts
    assert "分层记忆管理" not in hit.hit_concepts
    assert "遗忘机制" not in hit.hit_concepts
    assert "agent memory" in hit.hit_concepts
    # Hallucinated claims must be stripped from reason.
    assert "轻量级记忆" not in hit.reason
    assert "分层记忆" not in hit.reason
    assert "遗忘机制" not in hit.reason


def test_unrelated_clinical_paper_with_zero_grounded_terms_is_capped_below_delivery_threshold() -> (
    None
):
    """id=6 regression: clinical LLM paper with 0 grounded terms must be capped <65."""
    service = _ollama_service()
    member = _make_member()
    paper = PaperCandidate(
        source="crossref",
        external_id="10.1000/paracetamol",
        title=PARACETAMOL_TITLE,
        authors=["Author C"],
        abstract=PARACETAMOL_ABSTRACT,
        url="https://example.org/paracetamol",
    )

    def fake_json_completion(system: str, prompt: str, **_kwargs: object) -> dict[str, object]:
        payload = json.loads(prompt)
        if "reader_profile" not in payload:
            return {
                "summary_zh": "论文比较三个大语言模型在儿科扑热息痛中毒模拟场景中的临床安全性。",
                "method": "30 个模拟临床场景的盲评对比",
                "contributions": ["Claude Sonnet 4.6 无严重安全错误"],
                "limitations": "",
                "keywords": ["LLM", "clinical"],
            }
        return {
            "score": 85,
            "reason": "关键词覆盖了轻量级记忆和遗忘机制。",
            "matched_keywords": ["轻量级记忆"],
            "directions": {
                USER_DIRECTION_NAME: {
                    "score": 85,
                    "reason": "关键词覆盖了轻量级记忆、分层记忆管理和遗忘机制。",
                    "grounded_hits": [
                        {"term": "轻量级记忆", "quote": "Large language models (LLMs)"},
                        {"term": "遗忘机制", "quote": "pediatric poisoning"},
                    ],
                }
            },
        }

    with patch.object(service, "_json_completion", side_effect=fake_json_completion):
        parsed = service.analyze_paper(paper, [member])

    hit = parsed.matches[0].direction_hits[0]
    assert hit.hit_concepts == []
    assert hit.score < 65
    assert parsed.matches[0].score < 65


def test_decision_critic_blocks_must_read_and_hallucinated_topic_fit_for_rag_tutor() -> None:
    """id=12 decision regression: deterministic critic must strip/block hallucinated must_read."""
    paper = make_paper(12, RAG_TUTOR_TITLE)
    paper.abstract = RAG_TUTOR_ABSTRACT
    profile = make_profile(1, "local_scholar")
    settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        minicpm_text_model="openbmb/minicpm5-2b:2b",
        minicpm_vision_model="openbmb/minicpm-v4.7:1b",
    )
    llm = Mock(spec=LlmService)
    llm.last_call_metadata = {}
    llm.model_in_use.side_effect = lambda *, vision=False: (
        "openbmb/minicpm-v4.7:1b" if vision else "openbmb/minicpm5-2b:2b"
    )
    llm.assess_paper_decision.return_value = {
        "tier": "must_read",
        "raw_relevance": 80,
        "summary_zh": (
            "论文提出 RAG-Tutor 系统，同时探索了轻量级记忆管理、分层记忆组织及遗忘机制。"
        ),
        "core_method": "提出 RAG-Tutor 架构，结合轻量级记忆管理与遗忘机制。",
        "key_results": ["RAG approaches outperform stand-alone LLMs"],
        "must_read_reason": (
            "论文提出 RAG-Tutor 架构；涉及轻量级记忆管理、分层记忆组织及遗忘机制研究。"
        ),
        "topic_fit": [
            "轻量级记忆",
            "记忆增强生成",
            "分层记忆管理",
            "遗忘机制",
            "长上下文对话Agent",
            "RAG 在教育/聊天系统中的应用",
        ],
        "evidence": [
            {
                "source_id": "abstract",
                "page": None,
                "locator": "Abstract",
                "observed": "RAG approaches outperform stand-alone LLMs",
            }
        ],
    }
    # Simulate 2B LLM critic rubber-stamping the hallucination!
    llm.critic_paper_decision.return_value = {
        "critic_passed": True,
        "critic_reason": "已核对摘要、课题匹配与原文依据",
    }

    confirmed_directions = [
        {
            "name": USER_DIRECTION_NAME,
            "keywords": USER_DIRECTION_KEYWORDS,
            "methods": USER_DIRECTION_METHODS,
            "tasks": [],
            "matching_summary": "构建大语言模型知识库与记忆系统。",
            "excluded_topics": [],
        }
    ]
    result = evaluate_paper_decision(
        llm,
        paper=paper,
        profile=profile,
        raw_relevance=80,
        summary_zh=(
            "论文针对大语言模型在教育场景中的不足，提出 RAG-Tutor 架构并评估了三种部署架构"
            "和七个 LLM，同时探索了轻量级记忆管理、分层记忆组织及遗忘机制。"
        ),
        core_method="RAG-Tutor 架构与轻量级记忆管理",
        key_results=["196 道专家验证问题"],
        reason=(
            "论文提出 RAG-Tutor 架构，涉及轻量级记忆管理、分层记忆组织及遗忘机制研究。"
            f"与你的『{USER_DIRECTION_NAME}』方向中的轻量级记忆、分层记忆管理直接相关。"
        ),
        profile_version="v1",
        settings=settings,
        confirmed_directions=confirmed_directions,
    )
    decision = result["decision"]
    # Must NEVER be must_read when 0 core direction terms are grounded in abstract.
    assert decision["tier"] != "must_read"
    # Hallucinated terms must NEVER survive in topic_fit, summary_zh, or must_read_reason.
    for bogus in ("轻量级记忆", "分层记忆", "遗忘机制", "长上下文对话", "记忆增强生成"):
        assert bogus not in decision["summary_zh"]
        assert bogus not in decision["must_read_reason"]
        assert all(bogus not in item for item in decision["topic_fit"])


def test_punctuation_junk_summary_and_latex_abstract_quote_are_handled() -> None:
    """Real 2B edge cases: '}, {' junk summary rejected; LaTeX \\textbf{} abstract quotes match."""
    from app.schemas.llm import EvidenceItem
    from app.services.paper_decision import _quote_excerpt
    from app.services.recommendation_text import ensure_paper_summary, sanitize_core_method
    from app.services.text_grounding import (
        dedupe_grounded_topic_fit,
        is_invalid_chinese_summary,
    )

    assert is_invalid_chinese_summary("}, {", title="PRISM", abstract="We propose PRISM.")
    assert sanitize_core_method("}, {") == ""
    fb = ensure_paper_summary("}, {", title="PRISM", abstract="We propose PRISM for LLM agents.")
    assert fb.startswith("摘要原文摘录（未翻译）：")

    # LaTeX formatted abstract (EMMA id=2) must still match a clean verbatim quote.
    raw_abs = (
        r"To bridge this gap, we propose an \textbf{E}motion-Disentangled "
        r"\textbf{M}emory \textbf{M}anagement Framework with over 10\% gains."
    )
    ev = EvidenceItem(
        source_id="abstract",
        page=None,
        locator="Abstract",
        observed="Emotion-Disentangled Memory Management Framework with over 10% gains",
    )
    assert _quote_excerpt(raw_abs, ev)

    # Repetition loop and ungrounded English phrase in topic_fit must be cleaned.
    cleaned = dedupe_grounded_topic_fit(
        [
            "memory-augmented generation",
            "memory-augmented generation",
            "long-context dialogue agent",
            "personalized memory",
        ],
        title="PRISM: A Personalized Dual-Memory Self-Evolving Framework",
        abstract=(
            "We propose PRISM, a personalized dual-memory framework that outperforms "
            "memory-augmented baselines."
        ),
        direction_terms=USER_DIRECTION_KEYWORDS,
    )
    assert cleaned == ["memory-augmented generation", "personalized memory"]
