import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from openai import BadRequestError

from app.core.config import Settings
from app.schemas.llm import MemberContext, PaperAnalysis
from app.services.llm_service import LlmService, extract_json_object
from app.services.sources.base import PaperCandidate


def test_extract_json_from_markdown_fence() -> None:
    assert extract_json_object('```json\n{"terms": ["graph neural networks"]}\n```') == {
        "terms": ["graph neural networks"]
    }


def test_extract_json_rejects_plain_text() -> None:
    with pytest.raises(ValueError, match="does not contain"):
        extract_json_object("not json")


def test_extract_json_skips_prose_braces_and_prefers_fenced_json() -> None:
    assert extract_json_object('说明 {占位}\n```JSON\n{"value":"}"}\n```\n附注 {其余}') == {
        "value": "}"
    }


@pytest.mark.parametrize("json_mode,thinking", [(True, False), (False, True), (False, False)])
def test_chat_model_options_are_configurable(json_mode: bool, thinking: bool) -> None:
    service = LlmService(
        Settings(
            _env_file=None, openai_api_key="test-key", openai_base_url="http://localhost:8001/v1",
            openai_model="MiniCPM", llm_json_mode=json_mode, llm_disable_thinking=thinking,
        )
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"terms":["ok"]}'))]
    )
    with (
        patch("app.services.llm_service.active_provider", return_value="primary"),
        patch.object(service, "model_in_use", return_value="MiniCPM"),
        patch.object(service, "_call_api", return_value=response) as call,
    ):
        assert service._json_completion("Return JSON", "prompt") == {"terms": ["ok"]}
    kwargs = call.call_args.args[0]
    assert kwargs.get("response_format") == ({"type": "json_object"} if json_mode else None)
    assert ("extra_body" in kwargs) is thinking


def test_extract_json_object_strips_reasoning_think_block() -> None:
    # The <think> block echoes the schema braces; without stripping, the first "{"
    # would be captured from the reasoning text and break json.loads.
    raw = (
        '<think>I must reply as {"external_id": "x", "score": 1}</think>\n'
        '```json\n{"terms": ["graph neural networks"]}\n```'
    )
    assert extract_json_object(raw) == {"terms": ["graph neural networks"]}


class _NoopSemaphore:
    """Stand-in for RedisSemaphore used in unit tests that bypass __init__."""

    @contextmanager
    def slot(self):  # type: ignore[no-untyped-def]
        yield


def test_create_completion_falls_back_when_sampling_rejected() -> None:
    service = object.__new__(LlmService)
    service._settings = Settings(_env_file=None)
    service._send_sampling = True
    service._primary_semaphore = _NoopSemaphore()  # type: ignore[attr-defined]
    service._fallback_configured = False

    calls: list[dict[str, object]] = []
    request = httpx.Request("POST", "http://local/v1/chat/completions")
    rejection = BadRequestError(
        "unknown field temperature",
        response=httpx.Response(400, request=request),
        body=None,
    )
    ok = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"terms": ["ok"]}'))]
    )

    def create(**kwargs: object) -> object:
        calls.append(kwargs)
        if "temperature" in kwargs:
            raise rejection
        return ok

    service._primary_client = SimpleNamespace(  # type: ignore[assignment]
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    service.model_in_use = lambda: "fake-model"  # type: ignore[method-assign]

    def call_api(kwargs: dict[str, object], *, retries: int | None = None) -> object:
        return create(**kwargs)

    service._call_api = call_api  # type: ignore[method-assign]

    with patch("app.services.llm_service.active_provider", return_value="primary"):
        content = service._create_completion("system", "user")

    assert content == '{"terms": ["ok"]}'
    assert service._send_sampling is False
    assert len(calls) == 2
    assert "temperature" in calls[0] and "max_tokens" in calls[0]
    assert "temperature" not in calls[1] and "max_tokens" not in calls[1]


def test_paper_analysis_coerces_local_model_shape_variants() -> None:
    # Qwen may return free-text fields as arrays and list fields as a scalar string.
    analysis = PaperAnalysis.model_validate(
        {
            "summary_zh": "总结",
            "contributions": "单条贡献",
            "method": "方法",
            "limitations": ["局限一", "局限二"],
            "keywords": ["a", "b"],
            "matches": [
                {
                    "member_profile_id": 1,
                    "score": 90,
                    "reason": ["理由一", "理由二"],
                    "matched_keywords": "kw",
                }
            ],
        }
    )
    assert analysis.limitations == "局限一\n局限二"
    assert analysis.contributions == ["单条贡献"]
    assert analysis.matches[0].reason == "理由一\n理由二"
    assert analysis.matches[0].matched_keywords == ["kw"]


def test_search_term_validation_retries_invalid_model_output() -> None:
    service = object.__new__(LlmService)
    responses = iter([{"wrong": []}, {"terms": []}, {"terms": ["medical imaging"]}])
    service._json_completion = lambda *_: next(responses)  # type: ignore[method-assign]

    terms = service.generate_search_terms(
        [
            MemberContext(
                member_profile_id=1,
                open_id="ou_test",
                research_direction="医学影像",
                keywords=[],
            )
        ]
    )

    assert terms == ["medical imaging"]


def test_manual_query_normalization_can_correct_spelling() -> None:
    service = object.__new__(LlmService)
    service._json_completion = lambda *_: {  # type: ignore[method-assign]
        "terms": ["multimodal medical imaging"]
    }

    assert service.normalize_search_query("multimodel medical imaging") == [
        "multimodal medical imaging"
    ]


def test_category_selection_retries_categories_outside_whitelist() -> None:
    service = object.__new__(LlmService)
    service._settings = Settings(_env_file=None)
    responses = iter(
        [
            {"categories": ["physics.fake"]},
            {"categories": ["cs.CV", "eess.IV"]},
        ]
    )
    service._json_completion = lambda *_: next(responses)  # type: ignore[method-assign]

    assert service.select_arxiv_categories([]) == ["cs.CV", "eess.IV"]


def test_screen_papers_batches_by_eight_and_sorts_scores() -> None:
    service = object.__new__(LlmService)
    call_sizes: list[int] = []

    def completion(_system: str, user: str, **_kwargs: object) -> dict[str, object]:
        payload = json.loads(user)
        call_sizes.append(len(payload["papers"]))
        return {
            "papers": [
                {"external_id": item["external_id"], "score": index, "reason": "match"}
                for index, item in enumerate(payload["papers"], start=1)
            ]
        }

    service._json_completion = completion  # type: ignore[method-assign]
    papers = [
        PaperCandidate(
            source="arxiv",
            external_id=f"2607.{index:05d}",
            title=f"Paper {index}",
            abstract="Abstract",
            authors=[],
            url="https://arxiv.org",
            pdf_url=None,
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
        for index in range(9)
    ]

    progress: list[tuple[int, int]] = []
    outcome = service.screen_papers(papers, [], lambda done, total: progress.append((done, total)))

    assert call_sizes == [8, 1]
    assert len(outcome.ranked) == 9
    assert outcome.ranked[0][1] == 8
    assert outcome.errors == []
    assert progress == [(1, 2), (2, 2)]


def test_screen_papers_parses_member_scores() -> None:
    service = object.__new__(LlmService)

    def completion(_system: str, user: str, **_kwargs: object) -> dict[str, object]:
        return {
            "papers": [
                {
                    "external_id": "2607.00001",
                    "score": 10,
                    "reason": "for member 16",
                    "member_scores": [
                        {"member_profile_id": 7, "score": 10},
                        {"member_profile_id": 16, "score": 90},
                    ],
                }
            ]
        }

    service._json_completion = completion  # type: ignore[method-assign]
    papers = [
        PaperCandidate(
            source="arxiv",
            external_id="2607.00001",
            title="Event camera reconstruction",
            abstract="Abstract",
            authors=[],
            url="https://arxiv.org",
            pdf_url=None,
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
    ]
    outcome = service.screen_papers(papers, [])
    assert outcome.ranked[0][1] == 90  # max member score
    assert outcome.per_member is not None
    assert outcome.per_member["2607.00001"][16] == 90
    assert outcome.per_member["2607.00001"][7] == 10


def test_screen_papers_retries_when_model_omits_a_paper() -> None:
    service = object.__new__(LlmService)
    responses = iter(
        [
            {"papers": [{"external_id": "2607.00001", "score": 90}]},
            {
                "papers": [
                    {"external_id": "2607.00001", "score": 90},
                    {"external_id": "2607.00002", "score": 80},
                ]
            },
        ]
    )
    service._json_completion = lambda *_args, **_kwargs: next(responses)  # type: ignore[method-assign]
    papers = [
        PaperCandidate(
            source="arxiv",
            external_id=f"2607.{index:05d}",
            title=f"Paper {index}",
            abstract="Abstract",
            authors=[],
            url="https://arxiv.org",
            pdf_url=None,
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
        for index in (1, 2)
    ]

    assert len(service.screen_papers(papers, []).ranked) == 2


def test_screen_papers_skips_a_timed_out_batch() -> None:
    service = object.__new__(LlmService)

    def completion(_system: str, user: str, **_kwargs: object) -> dict[str, object]:
        payload = json.loads(user)
        if len(payload["papers"]) > 1:
            raise TimeoutError("Request timed out")
        return {
            "papers": [
                {"external_id": item["external_id"], "score": 80, "reason": "match"}
                for item in payload["papers"]
            ]
        }

    service._json_completion = completion  # type: ignore[method-assign]
    papers = [
        PaperCandidate(
            source="arxiv",
            external_id=f"2607.{index:05d}",
            title=f"Paper {index}",
            abstract="Abstract",
            authors=[],
            url="https://arxiv.org",
            pdf_url=None,
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
        for index in range(9)
    ]

    outcome = service.screen_papers(papers, [])

    assert len(outcome.ranked) == 1
    assert len(outcome.errors) == 1
    assert "timed out" in outcome.errors[0]


def test_screen_papers_slices_members_and_survives_a_failed_slice() -> None:
    service = object.__new__(LlmService)
    seen_members: list[int] = []

    def completion(_system: str, user: str, **_kwargs: object) -> dict[str, object]:
        payload = json.loads(user)
        member_ids = [item["member_profile_id"] for item in payload["profiles"]]
        seen_members.append(len(member_ids))
        if len(member_ids) == 6:
            raise TimeoutError("Request timed out")
        paper = payload["papers"][0]
        return {
            "papers": [
                {
                    "external_id": paper["external_id"],
                    "score": 70,
                    "reason": "match",
                    "member_scores": [
                        {"member_profile_id": member_ids[0], "score": 70},
                    ],
                }
            ]
        }

    service._json_completion = completion  # type: ignore[method-assign]
    papers = [
        PaperCandidate(
            source="arxiv",
            external_id="2607.00001",
            title="Paper",
            abstract="Abstract",
            authors=[],
            url="https://arxiv.org",
            pdf_url=None,
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
    ]
    members = [
        MemberContext(
            member_profile_id=index,
            open_id=f"ou_{index}",
            research_direction="vision",
            keywords=["vision"],
        )
        for index in range(7)
    ]
    outcome = service.screen_papers(papers, members)
    assert set(seen_members) == {1, 6}
    assert seen_members.count(6) == 2
    assert outcome.errors
    assert outcome.ranked
    assert outcome.per_member is not None
    assert 6 in outcome.per_member["2607.00001"]


def test_screen_papers_all_batches_failed_returns_errors_without_raising() -> None:
    service = object.__new__(LlmService)

    def completion(_system: str, user: str, **_kwargs: object) -> dict[str, object]:
        raise TimeoutError("Request timed out")

    service._json_completion = completion  # type: ignore[method-assign]
    papers = [
        PaperCandidate(
            source="arxiv",
            external_id="2607.00001",
            title="Paper",
            abstract="Abstract",
            authors=[],
            url="https://arxiv.org",
            pdf_url=None,
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
    ]
    outcome = service.screen_papers(papers, [])
    assert outcome.ranked == []
    assert outcome.errors


def test_analyze_comment_parses_topics_and_sentiment() -> None:
    service = object.__new__(LlmService)
    service._json_completion = lambda *_: {  # type: ignore[method-assign]
        "topics": ["event camera", "event camera"],
        "sentiment": "positive",
    }

    analysis = service.analyze_comment("方法很新颖", "Event Camera SLAM", ["cs.CV"])

    assert analysis.sentiment == "positive"
    assert analysis.topics == ["event camera"]  # deduped by the schema validator


def test_analyze_comment_retries_then_raises_on_invalid_json() -> None:
    service = object.__new__(LlmService)
    attempts = {"count": 0}

    def bad_completion(*_args: object) -> dict[str, object]:
        attempts["count"] += 1
        return {"topics": [], "sentiment": "shrug"}  # invalid literal -> ValidationError

    service._json_completion = bad_completion  # type: ignore[method-assign]

    with (
        patch("app.services.llm_service.time.sleep") as sleep,
        pytest.raises(ValueError, match="valid comment analysis"),
    ):
        service.analyze_comment("点评", "title", [])

    assert attempts["count"] == 3
    assert sleep.call_count == 2
