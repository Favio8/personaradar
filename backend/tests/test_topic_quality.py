import json
from unittest.mock import Mock

from pydantic import SecretStr

from app.core.config import Settings
from app.services.llm_service import LlmService
from app.services.topic_quality import evaluate_topic_sources, prefilter_topic_sources


def _candidate(
    key: str, content: str = "这是一段足够长的摘要，能够支持判断。"
) -> dict[str, object]:
    return {
        "candidate_key": key,
        "id": key,
        "kind": "ai_news",
        "url": "https://example.com/item",
        "content": content,
        "evidence_level": "ai_summary",
        "citable": True,
    }


def test_two_separate_calls_and_threshold_is_average() -> None:
    calls: list[int] = []

    def scorer(
        topic: str, instructions: str, candidates: list[dict[str, object]], *, pass_index: int
    ) -> list[dict[str, object]]:
        calls.append(pass_index)
        score = 70 if pass_index == 1 else 70
        return [
            {
                "candidate_key": str(item["candidate_key"]),
                "score": score,
                "concept_match": True,
                "sufficient_evidence": True,
                "reason": "相关",
                "model": f"m{pass_index}",
            }
            for item in candidates
        ]

    accepted = evaluate_topic_sources(
        [_candidate("a")],
        topic="二维半导体",
        instructions="器件",
        selected_kinds={"ai_news"},
        threshold=70,
        scorer=scorer,
    )
    assert calls == [1, 2]
    assert accepted[0]["citable"] is True
    assert accepted[0]["quality"]["score1"] == 70


def test_mirror_is_background_but_medical_topic_can_have_medical_core():
    def scorer(topic, instructions, candidates, *, pass_index):
        return [
            {
                "candidate_key": s["candidate_key"],
                "score": 90,
                "concept_match": True,
                "sufficient_evidence": True,
                "support_role": "core",
            }
            for s in candidates
        ]

    sources = [
        {**_candidate("mirror"), "url": "https://academia-lab.com/wiki/AI"},
        {**_candidate("original"), "url": "https://www.nature.com/articles/test"},
    ]
    result = evaluate_topic_sources(
        sources,
        topic="医学大模型",
        instructions="肿瘤应用",
        selected_kinds={"ai_news"},
        threshold=70,
        scorer=scorer,
    )
    by_key = {s["candidate_key"]: s for s in result}
    assert by_key["mirror"]["support_role"] == "background"
    assert by_key["mirror"]["provenance"]["mirror"] is True
    assert by_key["original"]["support_role"] == "core"


def test_average_passes_only_when_both_flags_are_true() -> None:
    def scorer(
        topic: str, instructions: str, candidates: list[dict[str, object]], *, pass_index: int
    ) -> list[dict[str, object]]:
        concept = pass_index == 1
        return [
            {
                "candidate_key": "a",
                "score": 80,
                "concept_match": concept,
                "sufficient_evidence": True,
                "reason": "同名",
            }
        ]

    result = evaluate_topic_sources(
        [_candidate("a")],
        topic="机器人触觉",
        instructions="传感器",
        selected_kinds={"ai_news"},
        threshold=70,
        scorer=scorer,
    )
    assert result[0]["citable"] is False


def test_metadata_and_title_only_are_rejected_before_scoring() -> None:
    kept, rejected = prefilter_topic_sources(
        [
            _candidate("empty", ""),
            {**_candidate("meta"), "evidence_level": "metadata", "content": "只有标题"},
        ],
        {"ai_news"},
    )
    assert kept == []
    assert {item["quality"]["reason"] for item in rejected} == {"insufficient_evidence"}


def test_real_llm_service_two_passes_and_rejected_citations(monkeypatch):
    import pytest

    from app.services.topics import validate_citations, validate_output_urls

    settings = Settings(_env_file=None, openai_api_key=SecretStr("synthetic"), openai_model="mock")
    llm = LlmService(settings)
    monkeypatch.setattr(llm, "model_in_use", lambda: "synthetic-model")
    calls = []

    def completion(system, user, **kwargs):
        payload = json.loads(user)
        calls.append(payload)
        return {
            "scores": [
                {
                    "candidate_key": "a",
                    "score": 69 if len(calls) == 1 else 71,
                    "concept_match": True,
                    "sufficient_evidence": True,
                    "reason": "合成直接证据",
                }
            ]
        }

    monkeypatch.setattr(llm, "_json_completion", completion)
    result = evaluate_topic_sources(
        [_candidate("a")],
        topic="机器人触觉",
        instructions="传感器",
        selected_kinds={"ai_news"},
        threshold=70,
        scorer=llm.score_topic_sources,
    )
    assert len(calls) == 2 and result[0]["citable"]
    assert result[0]["quality"]["score1"] == 69 and result[0]["quality"]["score2"] == 71
    fail = Mock(side_effect=[completion("", json.dumps({})), RuntimeError("mock failure")])
    monkeypatch.setattr(llm, "_json_completion", fail)
    rejected = evaluate_topic_sources(
        [_candidate("a")],
        topic="机器人触觉",
        instructions="传感器",
        selected_kinds={"ai_news"},
        threshold=70,
        scorer=llm.score_topic_sources,
    )
    assert not rejected[0]["citable"] and rejected[0]["quality"]["decision"] == "quality_error"
    rejected[0]["id"] = 1
    with pytest.raises(ValueError):
        validate_citations([1], rejected)
    with pytest.raises(ValueError):
        validate_output_urls({"answer": "https://invented.example/false"}, result)


def test_quality_cache_identity_failure_and_deadline(monkeypatch):
    import app.services.topic_quality as quality

    class Cache:
        data = {}

        def get(self, key):
            return self.data.get(key)

        def set(self, key, value, **kwargs):
            self.data[key] = value

    cache = Cache()
    calls = []

    def scorer(topic, instructions, candidates, pass_index):
        calls.append(pass_index)
        return [
            {
                "candidate_key": r["candidate_key"],
                "score": 80,
                "concept_match": True,
                "sufficient_evidence": True,
                "reason": "synthetic",
            }
            for r in candidates
        ]

    kwargs = dict(
        topic="sensor",
        instructions="synthetic",
        selected_kinds={"ai_news"},
        threshold=70,
        scorer=scorer,
        cache=cache,
        model="model1",
    )
    assert evaluate_topic_sources([_candidate("a")], **kwargs)[0]["citable"]
    assert evaluate_topic_sources([_candidate("a")], **kwargs)[0]["citable"]
    assert calls == [1, 2]
    evaluate_topic_sources([_candidate("a")], **{**kwargs, "model": "model2"})
    assert len(calls) == 4
    monkeypatch.setattr(quality, "RULE_VERSION", "changed-prompt")
    evaluate_topic_sources([_candidate("a")], **kwargs)
    assert len(calls) == 6
    previous = len(cache.data)
    bad = evaluate_topic_sources(
        [_candidate("bad")], **{**kwargs, "scorer": lambda *args, **kw: []}
    )
    assert not bad[0]["citable"] and len(cache.data) == previous
    expired = evaluate_topic_sources([_candidate("expired")], **kwargs, deadline=0)
    assert not expired[0]["citable"] and len(calls) == 6
