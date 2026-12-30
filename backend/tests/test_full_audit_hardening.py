"""Regression tests for full-repository audit hardening across security, LLM, Zotero and workers."""

from __future__ import annotations

import importlib.util
import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.workspace_settings import (
    clear_workspace_settings_cache,
    resolve_bundled_model_host,
    with_workspace_overrides,
)
from app.db.models import MemberProfile, Paper, ProfileEvent
from app.services import desktop_models, web_fetch
from app.services.daily_scan import DailyScanPreferences, preparation_slot
from app.services.desktop_reading import _extract_html_body_text
from app.services.hot_rankings import resolve_publisher
from app.services.llm_service import LlmUnavailableError, extract_json_object
from app.services.paper_decision import evaluate_paper_decision
from app.services.paper_reviews import model_configuration
from app.services.profile_learning import update_inferred_profile
from app.services.safe_http import (
    UnsafeUrlError,
    assert_public_http_url,
    fetch_public_http,
    is_blocked_ip,
    safe_article_url,
)
from app.services.zotero_client import ZoteroClient, ZoteroClientError


def test_safe_http_blocks_nat64_ipv4_mapped_multicast_and_percent_encoding() -> None:
    for blocked in (
        "64:ff9b::169.254.169.254",
        "64:ff9b:1::10.0.0.1",
        "::ffff:127.0.0.1",
        "::127.0.0.1",
        "ff02::1",
        "224.0.0.1",
    ):
        assert is_blocked_ip(ipaddress.ip_address(blocked)), f"Expected {blocked} to be blocked"
    assert not is_blocked_ip(ipaddress.ip_address("93.184.216.34"))
    assert safe_article_url("https://example.com%2f@127.0.0.1/") is None
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("https://example.com%2e127.0.0.1/", resolve=False)
    # Full-width dot IDNA normalization must fail closed on loopback.
    assert safe_article_url("http://127。0。0。1/admin") is None


def test_fetch_public_http_strips_sensitive_headers_on_cross_origin_redirect() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.url.host == "a.example.org":
            return httpx.Response(
                302,
                headers={"location": "https://b.example.org/final"},
            )
        return httpx.Response(200, content=b"ok")

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    with (
        patch("app.services.safe_http.assert_public_http_url", side_effect=lambda u, **_kw: u),
        patch("app.services.safe_http._assert_public_peer"),
        patch(
            "app.services.safe_http._client",
            side_effect=lambda _t: real_client(transport=transport, follow_redirects=False),
        ),
    ):
        response = fetch_public_http(
            "https://a.example.org/start",
            headers={
                "Authorization": "Bearer secret",
                "Cookie": "sid=123",
                "X-Custom": "keep",
            },
            timeout=5.0,
        )
    assert response.status_code == 200
    assert len(seen_headers) == 2
    assert "authorization" in seen_headers[0]
    assert "cookie" in seen_headers[0]
    assert "authorization" not in seen_headers[1]
    assert "cookie" not in seen_headers[1]
    assert seen_headers[1].get("x-custom") == "keep"


def test_web_fetch_firecrawl_fails_closed_on_unsafe_url_unless_allowlisted() -> None:
    cfg = Settings(
        _env_file=None,
        lab_firecrawl_enabled=True,
        lab_firecrawl_api_key=SecretStr("fc-test"),
        lab_firecrawl_split_horizon_hosts="",
    )
    called = False

    def fake_fc(*_a: object, **_kw: object) -> web_fetch.FetchedPage:
        nonlocal called
        called = True
        raise AssertionError("Firecrawl must not be called for blocked private URL")

    with (
        patch.object(web_fetch, "_fetch_firecrawl", side_effect=fake_fc),
        pytest.raises(web_fetch.FetchError),
    ):
        web_fetch.fetch_page("http://127.0.0.1/secret", settings=cfg)
    assert called is False


def test_proxy_relay_blocks_nat64_and_unterminated_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RELAY_ALLOWED_IPS", "127.0.0.1")
    monkeypatch.setenv("RELAY_BIND", "127.0.0.1")
    relay_path = Path(__file__).resolve().parents[2] / "deploy" / "searxng" / "proxy_relay.py"
    spec = importlib.util.spec_from_file_location("test_proxy_relay", relay_path)
    assert spec and spec.loader
    relay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay)

    assert relay._is_blocked_ip(ipaddress.ip_address("64:ff9b::127.0.0.1"))
    assert relay._is_blocked_ip(ipaddress.ip_address("::ffff:10.0.0.1"))
    assert relay._is_blocked_ip(ipaddress.ip_address("::169.254.169.254"))
    assert not relay._is_blocked_ip(ipaddress.ip_address("93.184.216.34"))


def test_single_user_host_allowlist_and_api_csp_and_validation_scrub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import main as main_module

    cfg = Settings(
        _env_file=None,
        app_env="production",
        single_user_mode=True,
        llm_provider="ollama",
        admin_frontend_url="http://127.0.0.1:3000",
        admin_api_token=SecretStr("a" * 32),
        admin_session_secret=SecretStr("b" * 32),
        admin_initial_password=SecretStr("c" * 16),
    )
    monkeypatch.setattr(main_module, "get_settings", lambda: cfg)
    test_app = main_module.create_app()

    client = TestClient(test_app, raise_server_exceptions=False)
    # Evil Host header is blocked even on GET in single-user mode.
    evil = client.get("/health", headers={"host": "evil.attacker.com"})
    assert evil.status_code == 400

    # Cross-site mutating request is blocked with 403.
    cross_site = client.post(
        "/api/member/auth/login",
        headers={"host": "127.0.0.1:8000", "sec-fetch-site": "cross-site"},
        json={},
    )
    assert cross_site.status_code == 403

    # Allowed loopback host succeeds and gets security headers.
    ok = client.get("/health", headers={"host": "127.0.0.1:8000"})
    assert ok.status_code == 200

    # Validation error responses scrub raw input echoes and set default API CSP.
    multi_client = TestClient(main_module.app, raise_server_exceptions=False)
    bad = multi_client.post(
        "/api/member/auth/login",
        json={"username": 12345, "password": ["super-secret-password"]},
    )
    assert bad.status_code == 422
    assert "super-secret-password" not in bad.text
    assert bad.headers.get("content-security-policy") == (
        "default-src 'none'; frame-ancestors 'self'"
    )


def test_bundled_model_host_file_dynamic_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_workspace_settings_cache()
    host_file = tmp_path / "runtime-model-host.txt"
    host_file.write_text("http://127.0.0.1:51234", encoding="utf-8")
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST_FILE", str(host_file))
    monkeypatch.setenv("PERSONARADAR_MODEL_ENGINE", "bundled")
    monkeypatch.setenv("PERSONARADAR_MODEL_HOST", "http://127.0.0.1:50000")

    assert resolve_bundled_model_host() == "http://127.0.0.1:51234"
    assert desktop_models._host() == "http://127.0.0.1:51234"

    base = Settings(
        _env_file=None,
        single_user_mode=True,
        desktop_managed=True,
        ollama_base_url="http://127.0.0.1:50000",
        workspace_settings_dir=tmp_path / "settings",
    )
    resolved = with_workspace_overrides(base)
    assert resolved.ollama_base_url == "http://127.0.0.1:51234"

    # Reject non-loopback tampered host file.
    host_file.write_text("http://10.0.0.1:11434", encoding="utf-8")
    clear_workspace_settings_cache()
    assert resolve_bundled_model_host() is None
    clear_workspace_settings_cache()


def test_desktop_reading_self_closing_svg_preserves_article_body() -> None:
    html_doc = (
        "<html><body><article><svg class='icon' />"
        "<p>Important research paragraph stays intact.</p></article></body></html>"
    )
    text = _extract_html_body_text(html_doc)
    assert "Important research paragraph stays intact." in text


def test_extract_json_object_handles_think_tag_in_json_string_and_leading_think() -> None:
    assert extract_json_object('<THINK>step 1</THINK>{"note": "a </think> b"}') == {
        "note": "a </think> b"
    }
    assert extract_json_object('{"note": "contains </think> literal"}') == {
        "note": "contains </think> literal"
    }
    with pytest.raises(ValueError, match="truncated inside <think>"):
        extract_json_object("<think>unterminated reasoning {\"a\": 1}")


def test_evaluate_paper_decision_distinguishes_uncheckable_cjk_vs_missing_english() -> None:
    paper = Paper(
        source="arxiv",
        external_id="2601.00001",
        title="Theoretical analysis of episodic memory",
        abstract="We prove convergence bounds for neural episodic memory networks.",
        authors=["A"],
        categories=["cs.LG"],
        published_at=datetime(2026, 1, 1, tzinfo=UTC),
        url="https://arxiv.org/abs/2601.00001",
    )
    profile = MemberProfile(
        id=1,
        primary_chat_id="c",
        open_id="ou",
        research_direction="情景记忆",
        keywords=["情景记忆"],
        negative_keywords=[],
        profile_data={},
    )
    cfg = Settings(_env_file=None, recommendation_threshold=65)

    class _DegradedLlm:
        def assess_paper_decision(self, _ctx: object) -> dict[str, object]:
            raise LlmUnavailableError("offline")

        def model_in_use(self) -> str:
            return "stub-model"

    # CJK-only direction term without English alias -> uncheckable -> capped at 72 (not 45).
    cjk_result = evaluate_paper_decision(
        _DegradedLlm(),  # type: ignore[arg-type]
        paper=paper,
        profile=profile,
        raw_relevance=88,
        summary_zh="论文研究神经网络情景记忆的收敛界。",
        core_method="情景记忆分析框架",
        key_results=[],
        reason="与研究方向相关。",
        profile_version="v1",
        settings=cfg,
        confirmed_directions=[{"name": "情景记忆", "keywords": ["情景记忆"]}],
    )
    # Checkable English term absent from paper -> capped at 45.
    en_result = evaluate_paper_decision(
        _DegradedLlm(),  # type: ignore[arg-type]
        paper=paper,
        profile=profile,
        raw_relevance=88,
        summary_zh="论文研究神经网络情景记忆的收敛界。",
        core_method="情景记忆分析框架",
        key_results=[],
        reason="与研究方向相关。",
        profile_version="v1",
        settings=cfg,
        confirmed_directions=[{"name": "Robotics", "keywords": ["quadruped locomotion"]}],
    )
    assert cjk_result["decision"]["raw_relevance"] == 72
    assert en_result["decision"]["raw_relevance"] == 45


def test_zotero_create_child_note_recovers_from_deleted_tombstone() -> None:
    settings = Settings(
        _env_file=None,
        zotero_mode="web",
        zotero_library_id="123",
        zotero_api_key=SecretStr("secret"),
    )
    calls: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.method == "POST" and len([c for c in calls if c[0] == "POST"]) == 1:
            return httpx.Response(412)
        if req.method == "GET":
            return httpx.Response(200, json={"data": {"itemType": "note", "deleted": True}})
        if req.method == "POST":
            return httpx.Response(200, json={"successful": {"0": {"key": "FRESH999"}}})
        return httpx.Response(404)

    client = ZoteroClient(
        settings, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    created_key = client.create_child_note(
        parent_item_key="PARENT11",
        note_html="<p>hello</p>",
        write_token="tok-1",
    )
    assert created_key == "FRESH999"


def test_zotero_verify_readback_reports_stale_target() -> None:
    settings = Settings(
        _env_file=None,
        zotero_mode="web",
        zotero_library_id="123",
        zotero_api_key=SecretStr("secret"),
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/items/PARENT11"):
            return httpx.Response(200, json={"data": {"collections": ["COL1"]}})
        if req.url.path.endswith("/items/NOTE1111"):
            return httpx.Response(
                200, json={"data": {"itemType": "note", "parentItem": "PARENT11", "deleted": True}}
            )
        return httpx.Response(404)

    client = ZoteroClient(
        settings, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ZoteroClientError) as exc_info:
        client.verify_readback(item_key="PARENT11", collection_key="COL1", note_key="NOTE1111")
    assert exc_info.value.code == "readback_mismatch"
    assert exc_info.value.stale_target == "note"
    assert exc_info.value.stale_definite is True


def test_celery_routes_and_retry_push_clears_both_keys() -> None:
    from app.workers import tasks
    from app.workers.celery_app import _build_beat_schedule

    cfg = Settings(_env_file=None, desktop_managed=True, single_user_mode=True)
    sched = _build_beat_schedule(cfg)
    assert sched["reconcile-topic-research"]["task"] == "research_radar.reconcile_topics"
    assert "cleanup-stale-records" in sched

    fake_redis = MagicMock()
    with (
        patch.object(tasks, "_redis", return_value=fake_redis),
        patch.object(tasks, "SessionLocal") as sess_cls,
    ):
        sess = MagicMock()
        sess.get.return_value = None
        sess_cls.return_value.__enter__.return_value = sess
        with pytest.raises(ValueError, match="does not exist"):
            tasks.retry_push("job-123")
    assert [call.args for call in fake_redis.delete.call_args_list] == [
        ("push_retry:job-123",),
        ("news_push_retry:job-123",),
    ]


def test_member_portal_profile_topics_and_profile_learning_deep_dive_recovery() -> None:
    from app.api.routes.member_portal import _profile_topics

    assert _profile_topics(
        {"explicit": {"directions": [{"name": "多模态"}, {"topic": "记忆机制"}, "图谱"]}},
        "explicit",
    ) == ["多模态", "记忆机制", "图谱"]

    now = datetime.now(UTC)

    class _FakeSession:
        def __init__(self, profile: MemberProfile, events: list[ProfileEvent]) -> None:
            self._p = profile
            self._e = events

        def get(self, model: object, pk: object) -> object:
            return self._p if model is MemberProfile and pk == 1 else None

        def scalars(self, _stmt: object) -> list[ProfileEvent]:
            return self._e

    profile = MemberProfile(
        id=1,
        primary_chat_id="c",
        open_id="ou",
        research_direction="",
        keywords=[],
        negative_keywords=[],
        profile_data={},
    )
    events = [
        ProfileEvent(
            member_profile_id=1,
            event_type="feedback_deep_dive",
            payload={"paper_id": 99, "topics": ["稀疏注意力"], "weight_delta": 0.4},
            created_at=now - timedelta(minutes=3),
        ),
        ProfileEvent(
            member_profile_id=1,
            event_type="feedback_not_relevant",
            payload={"paper_id": 99, "topics": ["稀疏注意力"], "weight_delta": 0.2},
            created_at=now - timedelta(minutes=2),
        ),
        ProfileEvent(
            member_profile_id=1,
            event_type="feedback_interested",
            payload={"paper_id": 99, "topics": ["稀疏注意力"], "weight_delta": 0.3},
            created_at=now - timedelta(minutes=1),
        ),
    ]
    data = update_inferred_profile(_FakeSession(profile, events), 1)  # type: ignore[arg-type]
    # Because the user changed back to interested, deep_dive weight (0.4) + interested (0.3) apply.
    weights = {item["name"]: item["weight"] for item in data["inferred"]["directions"]}
    assert weights["稀疏注意力"] >= 0.65


def test_daily_scan_preparation_slot_dst_safe_and_hot_rankings_idna_and_ollama_review_config() -> (
    None
):
    cfg = Settings(
        _env_file=None,
        desktop_managed=True,
        schedule_timezone="America/New_York",
    )
    prefs = DailyScanPreferences(enabled=True, time_of_day="00:10")
    # 2026-11-01 is US DST fall-back day; 23:45 EDT on 2026-10-31 is 25m before 00:10 EDT on 11-01.
    now = datetime(2026, 10, 31, 23, 45, tzinfo=ZoneInfo("America/New_York"))
    slot = preparation_slot(now, cfg, prefs)
    assert slot.date().isoformat() == "2026-11-01"

    # Overlong IDNA label must return None instead of crashing hot_rankings refresh.
    assert resolve_publisher(f"https://{'a' * 70}.example.com/post", {}) is None

    # Ollama minicpm_text_model changes must invalidate paper_reviews model_configuration.
    s1 = Settings(_env_file=None, llm_provider="ollama", minicpm_text_model="minicpm:a")
    s2 = Settings(_env_file=None, llm_provider="ollama", minicpm_text_model="minicpm:b")
    assert model_configuration(s1) != model_configuration(s2)
