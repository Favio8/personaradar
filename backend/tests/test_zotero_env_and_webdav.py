"""Tests for local Zotero environment probe, WebDAV attachment sync, and PaperAnalysis safety."""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.services.llm_service import LlmService, MemberContext, PaperCandidate
from app.services.zotero_client import ZoteroClientError, pdf_filename_for_paper
from app.services.zotero_env import (
    build_mismatch_warning,
    clear_diagnostics_cache,
    read_local_zotero_sync_prefs,
)
from app.services.zotero_webdav import (
    ZoteroWebDAVClient,
    build_zotero_webdav_prop,
    build_zotero_webdav_zip,
    normalize_webdav_base_url,
)


def test_read_local_zotero_sync_prefs_detects_webdav_without_reading_secrets(tmp_path: Path):
    profile = tmp_path / "abc.default"
    profile.mkdir()
    (profile / "prefs.js").write_text(
        '\n'.join(
            [
                'user_pref("extensions.zotero.sync.storage.protocol", "webdav");',
                'user_pref("extensions.zotero.sync.storage.url", "app.koofr.net/dav/Koofr");',
                'user_pref("extensions.zotero.sync.storage.username", "secret@example.com");',
                'user_pref("extensions.zotero.httpServer.localAPI.enabled", true);',
            ]
        ),
        encoding="utf-8",
    )
    prefs = read_local_zotero_sync_prefs([tmp_path])
    assert prefs["desktop_sync_protocol"] == "webdav"
    assert prefs["desktop_webdav_host"] == "app.koofr.net/dav/Koofr"
    assert prefs["local_api_pref_enabled"] is True
    assert "secret@example.com" not in str(prefs)

    # Disabled file sync
    (profile / "prefs.js").write_text(
        'user_pref("extensions.zotero.sync.storage.enabled", false);\n', encoding="utf-8"
    )
    disabled = read_local_zotero_sync_prefs([tmp_path])
    assert disabled["desktop_sync_protocol"] == "disabled"
    assert disabled["desktop_webdav_host"] is None


def test_mismatch_warning_only_fires_when_web_zotero_storage_conflicts():
    warn_local_ok = build_mismatch_warning(
        mode="web",
        web_pdf_strategy="zotero_storage",
        desktop_sync_protocol="webdav",
        desktop_webdav_host="app.koofr.net/dav/Koofr",
        local_write_supported=True,
        local_version="10.0.8",
    )
    assert warn_local_ok is not None
    assert "WebDAV" in warn_local_ok and "10.0.8" in warn_local_ok

    # No warning when using local mode, webdav strategy, or linked_url
    assert (
        build_mismatch_warning(
            mode="local",
            web_pdf_strategy="zotero_storage",
            desktop_sync_protocol="webdav",
            desktop_webdav_host="app.koofr.net/dav/Koofr",
            local_write_supported=True,
            local_version="10.0.8",
        )
        is None
    )
    for safe_strategy in ("webdav", "linked_url", "skip"):
        assert (
            build_mismatch_warning(
                mode="web",
                web_pdf_strategy=safe_strategy,
                desktop_sync_protocol="webdav",
                desktop_webdav_host="app.koofr.net/dav/Koofr",
                local_write_supported=True,
                local_version="10.0.8",
            )
            is None
        )
    clear_diagnostics_cache()


def test_normalize_webdav_url_validates_https_and_ssrf():
    assert (
        normalize_webdav_base_url("app.koofr.net/dav/Koofr/")
        == "https://app.koofr.net/dav/Koofr/zotero"
    )
    assert (
        normalize_webdav_base_url("https://dav.jianguoyun.com/dav/zotero/")
        == "https://dav.jianguoyun.com/dav/zotero"
    )
    for bad in (
        "",
        "http://app.koofr.net/dav/Koofr",
        "https://user:pass@app.koofr.net/dav/Koofr",
        "https://127.0.0.1/dav",
        "https://192.168.1.10/dav",
        "https://app.koofr.net/dav?x=1",
    ):
        with pytest.raises(ZoteroClientError):
            normalize_webdav_base_url(bad)


def test_webdav_client_uploads_verifies_and_rolls_back_on_error():
    store: dict[str, bytes] = {}
    dir_created = False
    fail_prop = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal dir_created
        assert req.headers.get("Authorization", "").startswith("Basic ")
        path = req.url.path
        if req.method == "PROPFIND" and path.endswith("/zotero/"):
            return httpx.Response(207 if dir_created else 404)
        if req.method == "MKCOL" and path.endswith("/zotero/"):
            dir_created = True
            return httpx.Response(201)
        if req.method == "PUT":
            if not dir_created:
                return httpx.Response(404)
            if fail_prop and path.endswith(".prop"):
                return httpx.Response(507)
            store[path] = req.content
            return httpx.Response(201)
        if req.method == "GET":
            if path in store:
                return httpx.Response(200, content=store[path])
            return httpx.Response(404)
        if req.method == "DELETE":
            store.pop(path, None)
            return httpx.Response(204)
        raise AssertionError(f"Unexpected WebDAV request: {req.method} {req.url}")

    settings = Settings(
        _env_file=None,
        zotero_mode="web",
        zotero_web_pdf_strategy="webdav",
        zotero_webdav_url="https://app.koofr.net/dav/Koofr",
        zotero_webdav_username="reader@example.com",
        zotero_webdav_password=SecretStr("app-password"),
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = ZoteroWebDAVClient(settings, http_client=http)
        tested = client.test_connection()
        assert "app.koofr.net" in tested["detail"] and dir_created

        pdf_bytes = b"%PDF-1.7\nsynthetic paper bytes"
        checksum = hashlib.md5(pdf_bytes, usedforsecurity=False).hexdigest()
        client.upload_attachment(
            key="TNBJF9LN",
            filename="Suhail_2026_Project_Spear.pdf",
            body=pdf_bytes,
            checksum=checksum,
        )
        assert client.attachment_matches("TNBJF9LN", checksum)
        zip_raw = store["/dav/Koofr/zotero/TNBJF9LN.zip"]
        with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
            assert zf.namelist() == ["Suhail_2026_Project_Spear.pdf"]
            assert zf.read("Suhail_2026_Project_Spear.pdf") == pdf_bytes
        prop_raw = store["/dav/Koofr/zotero/TNBJF9LN.prop"].decode("utf-8")
        assert f"<hash>{checksum}</hash>" in prop_raw

        # Failure while writing .prop rolls back the orphan .zip
        fail_prop = True
        with pytest.raises(ZoteroClientError) as err:
            client.upload_attachment(
                key="ORPHAN99",
                filename="Paper.pdf",
                body=pdf_bytes,
                checksum=checksum,
            )
        assert err.value.code == "webdav_quota"
        assert "/dav/Koofr/zotero/ORPHAN99.zip" not in store


def test_pdf_filename_for_paper_sanitizes_safely():
    from app.db.models import Paper

    p = Paper(
        title='Project Spear: An AI-Powered "Digital/Memory" Assistant <v2>',
        authors=["Muhammed Suhail TS", "Other Author"],
        published_at=datetime(2026, 3, 1, tzinfo=UTC),
    )
    name = pdf_filename_for_paper(p)
    assert name.endswith(".pdf")
    assert "2026" in name and "Project_Spear" in name
    assert not any(ch in name for ch in '<>:"/\\|?*')

    # Non-ASCII only paper safely falls back to full-text.pdf
    cn = Paper(title="中文论文标题", authors=["张三"], published_at=None)
    assert pdf_filename_for_paper(cn) == "full-text.pdf"


def test_build_zip_and_prop_helpers():
    z = build_zotero_webdav_zip("a.pdf", b"%PDF-1.4")
    with zipfile.ZipFile(io.BytesIO(z)) as zf:
        assert zf.read("a.pdf") == b"%PDF-1.4"
    p = build_zotero_webdav_prop("AABBCCDD11223344AABBCCDD11223344", 1700000000000)
    assert b"<mtime>1700000000000</mtime>" in p
    assert b"<hash>aabbccdd11223344aabbccdd11223344</hash>" in p


def test_analyze_paper_recovers_from_empty_match_reason(monkeypatch):
    settings = Settings(_env_file=None, llm_provider="ollama", single_user_mode=True)
    llm = LlmService(settings)
    monkeypatch.setattr(
        llm,
        "_summarize_candidate",
        lambda *_a, **_kw: {
            "summary_zh": "论文提出一种新的推理加速框架。",
            "contributions": ["减少解码延迟"],
            "method": "分层缓存调度",
            "limitations": "",
            "keywords": ["LLM"],
        },
    )
    monkeypatch.setattr(
        llm,
        "_json_completion",
        Mock(return_value={"score": 30, "reason": "", "matched_keywords": []}),
    )
    paper = PaperCandidate(
        source="crossref",
        external_id="10.53941/aieng.2026.100024",
        title="Fast Inference",
        abstract="We accelerate LLM decoding.",
        authors=["Alice"],
        categories=["cs.AI"],
        published_at=datetime(2026, 12, 10, tzinfo=UTC),
        url="https://example.org/paper",
    )
    member = MemberContext(
        member_profile_id=1,
        open_id="reader",
        name="Reader",
        research_direction="LLM memory",
        keywords=["LLM", "memory"],
    )
    result = llm.analyze_paper(paper, [member])
    assert len(result.matches) == 1
    assert len(result.matches[0].reason) >= 1


def _webdav_settings() -> Settings:
    return Settings(
        _env_file=None,
        zotero_mode="web",
        zotero_web_pdf_strategy="webdav",
        zotero_webdav_url="https://app.koofr.net/dav/Koofr",
        zotero_webdav_username="reader@example.com",
        zotero_webdav_password=SecretStr("app-password"),
    )


def test_webdav_request_resolves_dns_before_opening_connection(monkeypatch):
    from app.services import zotero_webdav
    from app.services.safe_http import UnsafeUrlError

    checked: list[tuple[str, bool, bool]] = []

    def fake_assert_public(url: str, *, resolve: bool = True, trust_env: bool = True) -> str:
        checked.append((url, resolve, trust_env))
        if resolve:
            raise UnsafeUrlError("不允许订阅内网或本机地址")
        return url

    def fail_if_client_opened(*_args, **_kwargs):
        raise AssertionError("httpx.Client must not open before pre-DNS SSRF check passes")

    monkeypatch.setattr(zotero_webdav, "assert_public_http_url", fake_assert_public)
    monkeypatch.setattr(zotero_webdav.httpx, "Client", fail_if_client_opened)

    client = ZoteroWebDAVClient(_webdav_settings())
    with pytest.raises(ZoteroClientError) as err:
        client.ensure_zotero_directory()
    assert err.value.code == "webdav_invalid_url"
    assert any(resolve is True and trust_env is True for _, resolve, trust_env in checked)


@pytest.mark.parametrize("status_code", [200, 201, 204, 207])
def test_webdav_request_fails_closed_on_closed_connection_peer_error(monkeypatch, status_code: int):
    from app.services import zotero_webdav
    from app.services.safe_http import ClosedConnectionPeerError

    class FakeStreamResponse:
        def __init__(self) -> None:
            self.status_code = status_code
            self.headers = httpx.Headers({})
            self.request = httpx.Request("PROPFIND", "https://app.koofr.net/dav/Koofr/zotero/")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self):
            yield b"ok"

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, *_args, **_kwargs):
            return FakeStreamResponse()

    monkeypatch.setattr(zotero_webdav, "assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr(
        zotero_webdav,
        "assert_public_peer",
        Mock(side_effect=ClosedConnectionPeerError("closed")),
    )
    monkeypatch.setattr(zotero_webdav.httpx, "Client", FakeClient)

    client = ZoteroWebDAVClient(_webdav_settings())
    with pytest.raises(ZoteroClientError) as err:
        client._request("PROPFIND", "https://app.koofr.net/dav/Koofr/zotero/")
    assert err.value.code == "webdav_invalid_url"
    assert "无法验证" in err.value.message


def test_webdav_request_enforces_bounded_response_size(monkeypatch):
    from app.services import zotero_webdav

    read_chunks = 0

    class FakeStreamResponse:
        def __init__(self, *, headers: dict[str, str], chunks: list[bytes]) -> None:
            self.status_code = 200
            self.headers = httpx.Headers(headers)
            self.request = httpx.Request("GET", "https://app.koofr.net/dav/Koofr/zotero/A1B2C3D4.prop")
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self):
            nonlocal read_chunks
            for chunk in self._chunks:
                read_chunks += 1
                yield chunk

    responses: list[FakeStreamResponse] = []

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, *_args, **_kwargs):
            return responses.pop(0)

    monkeypatch.setattr(zotero_webdav, "assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr(zotero_webdav, "assert_public_peer", lambda *_a, **_kw: None)
    monkeypatch.setattr(zotero_webdav.httpx, "Client", FakeClient)

    client = ZoteroWebDAVClient(_webdav_settings())

    # 1. Oversized Content-Length header rejected before reading body.
    responses.append(
        FakeStreamResponse(
            headers={"Content-Length": str(zotero_webdav._MAX_RESPONSE_BYTES + 1)},
            chunks=[b"never-read"],
        )
    )
    with pytest.raises(ZoteroClientError) as err_header:
        client._request("GET", "https://app.koofr.net/dav/Koofr/zotero/A1B2C3D4.prop")
    assert err_header.value.code == "webdav_error"
    assert "响应体过大" in err_header.value.message
    assert read_chunks == 0

    # 2. Chunked response exceeding 1 MiB aborts early without reading further chunks.
    responses.append(
        FakeStreamResponse(
            headers={},
            chunks=[b"x" * (512 * 1024), b"y" * (512 * 1024), b"z", b"never-reached"],
        )
    )
    with pytest.raises(ZoteroClientError) as err_stream:
        client._request("GET", "https://app.koofr.net/dav/Koofr/zotero/A1B2C3D4.prop")
    assert err_stream.value.code == "webdav_error"
    assert "响应体过大" in err_stream.value.message
    assert read_chunks == 3

    # 3. Normal small response succeeds cleanly.
    prop_body = (
        b'<properties version="1">'
        b"<hash>aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa</hash>"
        b"</properties>"
    )
    responses.append(
        FakeStreamResponse(
            headers={"Content-Type": "application/xml", "Content-Encoding": "gzip"},
            chunks=[prop_body],
        )
    )
    resp = client._request("GET", "https://app.koofr.net/dav/Koofr/zotero/A1B2C3D4.prop")
    assert resp.status_code == 200
    assert "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" in resp.text
    assert "content-encoding" not in resp.headers


def test_zotero_env_handles_malformed_port_and_vanished_prefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.zotero_env import _sanitize_webdav_host

    assert _sanitize_webdav_host("https://dav.example.com:99999/dav") is None
    assert _sanitize_webdav_host("dav.example.com:notaport/dav") is None
    assert _sanitize_webdav_host("https://dav.example.com:8443/dav/") == "dav.example.com:8443/dav"

    bad_profile = tmp_path / "vanished.default"
    good_profile = tmp_path / "good.default"
    bad_profile.mkdir()
    good_profile.mkdir()
    bad_prefs = bad_profile / "prefs.js"
    good_prefs = good_profile / "prefs.js"
    bad_prefs.write_text('user_pref("extensions.zotero.sync.storage.protocol", "zotero");\n')
    good_prefs.write_text(
        'user_pref("extensions.zotero.sync.storage.protocol", "webdav");\n'
        'user_pref("extensions.zotero.sync.storage.url", "https://dav.example.com/dav");\n'
    )

    real_stat = Path.stat

    # Case 1: bad_prefs raises OSError during is_file() regardless of directory order.
    def flaky_stat_immediate(self: Path, *args, **kwargs):
        if self == bad_prefs:
            raise OSError("file vanished")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat_immediate)
    result = read_local_zotero_sync_prefs([tmp_path])
    assert result["desktop_sync_protocol"] == "webdav"
    assert result["desktop_webdav_host"] == "dav.example.com/dav"

    # Case 2: bad_prefs exists during is_file() then vanishes before mtime sort.
    bad_calls = 0

    def flaky_stat_after_discover(self: Path, *args, **kwargs):
        nonlocal bad_calls
        if self == bad_prefs:
            bad_calls += 1
            if bad_calls > 1:
                raise OSError("file vanished before sort")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat_after_discover)
    result_after_discover = read_local_zotero_sync_prefs([tmp_path])
    assert result_after_discover["desktop_sync_protocol"] == "webdav"
    assert result_after_discover["desktop_webdav_host"] == "dav.example.com/dav"


def test_build_zotero_webdav_zip_strips_directory_components() -> None:
    for raw_name, expected in (
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\Alice\\Documents\\paper.pdf", "paper.pdf"),
        ("nested/dir/study.pdf", "study.pdf"),
        ("..", "paper.pdf"),
        ("", "paper.pdf"),
    ):
        archive = build_zotero_webdav_zip(raw_name, b"%PDF-1.4")
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            assert zf.namelist() == [expected]
            assert zf.read(expected) == b"%PDF-1.4"

