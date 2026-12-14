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
    # Save WebDAV PDF strategy with secret redaction & password retention
    dav_res = workspace.put(
        BASE + "/zotero",
        json={
            **fields,
            "web_pdf_strategy": "webdav",
            "webdav_url": "https://app.koofr.net/dav/Koofr",
            "webdav_username": "reader@example.com",
            "webdav_password": "dav-super-secret-password",
        },
    )
    assert dav_res.status_code == 200 and "dav-super-secret-password" not in dav_res.text
    assert dav_res.json()["zotero_web_pdf_strategy"] == "webdav"
    assert dav_res.json()["zotero_webdav_url"] == "https://app.koofr.net/dav/Koofr/zotero"
    assert dav_res.json()["zotero_webdav_password_set"] is True
    assert get_settings().zotero_webdav_password.get_secret_value() == "dav-super-secret-password"
    # Reject non-HTTPS WebDAV URL
    bad_dav = workspace.put(
        BASE + "/zotero",
        json={
            **fields,
            "web_pdf_strategy": "webdav",
            "webdav_url": "http://app.koofr.net/dav/Koofr",
            "webdav_username": "reader@example.com",
        },
    )
    assert bad_dav.status_code == 422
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


def test_paper_source_credentials_persist_redact_clear_and_reach_worker(
    workspace, monkeypatch, tmp_path
):
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "env-s2-key")
    get_settings.cache_clear()

    saved = workspace.put(
        BASE + "/paper-sources",
        json={
            "semantic_scholar_api_key": "  s2-secret-123  ",
            "openalex_api_key": "oa-secret-456",
            "pubmed_api_key": "pm-secret-789",
            "crossref_mailto": "  researcher@university.edu  ",
        },
    )
    assert saved.status_code == 200
    for secret in ("s2-secret-123", "oa-secret-456", "pm-secret-789", "env-s2-key"):
        assert secret not in saved.text
    body = saved.json()
    assert body["semantic_scholar_key_set"] is True
    assert body["openalex_key_set"] is True
    assert body["pubmed_key_set"] is True
    assert body["crossref_mailto"] == "researcher@university.edu"

    # Worker picks up the saved paper source keys immediately.
    worker = Mock()
    monkeypatch.setattr("app.services.radar_scan.execute_scan", worker)
    radar_tasks.run_workspace_scan.run("scan")
    config = worker.call_args.args[1]
    assert config.semantic_scholar_api_key.get_secret_value() == "s2-secret-123"
    assert config.openalex_api_key.get_secret_value() == "oa-secret-456"
    assert config.pubmed_api_key.get_secret_value() == "pm-secret-789"
    assert config.crossref_mailto == "researcher@university.edu"

    # Updating only crossref_mailto preserves all previously saved API keys.
    mailto_only = workspace.put(
        BASE + "/paper-sources",
        json={"crossref_mailto": "lab@institute.org"},
    )
    assert mailto_only.status_code == 200
    assert mailto_only.json()["semantic_scholar_key_set"] is True
    assert mailto_only.json()["openalex_key_set"] is True
    assert mailto_only.json()["pubmed_key_set"] is True
    assert get_settings().semantic_scholar_api_key.get_secret_value() == "s2-secret-123"
    assert get_settings().crossref_mailto == "lab@institute.org"

    # Explicit clear overrides even an environment variable key.
    cleared = workspace.put(
        BASE + "/paper-sources",
        json={
            "clear_semantic_scholar_api_key": True,
            "clear_pubmed_api_key": True,
            "crossref_mailto": "",
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["semantic_scholar_key_set"] is False
    assert cleared.json()["openalex_key_set"] is True
    assert cleared.json()["pubmed_key_set"] is False
    assert cleared.json()["crossref_mailto"] == ""
    assert get_settings().semantic_scholar_api_key.get_secret_value() == ""
    assert get_settings().openalex_api_key.get_secret_value() == "oa-secret-456"
    assert get_settings().pubmed_api_key.get_secret_value() == ""

    # Corrupted non-string JSON values are ignored safely without crashing.
    (tmp_path / "paper_sources.json").write_text(
        '{"semantic_scholar_api_key": null, "openalex_api_key": 123, '
        '"crossref_mailto": "ok@uni.edu"}',
        encoding="utf-8",
    )
    recovered = get_settings()
    assert recovered.crossref_mailto == "ok@uni.edu"
    assert recovered.semantic_scholar_api_key.get_secret_value() == "env-s2-key"


def test_paper_source_validation_rejects_bad_inputs_without_echoing_secrets(workspace):
    # Simultaneous new key and clear flag
    both = workspace.put(
        BASE + "/paper-sources",
        json={
            "semantic_scholar_api_key": "secret-conflict-val",
            "clear_semantic_scholar_api_key": True,
        },
    )
    assert both.status_code == 422
    assert "secret-conflict-val" not in both.text

    # Internal space / non-ASCII / newline rejected without echoing
    bad_space = workspace.put(
        BASE + "/paper-sources",
        json={"openalex_api_key": "Bearer bad-space-secret"},
    )
    assert bad_space.status_code == 422
    assert "bad-space-secret" not in bad_space.text

    bad_non_ascii = workspace.put(
        BASE + "/paper-sources",
        json={"pubmed_api_key": "密钥-non-ascii"},
    )
    assert bad_non_ascii.status_code == 422
    assert "non-ascii" not in bad_non_ascii.text

    bad_email = workspace.put(
        BASE + "/paper-sources",
        json={"crossref_mailto": "not-an-email"},
    )
    assert bad_email.status_code == 422


def test_paper_source_probe_tests_draft_saved_cleared_and_errors(workspace, monkeypatch):
    seen_requests: list[tuple[str, dict[str, str], dict[str, object]]] = []

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def get(self, url: str, params=None, headers=None):
            seen_requests.append((url, dict(headers or {}), dict(params or {})))
            req = httpx.Request("GET", url)
            if "semanticscholar.org" in url:
                key = (headers or {}).get("x-api-key")
                if key == "bad-s2-key":
                    return httpx.Response(403, request=req)
                if key == "rate-limited":
                    return httpx.Response(429, request=req)
                return httpx.Response(
                    200, json={"paperId": "p1", "title": "Attention"}, request=req
                )
            if "openalex.org" in url:
                auth = (headers or {}).get("Authorization", "")
                if auth == "Bearer bad-oa":
                    return httpx.Response(401, request=req)
                return httpx.Response(200, json={"results": [{"id": "W1"}]}, request=req)
            if "ncbi.nlm.nih.gov" in url:
                key = (params or {}).get("api_key")
                if key == "bad-pm-400":
                    return httpx.Response(400, text='{"error":"API key invalid"}', request=req)
                if key == "bad-pm-200":
                    return httpx.Response(200, json={"error": "API key invalid"}, request=req)
                return httpx.Response(200, json={"esearchresult": {"idlist": ["1"]}}, request=req)
            if "crossref.org" in url:
                return httpx.Response(200, json={"message": {"items": []}}, request=req)
            raise AssertionError(url)

    monkeypatch.setattr("app.api.routes.workspace_settings.httpx.Client", FakeClient)

    # Test unsaved draft Semantic Scholar key
    res = workspace.post(
        BASE + "/paper-sources/test",
        json={"source": "semantic_scholar", "semantic_scholar_api_key": "draft-s2"},
    )
    assert res.status_code == 200
    assert res.json()["mode"] == "keyed"
    assert "draft-s2" not in res.text
    assert seen_requests[-1][1].get("x-api-key") == "draft-s2"

    # Bad Semantic Scholar key -> 422 without leaking secret
    bad = workspace.post(
        BASE + "/paper-sources/test",
        json={"source": "semantic_scholar", "semantic_scholar_api_key": "bad-s2-key"},
    )
    assert bad.status_code == 422
    assert "bad-s2-key" not in bad.text

    # OpenAlex with key + mailto
    oa = workspace.post(
        BASE + "/paper-sources/test",
        json={
            "source": "openalex",
            "openalex_api_key": "good-oa",
            "crossref_mailto": "me@lab.edu",
        },
    )
    assert oa.status_code == 200
    assert oa.json()["mode"] == "keyed"
    assert seen_requests[-1][1]["Authorization"] == "Bearer good-oa"
    assert "mailto:me@lab.edu" in seen_requests[-1][1]["User-Agent"]

    # PubMed invalid key via HTTP 400 and HTTP 200 error payload — never leaks key
    pm400 = workspace.post(
        BASE + "/paper-sources/test",
        json={"source": "pubmed", "pubmed_api_key": "bad-pm-400"},
    )
    assert pm400.status_code == 422
    assert "bad-pm-400" not in pm400.text

    pm200 = workspace.post(
        BASE + "/paper-sources/test",
        json={"source": "pubmed", "pubmed_api_key": "bad-pm-200"},
    )
    assert pm200.status_code == 422
    assert "bad-pm-200" not in pm200.text

    # Crossref polite pool vs public
    cr = workspace.post(
        BASE + "/paper-sources/test",
        json={"source": "crossref", "crossref_mailto": "me@lab.edu"},
    )
    assert cr.status_code == 200
    assert cr.json()["mode"] == "polite"
    assert "me@lab.edu" in cr.json()["detail"]


def test_webdav_test_binds_stored_password_to_saved_url(workspace, monkeypatch):
    fields = {"mode": "web", "library_id": "456", "api_key": "web-test-secret"}
    saved = workspace.put(
        BASE + "/zotero",
        json={
            **fields,
            "web_pdf_strategy": "webdav",
            "webdav_url": "https://app.koofr.net/dav/Koofr",
            "webdav_username": "reader@example.com",
            "webdav_password": "dav-stored-secret",
        },
    )
    assert saved.status_code == 200

    seen: list[tuple[str, str, str]] = []

    class FakeWebDAVClient:
        def __init__(self, candidate: Settings):
            seen.append(
                (
                    candidate.zotero_webdav_url,
                    candidate.zotero_webdav_username,
                    candidate.zotero_webdav_password.get_secret_value(),
                )
            )
            self.base_url = candidate.zotero_webdav_url

        def test_connection(self) -> dict[str, str]:
            return {"detail": "ok", "resolved_url": self.base_url}

    monkeypatch.setattr("app.services.zotero_webdav.ZoteroWebDAVClient", FakeWebDAVClient)

    # Attacker-controlled URL without explicit password must NEVER receive the stored password.
    exfil = workspace.post(
        BASE + "/zotero/webdav/test",
        json={"webdav_url": "https://attacker.example/dav"},
    )
    assert exfil.status_code == 422
    assert "dav-stored-secret" not in exfil.text
    assert seen == []

    # Invalid / non-HTTPS URL or empty username fails 422 before touching WebDAV client.
    assert (
        workspace.post(
            BASE + "/zotero/webdav/test",
            json={"webdav_url": "http://app.koofr.net/dav/Koofr"},
        ).status_code
        == 422
    )
    assert (
        workspace.post(
            BASE + "/zotero/webdav/test",
            json={"webdav_username": ""},
        ).status_code
        == 422
    )
    assert seen == []

    # Same normalized URL may reuse stored password.
    same_url = workspace.post(
        BASE + "/zotero/webdav/test",
        json={"webdav_url": "app.koofr.net/dav/Koofr/"},
    )
    assert same_url.status_code == 200
    assert seen[-1] == (
        "https://app.koofr.net/dav/Koofr/zotero",
        "reader@example.com",
        "dav-stored-secret",
    )

    # Different URL succeeds when a new password is explicitly supplied.
    explicit = workspace.post(
        BASE + "/zotero/webdav/test",
        json={
            "webdav_url": "https://dav.jianguoyun.com/dav",
            "webdav_username": "other@example.com",
            "webdav_password": "new-explicit-password",
        },
    )
    assert explicit.status_code == 200
    assert "new-explicit-password" not in explicit.text
    assert seen[-1] == (
        "https://dav.jianguoyun.com/dav/zotero",
        "other@example.com",
        "new-explicit-password",
    )


def test_webdav_test_rejects_env_password_without_saved_url(workspace, monkeypatch):
    monkeypatch.setenv("ZOTERO_WEBDAV_PASSWORD", "env-only-dav-secret")
    get_settings.cache_clear()

    called = False

    class NeverCalledClient:
        def __init__(self, _candidate: Settings):
            nonlocal called
            called = True

    monkeypatch.setattr("app.services.zotero_webdav.ZoteroWebDAVClient", NeverCalledClient)

    res = workspace.post(
        BASE + "/zotero/webdav/test",
        json={
            "webdav_url": "https://attacker.example/dav",
            "webdav_username": "reader@example.com",
        },
    )
    assert res.status_code == 422
    assert "env-only-dav-secret" not in res.text
    assert not called


def test_workspace_overrides_validate_pydantic_fields_and_cache_by_mtime(
    tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from app.core.workspace_settings import (
        clear_workspace_settings_cache,
        save_section,
        with_workspace_overrides,
        write_workspace_preferences,
    )

    clear_workspace_settings_cache()
    base = Settings(_env_file=None, single_user_mode=True, workspace_settings_dir=tmp_path)

    # Invalid Literal overrides are rejected by Pydantic validation while valid fields apply.
    (tmp_path / "zotero.json").write_text(
        '{"zotero_mode": "bogus_mode", "zotero_web_pdf_strategy": "bogus_strategy", '
        '"zotero_library_id": "999"}',
        encoding="utf-8",
    )
    (tmp_path / "model.json").write_text(
        '{"llm_provider": "invalid_provider", "openai_model": "valid-model"}',
        encoding="utf-8",
    )
    resolved = with_workspace_overrides(base)
    assert resolved.zotero_mode == base.zotero_mode
    assert resolved.zotero_web_pdf_strategy == base.zotero_web_pdf_strategy
    assert resolved.zotero_library_id == "999"
    assert resolved.llm_provider == base.llm_provider
    assert resolved.openai_model == "valid-model"

    # Repeated calls hit the (mtime_ns, size) cache without re-reading unchanged files.
    read_calls = 0
    real_read_text = Path.read_text

    def counting_read_text(self: Path, *args, **kwargs) -> str:
        nonlocal read_calls
        if self.parent == tmp_path:
            read_calls += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    assert with_workspace_overrides(base).openai_model == "valid-model"
    assert read_calls == 0

    # Writing via save_section invalidates cache immediately.
    save_section(base, "model", {"openai_model": "updated-model"})
    assert with_workspace_overrides(base).openai_model == "updated-model"
    assert read_calls == 1

    # Concurrent writes to the same section serialize cleanly without corruption.
    def write_i(idx: int) -> None:
        write_workspace_preferences(base, "model", {"openai_model": f"model-{idx}"})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write_i, range(12)))
    final_model = with_workspace_overrides(base).openai_model
    assert final_model.startswith("model-")
    clear_workspace_settings_cache()


def test_public_settings_exposes_feishu_status_and_redacts_secrets(workspace, monkeypatch):
    monkeypatch.setenv("FEISHU_APP_SECRET", "env-feishu-app-secret")
    monkeypatch.setenv("FEISHU_WEBHOOK_SIGNING_SECRET", "env-feishu-hook-secret")
    monkeypatch.setattr("app.api.routes.workspace_settings.is_feishu_worker_online", lambda: True)
    get_settings.cache_clear()

    res = workspace.get(BASE)
    assert res.status_code == 200
    assert "env-feishu-app-secret" not in res.text
    assert "env-feishu-hook-secret" not in res.text
    body = res.json()
    assert body["feishu_notification_mode"] == "off"
    assert body["feishu_domain"] == "feishu"
    assert body["feishu_app_secret_set"] is True
    assert body["feishu_webhook_signing_secret_set"] is True
    assert body["feishu_worker_online"] is False
    assert body["feishu_meta"]["auth_source"] == "none"
    assert "feishu_app_secret" not in body
    assert "feishu_webhook_signing_secret" not in body

    monkeypatch.setenv("FEISHU_NOTIFICATION_MODE", "app")
    get_settings.cache_clear()
    app_res = workspace.get(BASE)
    assert app_res.status_code == 200
    assert app_res.json()["feishu_worker_online"] is True


