from unittest.mock import MagicMock, Mock, patch

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes import radar
from app.core.config import Settings
from app.schemas.llm import GoalPlan, MemberContext, PaperDecision
from app.services.llm_service import (
    LlmConfigurationError,
    LlmService,
    LlmUnavailableError,
    check_llm_config,
    probe_ollama_readiness,
)
from app.services.sources.base import PaperCandidate


@pytest.fixture
def settings():
    return Settings(_env_file=None, llm_provider="ollama")


def test_settings_defaults_and_production():
    defaults = Settings(_env_file=None)
    assert defaults.llm_provider == "openai"
    assert defaults.ollama_base_url == "http://127.0.0.1:11434"
    assert defaults.minicpm_text_model == "openbmb/minicpm5-2b:2b"
    assert defaults.minicpm_vision_model == "openbmb/minicpm-v4.7:1b"
    prod = dict(
        _env_file=None,
        app_env="production",
        single_user_mode=True,
        admin_api_token="test",
        admin_initial_password="test-secret",
        admin_session_secret="test-secret",
    )
    Settings(**prod, llm_provider="ollama", openai_api_key="", openai_model="")
    for key in ("ollama_base_url", "minicpm_text_model"):
        with pytest.raises(ValidationError, match="OLLAMA_BASE_URL"):
            Settings(**prod, llm_provider="ollama", **{key: " "})
    with pytest.raises(ValidationError, match="OpenAI-compatible"):
        Settings(**prod, llm_provider="openai", openai_api_key="", openai_model="")
    Settings(**prod, llm_provider="openai", openai_api_key="test", openai_model="model")


def test_goal_plan():
    data = dict(queries=[" ml ", "", "ml"], sources=["arxiv", "pubmed", "arxiv"], rationale="检索")
    plan = GoalPlan.model_validate(data)
    assert (plan.queries, plan.sources, plan.lookback_days) == (["ml"], ["arxiv", "pubmed"], 7)
    for invalid in ({"sources": ["unknown"]}, {"queries": [" "]}, {"queries": ["x" * 121]}):
        with pytest.raises(ValidationError):
            GoalPlan.model_validate(data | invalid)


def test_paper_decision():
    base = dict(raw_relevance=95, summary_zh="摘要")
    PaperDecision.model_validate(base | {"tier": "daily_digest"})
    decision = dict(
        **base,
        tier="must_read",
        critic_passed=True,
        topic_fit=["方向"],
        key_results=["结果"],
        evidence=[dict(source_id="paper", page=2, locator="图1", observed="实验结果")],
        must_read_reason="直接回答研究问题",
    )
    assert PaperDecision.model_validate(decision).schema_version == 1
    for field in ("critic_passed", "topic_fit", "key_results", "evidence", "must_read_reason"):
        with pytest.raises(ValidationError, match="must_read"):
            PaperDecision.model_validate({k: v for k, v in decision.items() if k != field})


@pytest.fixture
def service(settings):
    with patch("app.services.llm_service.build_llm_semaphore", return_value=MagicMock()):
        return LlmService(settings, request_guard=Mock())


def response(status, **body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "http://ollama"))


@pytest.mark.parametrize("vision", [False, True])
def test_chat_routing(settings, service, vision):
    schema = GoalPlan.model_json_schema() if not vision else None
    images = ["data:image/png;base64,YWJj", "ZGVm"] if vision else None
    model = settings.minicpm_vision_model if vision else settings.minicpm_text_model
    reply = response(
        200,
        message={"content": '{"ok":true}'},
        model=model,
        prompt_eval_count=8,
        eval_count=3,
    )
    with patch("httpx.post", return_value=reply) as post:
        assert service._json_completion(
            "system",
            "prompt",
            images=images,
            json_schema=schema,
            max_tokens=100,
        ) == {"ok": True}
    user = {"role": "user", "content": "prompt"}
    if vision:
        user["images"] = ["YWJj", "ZGVm"]
    post.assert_called_once_with(
        settings.ollama_base_url + "/api/chat",
        trust_env=False,
        timeout=settings.ollama_timeout_seconds,
        json={
            "model": model,
            "messages": [{"role": "system", "content": "system"}, user],
            "format": schema or "json",
            "think": False,
            "stream": False,
            "keep_alive": "10m",
            "options": {
                "temperature": 0,
                "repeat_penalty": 1.08,
                "num_predict": 100,
                "num_ctx": 4096,
            },
        },
    )
    service._primary_semaphore.slot.assert_called_once()
    service._request_guard.assert_called_once()
    assert service.last_call_metadata == {
        "provider": "ollama",
        "requested_model": model,
        "model": model,
        "tokens": {"prompt_eval_count": 8, "eval_count": 3},
    }


@pytest.mark.parametrize(
    "failure,count",
    [
        (httpx.ConnectError("refused"), 2),
        (httpx.ReadTimeout("timeout"), 1),
        (httpx.RemoteProtocolError("closed"), 2),
        (response(500), 2),
        (response(400), 1),
        (response(200, message={"content": " "}), 1),
        (httpx.Response(204, request=httpx.Request("POST", "http://ollama")), 1),
    ],
)
def test_chat_failure(service, failure, count):
    with (
        patch("httpx.post", side_effect=[failure] * count) as post,
        pytest.raises(LlmUnavailableError),
    ):
        service._json_completion("system", "prompt", retries=1)
    assert post.call_count == count


def test_vision_requires_vision_model(service, settings):
    settings.minicpm_vision_model = " "
    check_llm_config(settings)
    with pytest.raises(LlmConfigurationError, match="MINICPM_VISION_MODEL"):
        service._create_completion("system", "prompt", images=["YQ=="])


def test_probe_models(settings):
    text, vision = settings.minicpm_text_model, settings.minicpm_vision_model
    with patch("httpx.get", return_value=response(200, models=[{"name": text}])) as get:
        assert probe_ollama_readiness(settings) == {
            "provider": "ollama",
            "text_model": text,
            "vision_model": vision,
        }
        get.assert_called_once_with(
            settings.ollama_base_url + "/api/tags", timeout=5, trust_env=False
        )
        with pytest.raises(LlmUnavailableError, match=vision):
            probe_ollama_readiness(settings, require_vision=True)
    with patch("httpx.get", return_value=response(200, models=[])), pytest.raises(
        LlmUnavailableError, match=text
    ):
        probe_ollama_readiness(settings)


def test_probe_connection_and_run_now(settings):
    with (
        patch("httpx.get", side_effect=httpx.ConnectError("refused")),
        patch.object(radar, "get_settings", return_value=settings),
        patch.object(radar, "request_scan") as scan,
    ):
        with pytest.raises(LlmUnavailableError, match="无法连接到 Ollama 服务"):
            probe_ollama_readiness(settings)
        with pytest.raises(HTTPException) as error:
            radar.run_now(Mock(), Mock())
    assert error.value.status_code == 503
    assert "无法连接到 Ollama 服务" in error.value.detail
    assert "refused" not in error.value.detail
    scan.assert_not_called()
def test_native_screening_preserves_long_identifiers(service):
    ids = ["a" * 40, "10.1234/a-long-doi-that-does-not-fit-in-32-characters"]
    papers = [PaperCandidate("test", key, "A title", [], "A short abstract", "") for key in ids]
    member = MemberContext(member_profile_id=17, open_id="local", research_direction="ML", keywords=["ML"])
    with patch.object(service, "_json_completion", return_value={"p1": 8, "p2": 93}) as call:
        result = service.screen_papers(papers, [member])
    assert set(result.per_member) == set(ids)
    assert result.ranked[0][0].external_id == ids[1]
    assert result.per_member[ids[1]] == {17: 93}
    assert call.call_args.kwargs["max_tokens"] < 200


def test_ollama_request_timeout_is_clamped_to_scan_deadline(settings):
    import time
    from contextlib import nullcontext
    from app.services.jobs import ScanTimeoutError

    # Configured timeout is 180s, but scan only has ~3.5s remaining.
    svc = LlmService(settings, deadline_monotonic=time.monotonic() + 3.5)
    svc._primary_semaphore = Mock()
    svc._primary_semaphore.slot.side_effect = lambda *, timeout=None: nullcontext()
    reply = response(200, message={"content": '{"ok": true}'})
    with patch("httpx.post", return_value=reply) as post:
        svc._json_completion("system", "prompt", retries=2)
    used_timeout = post.call_args.kwargs["timeout"]
    assert 0.1 < used_timeout <= 3.6
    assert svc._primary_semaphore.slot.call_args.kwargs["timeout"] <= 3.6

    # Once the scan deadline has elapsed, raises ScanTimeoutError without calling Ollama.
    expired = LlmService(settings, deadline_monotonic=time.monotonic() - 1.0)
    expired._primary_semaphore = Mock()
    with patch("httpx.post") as post, pytest.raises(ScanTimeoutError):
        expired._json_completion("system", "prompt", retries=2)
    post.assert_not_called()

