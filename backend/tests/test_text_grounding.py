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


# Real abstract from recommendation id=13 (0.2.42 scan).
PREF_SCENE_TITLE = (
    "Setting, Topic, Target, and Goal: Modeling Contextual Applicability for "
    "Preference Memory Retrieval in LLM Agents"
)
PREF_SCENE_ABSTRACT = (
    "Long-term memory enables large language model (LLM) agents to retain user preferences "
    "and personalize assistance across interactions. However, a preference supported by "
    "historical dialogue may remain valid while requiring different treatment as the "
    "recipient, task, or goal changes. Preference retrieval therefore needs to account for "
    "both historical evidence and the conditions under which a preference should guide the "
    "current response. This study examines how explicitly representing these conditions can "
    "improve contextual preference selection. We introduce a framework for contextual "
    "preference applicability built around four dimensions: setting, topic, target, and goal. "
    "The framework connects historical context mapping, current-context identification, and "
    "preference-use planning through a shared representation. It specifies how preferences "
    "can be applied, restricted, omitted, or resolved through clarification, providing an "
    "explicit interface between memory retrieval and response generation. We evaluate "
    "contextual preference selection on 756 CUPID instances using an adapted protocol, "
    "comparing raw memory, evidence-based preference retrieval, scene-guided preference "
    "retrieval, and raw memory augmented with current-context identification. Scene-guided "
    "retrieval achieves the highest precision and F1 among the four configurations: 60.24% "
    "and 56.78%, respectively, improving over raw memory by 20.62 and 7.59 percentage points. "
    "It also achieves the lowest cross-context mismatch rate, 3.97%, in LLM-based diagnostics. "
    "Current-context identification alone improves preference inference, while scene-guided "
    "selection provides a stronger gain in precision and F1. These results demonstrate the "
    "value of scene-guided preference selection for contextually relevant retrieval. The "
    "accompanying reduction in recall identifies a central design trade-off between "
    "contextual selectivity and preference coverage."
)
PREF_SCENE_BAD_SUMMARY = (
    "该论文针对LLM agents中长程记忆与上下文感知的挑战，提出一个基于四维度"
    "（设置、话题、目标、目标）的上下文偏好适用性框架，以显式建模历史证据与当前条件之间的关系。"
    "研究通过756个CUPID实例的实验，将场景引导检索（scene-guided preference retrieval）的"
    "精度提升至60.24%、F1提升至56.78%，较基线原始记忆分别提升约7.59个百分点和3.97%的"
    "跨上下文匹配率最低。同时发现当前上下文识别单独也能提升偏好推断效果，"
    "而场景引导选择在精度的综合提升上更为显著。"
)

# Real abstract from recommendation id=14 (0.2.42 scan).
SPLIT_COMPUTING_TITLE = (
    "End-Edge-Cloud Split Computing for LLMs, VLMs, VLAs, and Agentic AI: "
    "Systems, Orchestration, Challenges, and Emerging Directions"
)
SPLIT_COMPUTING_ABSTRACT = (
    "The emergence of large language models (LLMs), vision-language models (VLMs), "
    "vision-language-action models (VLAs), and agentic AI is reshaping the design of "
    "intelligent systems across the end-edge-cloud continuum. While conventional split "
    "computing primarily distributes neural network computation across heterogeneous "
    "resources, foundation model-based systems expand this design space to encompass "
    "perception, reasoning, memory, planning, verification, and action execution. This "
    "expansion introduces new interdependencies among model architectures, computational "
    "resources, communication conditions, and application requirements, requiring joint "
    "decisions about model partitioning, functional decomposition, and runtime orchestration. "
    "In this survey, we develop a unified taxonomy of end-edge-cloud split computing and "
    "examine the architectural and runtime mechanisms underlying collaborative LLM, VLM, "
    "VLA, and agentic systems. We analyze their trade-offs across computational placement, "
    "information representation, state management, communication, and execution coordination, "
    "highlighting how these trade-offs evolve from language generation and multimodal "
    "understanding to agentic reasoning and closed-loop embodied execution. Building on this "
    "analysis, we identify fundamental systems challenges and emerging research opportunities "
    "in adaptive decomposition and reasoning, semantic communication and distributed state, "
    "temporally consistent embodied execution, cross-layer co-design and resilient "
    "orchestration, and application-centric evaluation. This survey provides a systems "
    "perspective on the transition from distributed model inference toward adaptive "
    "hierarchical intelligence."
)
SPLIT_COMPUTING_BAD_SUMMARY = (
    "该论文针对以 LLM、VLM、VLA 和 Agentic AI 为代表的大规模智能体系统，"
    "首次从端-边-云分层计算视角出发，构建了一个统一的计算范式体系。"
    "论文不仅梳理了这些模型在计算部署、信息表示、状态管理、通信和执行协调等方面的权衡演变，"
    "还据此识别出自适应分解、跨层协同等关键系统挑战与前沿研究方向，"
    "为理解从分布式模型推理向自适应分层智能的演进提供了系统性理论支撑。"
)


def test_id13_numeric_metric_binding_polarity_and_duplicate_term_translation() -> None:
    """Problem 1 regression (id=13): catch misbound numbers, flipped polarity, and (目标、目标)."""
    from app.services.recommendation_text import ensure_paper_summary
    from app.services.text_grounding import (
        find_duplicate_parallel_terms,
        find_numeric_binding_issues,
    )

    issues = find_numeric_binding_issues(PREF_SCENE_BAD_SUMMARY, PREF_SCENE_ABSTRACT)
    assert issues, "Expected numeric-metric binding / polarity failure on id=13 bad summary"

    # Accurate Chinese numeric summary with correct polarity and paired deltas must pass.
    good_summary = (
        "在756个CUPID实例上的实验表明，场景引导检索取得60.24%的精确率和56.78%的F1，"
        "较原始记忆分别提升20.62和7.59个百分点，且跨上下文不匹配率最低，为3.97%。"
    )
    assert find_numeric_binding_issues(good_summary, PREF_SCENE_ABSTRACT) == []

    # Duplicate parallel term translation ("目标、目标") must be detected and repaired.
    assert find_duplicate_parallel_terms(PREF_SCENE_BAD_SUMMARY)
    cleaned = ensure_paper_summary(
        PREF_SCENE_BAD_SUMMARY,
        title=PREF_SCENE_TITLE,
        abstract=PREF_SCENE_ABSTRACT,
    )
    assert "目标、目标" not in cleaned
    assert "跨上下文匹配率" not in cleaned
    assert "分别提升约7.59个百分点和3.97%" not in cleaned

    # Even WITHOUT numbers, qualitative polarity flip ("跨场景匹配率") must be fixed.
    qual_flip = "实验表明场景引导检索在跨场景匹配率上表现最优。"
    assert find_numeric_binding_issues(qual_flip, PREF_SCENE_ABSTRACT)
    repaired_qual = ensure_paper_summary(
        qual_flip, title=PREF_SCENE_TITLE, abstract=PREF_SCENE_ABSTRACT
    )
    assert "不匹配率" in repaired_qual
    assert "跨场景匹配率" not in repaired_qual


def test_id14_strips_unsupported_novelty_puffery_and_deduplicates_reason() -> None:
    """Problem 2 regression (id=14): strip ungrounded 首次/理论支撑 and stop copying summary."""
    from app.services.recommendation_text import (
        compose_recommendation_reason,
        ensure_paper_summary,
    )
    from app.services.text_grounding import (
        find_unsupported_assertions,
        strip_unsupported_assertions,
    )

    assert find_unsupported_assertions(
        SPLIT_COMPUTING_BAD_SUMMARY, SPLIT_COMPUTING_TITLE, SPLIT_COMPUTING_ABSTRACT
    )
    cleaned_summary = ensure_paper_summary(
        SPLIT_COMPUTING_BAD_SUMMARY,
        title=SPLIT_COMPUTING_TITLE,
        abstract=SPLIT_COMPUTING_ABSTRACT,
    )
    assert "首次" not in cleaned_summary
    assert "系统性理论支撑" not in cleaned_summary

    # "First, we introduce..." enumeration in EMMA must NOT falsely justify "首次".
    enum_abs = "First, we introduce an Affective Routing Gate Network. Second, we design a module."
    assert "首次" not in strip_unsupported_assertions(
        "论文首次提出情感路由门控网络。", "EMMA", enum_abs
    )
    # Genuine novelty phrasing in abstract ("for the first time" / "first framework") IS allowed.
    novel_abs = "We present the first framework to unify end-edge-cloud split computing."
    assert "首次" in strip_unsupported_assertions(
        "论文首次提出统一端边云分层计算框架。", "Split", novel_abs
    )

    # Reason MUST NOT repeat the entire multi-sentence summary verbatim.
    reason = compose_recommendation_reason(
        paper_summary=cleaned_summary,
        match_detail="",
        direction_name=USER_DIRECTION_NAME,
        hit_concepts=[],
        direction_terms=USER_DIRECTION_KEYWORDS,
        title=SPLIT_COMPUTING_TITLE,
        abstract=SPLIT_COMPUTING_ABSTRACT,
        direction_context_text=" ".join([USER_DIRECTION_NAME, *USER_DIRECTION_KEYWORDS]),
    )
    assert not reason.startswith(cleaned_summary)
    assert "仅在" in reason and "交集" in reason


def test_domain_agnostic_term_grounding_rejects_bogus_quotes_and_verifies_via_aliases() -> None:
    """Problem 3 regression: unmapped CJK terms must NOT pass on unrelated >=6-char quotes."""
    from app.services.text_grounding import (
        extract_grounded_term_evidence,
        find_shared_overlap_concepts,
        is_term_grounded_in_paper,
    )

    # Without aliases, arbitrary 6-char English quote MUST NOT validate an unmapped CJK term.
    assert not is_term_grounded_in_paper(
        "分子性质预测",
        RAG_TUTOR_TITLE,
        RAG_TUTOR_ABSTRACT,
        quote="Large Language Models (LLMs)",
    )
    assert not is_term_grounded_in_paper(
        "医学影像分割",
        EVACUATION_TITLE,
        EVACUATION_ABSTRACT,
        quote="wildfire scenarios",
    )

    # With English aliases (persisted on DirectionContext or translated offline), deterministic
    # stem + same-sentence matching works cleanly across arbitrary domains.
    aliases = {
        "医学影像分割": ["medical image segmentation", "biomedical image segmentation"],
        "器官分割": ["organ segmentation"],
        "脉冲神经网络": ["spiking neural network", "SNN"],
        "事件流去噪": ["event stream denoising", "event denoising"],
        "分子性质预测": ["molecular property prediction"],
        "图拉普拉斯": ["graph Laplacian"],
        "可控文生图": ["controllable text-to-image", "text-to-image generation"],
    }
    med_title = "nnU-Net Revisited: Rigorous Validation in 3D Medical Image Segmentation"
    med_abs = (
        "Automated segmentation of organs and tumors in CT scans remains challenging. "
        "We benchmark biomedical image segmentation architectures across ten datasets."
    )
    verified_med, unmapped_med = extract_grounded_term_evidence(
        ["医学影像分割", "器官分割", "分子性质预测"],
        med_title,
        med_abs,
        term_aliases=aliases,
    )
    assert "医学影像分割" in verified_med
    assert "器官分割" in verified_med
    assert "分子性质预测" not in verified_med
    assert unmapped_med == []

    # Morphological stemming: "molecular property prediction" -> "predicting molecular properties".
    mol_title = "Equivariant Graph Transformers for Predicting Molecular Properties"
    mol_abs = "We evaluate our 3D conformer encoder on predicting molecular properties across QM9."
    verified_mol, _ = extract_grounded_term_evidence(
        ["分子性质预测", "图拉普拉斯"],
        mol_title,
        mol_abs,
        term_aliases=aliases,
    )
    assert "分子性质预测" in verified_mol
    assert "图拉普拉斯" not in verified_mol

    # Event stream denoising: "denoise asynchronous event streams" matches via stemming.
    ev_title = "Neuromorphic Vision Processing with Spiking Neural Networks"
    ev_abs = "We design an SNN architecture to denoise asynchronous event streams in low light."
    verified_ev, _ = extract_grounded_term_evidence(
        ["脉冲神经网络", "事件流去噪", "可控文生图"],
        ev_title,
        ev_abs,
        term_aliases=aliases,
    )
    assert "脉冲神经网络" in verified_ev
    assert "事件流去噪" in verified_ev
    assert "可控文生图" not in verified_ev

    # Domain-agnostic peripheral overlap works across domains without generic words.
    overlaps = find_shared_overlap_concepts(
        "Diffusion Transformers for Layout-Aware Image Synthesis",
        "We introduce a conditional diffusion model with spatial layout guidance for synthesis.",
        "可控文生图 扩散模型 条件图像生成",
        term_aliases={
            "扩散模型": ["diffusion model"],
            "可控文生图": ["controllable text-to-image"],
        },
    )
    assert overlaps
    assert (
        find_shared_overlap_concepts(
            PARACETAMOL_TITLE,
            PARACETAMOL_ABSTRACT,
            "分子性质预测 药物发现",
            term_aliases={
                "分子性质预测": ["molecular property prediction"],
                "药物发现": ["drug discovery"],
            },
        )
        == []
    )

    # Alias validation rejects 2-letter stopwords/abbreviations ("OF", "NV") and generic umbrellas.
    from app.services.text_grounding import is_valid_english_alias

    assert not is_valid_english_alias("OF", source_cjk_term="光流估计")
    assert not is_valid_english_alias("NV", source_cjk_term="神经形态视觉")
    assert not is_valid_english_alias("deep learning", source_cjk_term="扩散模型")
    assert is_valid_english_alias("optical flow estimation", source_cjk_term="光流估计")
    assert is_valid_english_alias("SNN", source_cjk_term="脉冲神经网络")


def test_compose_recommendation_reason_repairs_polarity_flip_in_detail() -> None:
    """Bug C regression: polarity flip in match_detail must also be repaired."""
    from app.services.recommendation_text import compose_recommendation_reason

    reason = compose_recommendation_reason(
        paper_summary="该论文提出场景引导的偏好记忆检索框架。",
        match_detail="该论文通过场景引导机制优化跨场景匹配率，与你的方向直接相关。",
        direction_name=USER_DIRECTION_NAME,
        hit_concepts=["记忆增强生成"],
        direction_terms=USER_DIRECTION_KEYWORDS,
        title=PREF_SCENE_TITLE,
        abstract=PREF_SCENE_ABSTRACT,
    )
    assert "跨场景匹配率" not in reason
    assert "不匹配率" in reason


def test_pipeline_resolves_translated_aliases_for_unpersisted_cjk_direction() -> None:
    """Bug A regression: PipelineService._store_analysis must not wipe non-memory CJK hits."""
    from unittest.mock import MagicMock

    from app.schemas.llm import DirectionContext
    from app.services.pipeline import PipelineService

    pipeline = object.__new__(PipelineService)
    fake_llm = MagicMock()
    fake_llm.translate_direction_terms.return_value = {
        "脉冲神经网络": ["spiking neural network", "SNN"],
        "事件流去噪": ["event stream denoising"],
    }
    pipeline._llm = fake_llm
    direction = DirectionContext(
        direction_id=1,
        version_id=1,
        version_no=1,
        name="事件相机与神经形态视觉",
        overview="研究事件流去噪与脉冲神经网络。",
        keywords=["脉冲神经网络", "事件流去噪"],
        term_aliases={},
    )
    resolved = pipeline._resolve_direction_aliases(
        direction,
        "Neuromorphic Vision with Spiking Neural Networks",
        "We design an SNN architecture to denoise asynchronous event streams.",
    )
    assert "事件流去噪" in resolved
    assert "脉冲神经网络" in resolved
    fake_llm.translate_direction_terms.assert_called_once()

    # Verify LlmService.translate_direction_terms caches per (model, direction_name, term)
    # so subset calls from pipeline/critic reuse the cache with zero extra LLM invocations.
    from app.services.llm_service import LlmService

    svc = object.__new__(LlmService)
    svc._settings = MagicMock(openai_max_tokens=1024)
    svc.model_in_use = MagicMock(return_value="test-cache-model")
    svc._json_completion = MagicMock(
        return_value={
            "items": [
                {"term": "脉冲神经网络", "aliases": ["spiking neural network", "SNN"]},
                {"term": "事件流去噪", "aliases": ["event stream denoising"]},
            ]
        }
    )
    first = svc.translate_direction_terms(
        ["脉冲神经网络", "事件流去噪"], direction_name="事件相机缓存测试"
    )
    second = svc.translate_direction_terms(["事件流去噪"], direction_name="事件相机缓存测试")
    assert first["事件流去噪"] == ["event stream denoising"]
    assert second == {"事件流去噪": ["event stream denoising"]}
    assert svc._json_completion.call_count == 1


def test_ungrounded_numbers_rejects_substring_inside_year_or_larger_number() -> None:
    from app.services.claim_grounding import ungrounded_numbers

    # "20" and "25" are substrings of "2025", but must NOT ground "20%" / "25%".
    assert ungrounded_numbers("性能提升20%和25%", "Published in 2025.") == ["20%", "25%"]
    assert ungrounded_numbers("准确率提升10%", "Evaluated on 100 tasks.") == ["10%"]
    # Boundary-delimited "10" in "10 percentage points" still grounds "10%".
    assert ungrounded_numbers("提升10%", "Improves accuracy by 10 percentage points.") == []


def test_numeric_sentence_binding_uses_boundary_match_not_substring_find() -> None:
    from app.services.claim_grounding import find_numeric_binding_issues

    # "10" must match "10%" (negative absolute error rate), NOT "100" after "by ".
    src_err = (
        "Improved by 100 samples across multiple evaluation benchmarks in total, "
        "the final error rate is 10%."
    )
    issues_err = find_numeric_binding_issues("错误率提升10%。", src_err)
    assert any("负向绝对指标" in issue for issue in issues_err)

    # "10" must match "10%" after "drops to", NOT the earlier "100".
    src_deg = (
        "Evaluated on 100 benchmarks across diverse settings, "
        "performance drops to 10% under shift."
    )
    issues_deg = find_numeric_binding_issues("性能提升至10%。", src_deg)
    assert any("性能下降" in issue for issue in issues_deg)

