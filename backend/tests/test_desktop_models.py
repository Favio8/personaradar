from contextlib import contextmanager
from unittest.mock import Mock

import httpx
import pytest

from app.core.config import Settings
from app.services import desktop_models as models


def test_pull_reuses_installed_model_and_confirms_tags(monkeypatch):
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST", "http://127.0.0.1:12345")
    before = {models.MODELS[0]}
    monkeypatch.setattr(models, "installed", Mock(side_effect=[before, set(models.MODELS)]))
    posted = []

    @contextmanager
    def stream(_method, _url, *, json):
        posted.append(json["model"])
        yield httpx.Response(
            200,
            request=httpx.Request("POST", "http://localhost/api/pull"),
            content=b'{"completed":5,"total":5}\n{"status":"success"}\n',
        )

    @contextmanager
    def client(**_options):
        yield Mock(stream=stream)

    monkeypatch.setattr(models.httpx, "Client", client)
    models._cancel.clear()
    models._pull()
    assert posted == [models.MODELS[1]]
    assert models._progress["phase"] == "complete"


def test_pause_does_not_fetch_and_failure_can_be_retried(monkeypatch):
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST", "http://127.0.0.1:12345")
    monkeypatch.setattr(models, "installed", lambda: set())
    models.pause()
    models._pull()
    assert models._progress["phase"] == "paused"
    models._cancel.clear()
    monkeypatch.setattr(models, "installed", Mock(side_effect=httpx.ConnectError("offline")))
    models._pull()
    assert models._progress["phase"] == "failed"
    assert "重试" in models._progress["detail"]
    assert models.status()["available"] is False


@pytest.mark.parametrize(
    ("detail", "code"),
    [
        ("this model requires a newer version of Ollama", "version"),
        ("write blob: no space left on device", "disk"),
        ("pull model manifest: file does not exist; model not found", "tag"),
        ("connection reset by peer", "network"),
    ],
)
def test_pull_reports_specific_failure_and_can_restart(monkeypatch, detail, code):
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST", "http://127.0.0.1:1111")
    monkeypatch.delenv("PERSONARADAR_MODEL_STORAGE", raising=False)
    monkeypatch.setattr(models, "installed", lambda: set())
    models._cancel.clear()

    def respond(req):
        return httpx.Response(200, json={"error": detail})

    transport = httpx.MockTransport(respond)
    client = httpx.Client(transport=transport)
    monkeypatch.setattr(models.httpx, "Client", lambda **_: client)
    models._pull()
    assert models._progress["error_code"] == code and models._progress["phase"] == "failed"


def test_configured_model_readiness_is_independent_of_official_downloads(monkeypatch):
    host = "http://127.0.0.1:7654"
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST", host)
    monkeypatch.setenv("PERSONARADAR_MODEL_ENGINE", "bundled")
    monkeypatch.setattr(models, "installed", lambda: {"custom-text"})
    settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        ollama_base_url=host,
        minicpm_text_model="custom-text",
        minicpm_vision_model="",
    )
    result = models.status(settings)
    assert (
        result["engine"] == "bundled"
        and result["configured_text_ready"]
        and result["configured_vision_ready"]
    )
    assert not any(item["installed"] for item in result["models"])
    settings.ollama_base_url = "http://different.example"
    assert models.status(settings)["configured_text_ready"] is None


def test_status_handles_missing_host_env_and_latest_tag_fallback(monkeypatch):
    monkeypatch.delenv("PERSONARADAR_MODEL_HOST", raising=False)
    missing = models.status(Settings(_env_file=None, llm_provider="ollama"))
    assert missing["available"] is False
    assert missing["models"] == []

    host = "http://127.0.0.1:7654"
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST", host)
    monkeypatch.setattr(models, "installed", lambda: {"custom-text:latest", "custom-vision:latest"})
    settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        ollama_base_url=host,
        minicpm_text_model="custom-text",
        minicpm_vision_model="custom-vision",
    )
    ready = models.status(settings)
    assert ready["available"] is True
    assert ready["configured_text_ready"] is True
    assert ready["configured_vision_ready"] is True

    pinned = Settings(
        _env_file=None,
        llm_provider="ollama",
        ollama_base_url=host,
        minicpm_text_model="custom-text:v2",
        minicpm_vision_model="",
    )
    assert models.status(pinned)["configured_text_ready"] is False
