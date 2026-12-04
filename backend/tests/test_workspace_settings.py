from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.zotero_client import ZoteroClient, ZoteroClientError
from app.workers import radar_tasks

BASE = "/api/member/workspace-settings"


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("WORKSPACE_SETTINGS_DIR", str(tmp_path))
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[require_member] = lambda: MemberPrincipal(1, "test", "test")
    try:
        yield TestClient(app)
    finally:
        get_settings.cache_clear()


def test_saved_model_is_used_by_new_scans(workspace, monkeypatch):
    data = {
        "provider": "openai",
        "base_url": "https://example.test/v1",
        "model": "scan-model",
        "api_key": "test-secret",
    }
    saved = workspace.put(BASE + "/model", json=data)
    assert saved.status_code == 200 and "test-secret" not in saved.text
    del data["api_key"]
    assert workspace.put(BASE + "/model", json=data).status_code == 200
    worker = Mock()
    monkeypatch.setattr("app.services.radar_scan.execute_scan", worker)
    radar_tasks.run_workspace_scan.run("scan")
    config = worker.call_args.args[1]
    assert config.openai_model == "scan-model"
    assert config.openai_api_key.get_secret_value() == "test-secret"
    data["base_url"] = "https://other.example/v1"
    assert workspace.post(BASE + "/model/test", json=data).status_code == 422
    assert workspace.put(BASE + "/model", json=data).status_code == 422


def test_mode_changes_and_secret_redaction(workspace):
    fields = {"mode": "web", "library_id": "456", "api_key": "web-test-secret"}
    result = workspace.put(BASE + "/zotero", json=fields)
    assert result.status_code == 200 and "web-test-secret" not in result.text
    assert get_settings().zotero_mode == "web"
    assert workspace.put(BASE + "/zotero", json={"mode": "local"}).status_code == 200
    assert get_settings().zotero_mode == "local"
    invalid = workspace.put(BASE + "/zotero", json={**fields, "api_key": "web-test-secret" * 50})
    assert invalid.status_code == 422 and "web-test-secret" not in invalid.text


def test_multi_user_has_no_settings_api(workspace, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    get_settings.cache_clear()
    assert TestClient(create_app()).get(BASE).status_code == 404


def test_zotero_9_read_only_even_with_old_credentials():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        assert request.method == "GET" and "Zotero-API-Key" not in request.headers
        if request.url.path == "/api/":
            return httpx.Response(200, headers={"X-Zotero-Version": "9.0.6"})
        return httpx.Response(200, json=[{"key": "A", "data": {"name": "Archive"}}])

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        api = ZoteroClient(
            Settings(zotero_mode="local"),
            http_client=http,
            local_server_id="old-server",
            local_api_key="old-key",
        )
        result = api.list_collections()
    assert result["can_read"] and not result["can_write"]
    assert result["reason_code"] == "unsupported_local_write"
    assert result["items"][0]["name"] == "Archive"
    assert calls == ["/api/", "/api/users/0/collections"]


def test_zotero_local_api_disabled():
    def handler(_):
        return httpx.Response(403, text="Local API is not enabled")

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as http,
        pytest.raises(ZoteroClientError) as err,
    ):
        ZoteroClient(Settings(zotero_mode="local"), http_client=http).list_collections()
    assert err.value.code == "local_api_disabled"
