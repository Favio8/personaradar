from __future__ import annotations

import json
from unittest.mock import MagicMock, Mock, patch

from app.core.config import Settings
from app.schemas.llm import DirectionContext, MemberContext
from app.services.llm_service import LlmService
from app.services.recommendation_text import (
    compose_recommendation_reason,
    sanitize_core_method,
    sanitize_direction_focus,
    sanitize_paper_summary,
    truncate_at_sentence_boundary,
)
from app.services.sources.base import PaperCandidate

LEAKY_DIRECTION_SUMMARY = (
    "该方向聚焦于大语言模型的知识库与记忆系统构建。"
    "学生需求是'如何构建一个好的知识库，方便大模型进行读写'，"
    "与所给三篇论文的主题高度一致：LightMem研究轻量级记忆增强生成，"
    "OBLIVION研究自适应记忆控制。三篇论文均围绕LLM记忆系统的核心挑战。"
    "学生描述中的'读写'对应记忆系统的存储（write）与检索（read）两个维度。"
)


def test_personal_reader_isolates_leaky_direction_summary_from_prompt() -> None:
    settings = Settings(_env_file=None, llm_provider="ollama", single_user_mode=True)
    with patch("app.services.llm_service.build_llm_semaphore", return_value=MagicMock()):
        service = LlmService(settings, request_guard=Mock())
    member = MemberContext(
        member_profile_id=1,
        open_id="local_scholar",
        research_direction="",
        keywords=["PKB", "Memory"],
        directions=[
            DirectionContext(
                direction_id=1,
                version_id=2,
                version_no=2,
                name="面向大模型的知识库与记忆系统构建",
                matching_summary=LEAKY_DIRECTION_SUMMARY,
                keywords=["轻量级记忆", "遗忘机制", "长上下文对话Agent"],
                excluded_topics=[],
            )
        ],
    )
    paper = PaperCandidate(
        source="arxiv",
        external_id="2612.12493",
        title="Recoverable Context Compression for Long-Horizon LLM Agents",
        authors=["Alice"],
        abstract=(
            "Long-horizon LLM agents accumulate message histories that exceed context windows. "
            "We propose Context Bookmarking (CB) with decay-aware pruning to compress history "
            "into deterministic pointers."
        ),
        url="https://arxiv.org/abs/2612.12493",
    )
    captured: dict[str, str] = {}

    def fake_json_completion(system: str, prompt: str, **_kwargs: object) -> dict[str, object]:
        captured["system"] = system
        captured["prompt"] = prompt
        payload = json.loads(prompt)
        if "reader_profile" not in payload:
            return {
                "summary_zh": "提出 Context Bookmarking，通过确定性指针压缩并恢复长上下文历史。",
                "method": "direct_match",
                "contributions": ["可恢复压缩"],
                "limitations": "",
                "keywords": ["Context Bookmarking"],
            }
        return {
            "score": 88,
            "reason": "提出可恢复的上下文压缩方法，与记忆系统方向中的遗忘机制高度相关。",
            "matched_keywords": ["遗忘机制"],
            "directions": {
                "面向大模型的知识库与记忆系统构建": {
                    "score": 88,
                    "reason": "提出 Context Bookmarking 实现可恢复压缩，与方向中的遗忘机制相关。",
                    "grounded_hits": [
                        {"term": "遗忘机制", "quote": "decay-aware pruning"},
                        {
                            "term": "长上下文对话Agent",
                            "quote": "Long-horizon LLM agents accumulate message histories",
                        },
                        {
                            "term": "Patient Knowledge Graph (PKG) encoding longitudinal clinical",
                            "quote": "Context Bookmarking",
                        },
                    ],
                }
            },
        }

    captured_schema: dict[str, object] = {}

    def fake_json_completion_with_schema(
        system: str, prompt: str, **kwargs: object
    ) -> dict[str, object]:
        if isinstance(kwargs.get("json_schema"), dict):
            captured_schema.clear()
            captured_schema.update(kwargs["json_schema"])
        return fake_json_completion(system, prompt, **kwargs)

    with patch.object(service, "_json_completion", side_effect=fake_json_completion_with_schema):
        parsed = service.analyze_paper(paper, [member])

    # Leaky seed-paper / student prose must NOT enter the prompt payload.
    assert "三篇论文" not in captured["prompt"]
    assert "学生需求" not in captured["prompt"]
    assert "学生描述" not in captured["prompt"]
    assert "LightMem" not in captured["prompt"]
    assert "OBLIVION" not in captured["prompt"]
    # Internal key "d1" must never be exposed in system prompt, user prompt, or schema.
    assert "d1" not in captured["system"]
    assert "d1" not in captured["prompt"]
    assert "d1" not in json.dumps(captured_schema, ensure_ascii=False)
    # Candidate paper and reader profile are separated clearly.
    payload = json.loads(captured["prompt"])
    assert "candidate_paper" in payload and "reader_profile" in payload
    # Direction focus must not seed "该方向聚焦/关注" opening prose into the model prompt.
    dir_entry = payload["reader_profile"]["confirmed_directions"][
        "面向大模型的知识库与记忆系统构建"
    ]
    assert not dir_entry["focus"].startswith("该方向聚焦")
    # Schema must expose only abstract-verified direction terms in grounded_hits.term.enum
    # (ungrounded "轻量级记忆" is filtered out before Step 2 even runs).
    dir_props = captured_schema["properties"]["directions"]["properties"][  # type: ignore[index]
        "面向大模型的知识库与记忆系统构建"
    ]["properties"]
    assert dir_props["grounded_hits"]["items"]["properties"]["term"].get("enum") == [
        "遗忘机制",
        "长上下文对话Agent",
    ]
    assert "quote" in dir_props["grounded_hits"]["items"]["properties"]
    assert dir_props["reason"].get("maxLength", 999) > 260
    # Upstream parser must strip non-direction paper phrases from hit_concepts.
    assert parsed.matches[0].direction_hits[0].hit_concepts == ["遗忘机制", "长上下文对话Agent"]
    # Match label "direct_match" must be stripped from method.
    assert parsed.method == ""


def test_compose_recommendation_reason_is_paper_first_sanitized_and_sentence_bounded() -> None:
    leaky_detail = (
        "该方向关注LLM在长上下文场景下的上下文压缩与可恢复机制。"
        "三篇论文均围绕LLM记忆系统的核心挑战。"
        "学生描述中的'读写'对应存储与检索。"
        "论文提出Context Bookmarking方法，把被压缩的历史消息换成可回读的指针，"
        "在压缩率不降的情况下保证可恢复。"
    )
    leaky_summary = (
        "三篇论文均围绕LLM记忆系统的核心挑战。"
        "这篇论文提出 Context Bookmarking，把被压缩的历史消息换成可回读的指针，"
        "在压缩率不降的情况下保证可恢复。"
    )
    reason = compose_recommendation_reason(
        paper_summary=leaky_summary,
        match_detail=leaky_detail,
        direction_name="面向大模型的知识库与记忆系统构建",
        hit_concepts=["遗忘机制", "长上下文对话Agent"],
    )
    assert not reason.startswith("与你的『")
    assert not reason.startswith("该方向")
    assert "Context Bookmarking" in reason
    assert "面向大模型的知识库与记忆系统构建" in reason
    assert reason.index("Context Bookmarking") < reason.index("面向大模型的知识库与记忆系统构建")
    assert "三篇论文" not in reason
    assert "学生描述" not in reason
    assert reason[-1] in "。！？."

    # When the model outputs only direction-first boilerplate, paper_summary leads the reason.
    direction_only_detail = "关键词覆盖了轻量级记忆、记忆增强生成和遗忘机制，与d1方向高度匹配。"
    reason_fallback = compose_recommendation_reason(
        paper_summary="这篇论文提出 EMMA 框架，用情感路由与情境路由分离对话记忆编码。",
        match_detail=direction_only_detail,
        direction_name="面向大模型的知识库与记忆系统构建",
        hit_concepts=["记忆增强生成", "遗忘机制"],
    )
    assert reason_fallback.startswith("这篇论文提出 EMMA 框架")
    assert "d1" not in reason_fallback
    assert "面向大模型的知识库与记忆系统构建" in reason_fallback

    # Long reasons with multi-direction suffix truncate cleanly at a sentence boundary.
    very_long = "论文提出渐进式上下文压缩与确定性回读机制，显著降低长上下文显存占用。" * 10
    bounded = compose_recommendation_reason(
        paper_summary=very_long,
        match_detail=very_long,
        direction_name="面向大模型的知识库与记忆系统构建",
        hit_concepts=["上下文压缩"],
        extra_direction_count=2,
        limit=160,
    )
    assert len(bounded) <= 160
    assert bounded.endswith("（同时命中 3 个方向）")
    body_without_suffix = bounded.removesuffix("（同时命中 3 个方向）")
    assert body_without_suffix[-1] in "。！？.…"


def test_sanitizers_clean_match_labels_prompt_echoes_and_dangling_truncation() -> None:
    assert sanitize_core_method("direct") == ""
    assert sanitize_core_method("semantic_match") == ""
    assert sanitize_core_method("exact_match") == ""
    assert sanitize_core_method("理解该方向需要用到哪些方法/工具/技术。") == ""
    assert sanitize_core_method("提出 ARG-Net 情感路由网络") == "提出 ARG-Net 情感路由网络"
    assert sanitize_paper_summary(LEAKY_DIRECTION_SUMMARY) == ""
    assert "三篇论文" not in sanitize_direction_focus(LEAKY_DIRECTION_SUMMARY)
    truncated = truncate_at_sentence_boundary(
        '第一句介绍核心方法。第二句说明与"记忆-增强"方向中非常长的一段补充解释内容',
        30,
    )
    assert truncated == "第一句介绍核心方法。"
    assert not truncated.endswith("-")

DIRECTION = "面向大模型的知识库与记忆系统构建"
DIRECTION_TERMS = [
    "轻量级记忆",
    "记忆增强生成",
    "分层记忆管理",
    "遗忘机制",
    "长上下文对话Agent",
    "PKB",
    "Memory",
]


def test_reason_drops_direction_description_and_truncated_direction_id() -> None:
    # Real 0.2.38 scan output: the model opened with the direction ("d1方向关注…")
    # and its last sentence was cut at the direction id ("直接对应d").
    detail = (
        "d1方向关注大语言模型的知识库与记忆系统构建，强调轻量级记忆、记忆增强生成和分层记忆管理等技术。"
        "Embodied-Harness提出了一种双人框架，通过Reflector将执行证据转化为可复用的操作指导，"
        "Hierarchical Memory Architecture维护短期执行上下文和长期经验知识。这些机制直接对应d"
    )
    reason = compose_recommendation_reason(
        paper_summary="Embodied-Harness是一个双人框架，采用分层记忆架构维护短期执行上下文和长期经验知识。",
        match_detail=detail,
        direction_name=DIRECTION,
        hit_concepts=["记忆增强生成", "分层记忆管理"],
        direction_terms=DIRECTION_TERMS,
    )
    assert reason.startswith("Embodied-Harness")
    assert "d1方向" not in reason and "对应d" not in reason
    assert reason.endswith(f"与你的『{DIRECTION}』方向中的记忆增强生成、分层记忆管理直接相关。")


def test_reason_only_names_direction_terms_as_matches() -> None:
    # Real 0.2.38 scan output listed the paper's own components as "方向中的…".
    pllm_summary = (
        "PLLM 提出一个四层架构框架：患者知识图谱、层次化记忆系统、低秩适配层和安全治理层。"
    )
    reason = compose_recommendation_reason(
        paper_summary=pllm_summary,
        match_detail=pllm_summary,
        direction_name=DIRECTION,
        hit_concepts=[
            "Patient Knowledge Graph (PKG) encoding longitudinal clinical",
            "hierarchical memory system with episodic/semantic/procedural",
            "PKB",
        ],
        direction_terms=DIRECTION_TERMS,
    )
    assert reason.startswith("PLLM 提出")
    assert "Patient Knowledge Graph" not in reason and "episodic" not in reason
    assert reason.endswith(f"与你的『{DIRECTION}』方向中的PKB直接相关。")


def test_reason_without_matching_terms_still_names_the_direction() -> None:
    reason = compose_recommendation_reason(
        paper_summary="本文提出一种新的检索增强方法。",
        match_detail="",
        direction_name=DIRECTION,
        hit_concepts=["completely unrelated phrase"],
        direction_terms=DIRECTION_TERMS,
    )
    assert reason == f"本文提出一种新的检索增强方法。与你的『{DIRECTION}』方向直接相关。"
