from __future__ import annotations

import base64
import hmac
import json
import socket
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings, get_settings
from app.core.workspace_settings import clear_workspace_settings_cache
from app.main import create_app
from app.services import feishu_qr_connect as qr
from app.services.desktop_delivery import (
    SECTION as DELIVERY_SECTION,
)
from app.services.desktop_delivery import (
    DeliveryPreferences,
    read_delivery,
    read_feishu_meta,
)
from app.services.feishu_service import FeishuApiError
from app.services.safe_http import ClosedConnectionPeerError, UnsafeUrlError

BASE = "/api/member/workspace-settings"
VALID_FEISHU_WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/a1b2c3d4-e5f6-7890-abcd-ef1234567890"
VALID_LARK_WEBHOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/11112222-3333-4444-5555-666677778888"


class FakeRedis:
    """Minimal in-memory Redis double verifying key names, TTLs and compare-and-delete."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str, *, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ttls[key] = ex
        return True

    def delete(self, key: str) -> int:
        existed = key in self.data
        self.data.pop(key, None)
        self.ttls.pop(key, None)
        return 1 if existed else 0

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int:
        assert numkeys == 1 and "DEL" in script
        key, expected = keys_and_args[0], keys_and_args[1]
        if self.data.get(key) == expected:
            return self.delete(key)
        return 0


class FailingRedis:
    def get(self, _key: str) -> None:
        raise ConnectionError("redis down")

    def set(self, _key: str, _value: str, **_kwargs: Any) -> None:
        raise ConnectionError("redis down")

    def delete(self, _key: str) -> None:
        raise ConnectionError("redis down")

    def eval(self, *_args: Any, **_kwargs: Any) -> None:
        raise ConnectionError("redis down")


class FakeFeishuSender:
    def __init__(
        self, *, message_id: str = "om_test_msg_1", fail_with: Exception | None = None
    ) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.message_id = message_id
        self.fail_with = fail_with

    def send_card_to_user(
        self, open_id: str, card: dict[str, object], *, request_id: str | None = None
    ) -> str | None:
        self.calls.append((open_id, card))
        if self.fail_with is not None:
            raise self.fail_with
        return self.message_id


@pytest.fixture(autouse=True)
def _isolate_qr_store_and_redis(monkeypatch):
    qr.reset_qr_session_store()
    # Default to fast in-memory fallback so unit tests never block on local Redis TCP timeouts.
    monkeypatch.setattr(qr, "_get_redis_client", lambda: FailingRedis())
    monkeypatch.setattr("app.api.routes.workspace_settings.is_feishu_worker_online", lambda: False)
    clear_workspace_settings_cache()
    yield
    qr.reset_qr_session_store()
    clear_workspace_settings_cache()


@pytest.fixture
def public_dns(monkeypatch):
    def _fake_getaddrinfo(host: str, port: int, *_args: Any, **_kwargs: Any):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    # Clear proxy env vars so DNS resolution tests are deterministic on proxied developer machines.
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def settings_dir(tmp_path):
    return Settings(
        _env_file=None,
        single_user_mode=True,
        workspace_settings_dir=tmp_path,
    )


@pytest.fixture
def workspace(monkeypatch, tmp_path, public_dns):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("WORKSPACE_SETTINGS_DIR", str(tmp_path))
    for var in (
        "FEISHU_NOTIFICATION_MODE",
        "FEISHU_DOMAIN",
        "FEISHU_APP_ID",
        "FEISHU_APP_SECRET",
        "FEISHU_RECIPIENT_OPEN_ID",
        "FEISHU_WEBHOOK_URL",
        "FEISHU_WEBHOOK_SIGNING_SECRET",
        "TOPIC_SEARCH_PROXY",
    ):
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[require_member] = lambda: MemberPrincipal(1, "local-scholar", "test")
    try:
        yield TestClient(app)
    finally:
        get_settings.cache_clear()


def _parse_form(request: httpx.Request) -> dict[str, str]:
    parsed = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
    return {k: v[0] for k, v in parsed.items()}


def test_start_qr_session_init_begin_clamping_redaction_and_redis_keys(settings_dir, monkeypatch):
    fake_redis = FakeRedis()
    monkeypatch.setattr(qr, "_get_redis_client", lambda: fake_redis)
    seen_forms: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = _parse_form(request)
        seen_forms.append((str(request.url), form))
        if form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        if form.get("action") == "begin":
            return httpx.Response(
                200,
                json={
                    "device_code": "v1:" + ("a" * 200) + "." + ("b" * 250) + "." + ("c" * 150),
                    "user_code": "ABCD-1234",
                    "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=ABCD-1234",
                    "expires_in": 3600,
                    "interval": 2,
                },
            )
        raise AssertionError(f"Unexpected form {form}")

    now_ts = 1_700_000_000.0
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, brand="feishu", http_client=client, now=now_ts)

    assert len(seen_forms) == 2
    assert seen_forms[0] == (qr.FEISHU_ACCOUNTS_URL, {"action": "init"})
    assert seen_forms[1] == (
        qr.FEISHU_ACCOUNTS_URL,
        {
            "action": "begin",
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id tenant_brand",
        },
    )
    assert set(started.keys()) == {
        "session_id",
        "qr_url",
        "user_code",
        "expires_in",
        "expires_at",
        "interval",
        "brand",
    }
    assert "device_code" not in started
    assert "secret-device-code-999" not in json.dumps(started)
    assert started["qr_url"] == "https://open.feishu.cn/page/launcher?user_code=ABCD-1234"
    assert started["expires_in"] == 600  # Clamped from 3600 -> 600
    assert started["interval"] == 5  # Clamped from 2 -> 5
    assert started["brand"] == "feishu"

    session_key = f"personaradar:feishu_qr:session:{started['session_id']}"
    assert session_key in fake_redis.data
    assert fake_redis.data["personaradar:feishu_qr:active"] == started["session_id"]
    assert fake_redis.ttls[session_key] == 660
    assert fake_redis.ttls["personaradar:feishu_qr:active"] == 660


def test_start_qr_session_expire_in_fallback_and_lark_url_rewrite(settings_dir):
    responses = [
        {"supported_auth_methods": ["client_secret"]},
        {
            "device_code": "dev-expire-in-1",
            "user_code": "LARK-CODE",
            "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=LARK-CODE",
            "expire_in": 30,
            "interval": 8,
        },
        {"supported_auth_methods": ["client_secret"]},
        {
            "device_code": "dev-expire-in-2",
            "user_code": "BUILD-ME",
            "expire_in": 240,
        },
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=responses.pop(0))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = qr.start_qr_session(settings_dir, brand="lark", http_client=client, now=1000.0)
        assert first["qr_url"] == "https://open.larksuite.com/page/launcher?user_code=LARK-CODE"
        assert first["expires_in"] == 60  # Clamped from 30 -> 60
        assert first["interval"] == 8
        assert first["brand"] == "lark"

        second = qr.start_qr_session(settings_dir, brand="lark", http_client=client, now=1005.0)
        assert second["qr_url"] == "https://open.larksuite.com/page/launcher?user_code=BUILD-ME"
        assert second["expires_in"] == 240
        assert second["interval"] == 5

        # Starting a new session invalidates the previous active session without hitting upstream.
        old_poll = qr.poll_qr_session(
            settings_dir, first["session_id"], http_client=client, now=1010.0
        )
        assert old_poll["status"] == "cancelled"
        assert "device_code" not in old_poll


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example/page/launcher?user_code=123",
        "http://open.feishu.cn/page/launcher?user_code=123",
        "https://open.feishu.cn.evil.com/page/launcher?user_code=123",
        "https://open.feishu.cn@evil.com/page/launcher?user_code=123",
        "https://open.feishu.cn:8443/page/launcher?user_code=123",
    ],
)
def test_start_qr_session_rejects_untrusted_qr_urls(settings_dir, bad_url):
    def handler(request: httpx.Request) -> httpx.Response:
        form = _parse_form(request)
        if form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        return httpx.Response(
            200,
            json={
                "device_code": "dev-bad-url",
                "user_code": "CODE",
                "verification_uri_complete": bad_url,
            },
        )

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(qr.FeishuQrProtocolError),
    ):
        qr.start_qr_session(settings_dir, brand="lark", http_client=client)


def test_start_qr_session_rejects_missing_client_secret_method_and_oversized_body(settings_dir):
    def unsupported_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"supported_auth_methods": ["pkce"]})

    with (
        httpx.Client(transport=httpx.MockTransport(unsupported_handler)) as client,
        pytest.raises(qr.FeishuQrProtocolError),
    ):
        qr.start_qr_session(settings_dir, http_client=client)

    def oversized_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{" + b"a" * (65 * 1024) + b"}")

    with (
        httpx.Client(transport=httpx.MockTransport(oversized_handler)) as client,
        pytest.raises(qr.FeishuQrProtocolError),
    ):
        qr.start_qr_session(settings_dir, http_client=client)


def test_poll_pending_throttling_slow_down_cap_and_transient_recovery(settings_dir):
    poll_calls: list[str] = []
    poll_script: list[httpx.Response | Exception] = [
        httpx.Response(400, json={"error": "authorization_pending"}),
        httpx.Response(400, json={"error": "slow_down"}),
        httpx.ConnectTimeout("temporary blip"),
        httpx.Response(400, json={"error": "slow_down"}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        form = _parse_form(request)
        if form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        if form.get("action") == "begin":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-poll-1",
                    "user_code": "U1",
                    "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=U1",
                    "expires_in": 600,
                    "interval": 5,
                },
            )
        poll_calls.append(form["device_code"])
        nxt = poll_script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, http_client=client, now=1000.0)
        sid = started["session_id"]

        # First poll -> authorization_pending, next_poll_at = 1005
        p1 = qr.poll_qr_session(settings_dir, sid, http_client=client, now=1000.0)
        assert p1["status"] == "pending" and p1["interval"] == 5
        assert len(poll_calls) == 1

        # Throttled poll at 1002 -> does NOT hit upstream
        p_throttled = qr.poll_qr_session(settings_dir, sid, http_client=client, now=1002.0)
        assert p_throttled["status"] == "pending"
        assert len(poll_calls) == 1

        # Poll at 1005 -> slow_down bumps interval 5 -> 10
        p2 = qr.poll_qr_session(settings_dir, sid, http_client=client, now=1005.0)
        assert p2["status"] == "slow_down" and p2["interval"] == 10
        assert len(poll_calls) == 2

        # Poll at 1015 -> transient timeout bumps interval 10 -> 11, stays pending
        p3 = qr.poll_qr_session(settings_dir, sid, http_client=client, now=1015.0)
        assert p3["status"] == "pending" and p3["interval"] == 11
        assert len(poll_calls) == 3

        # Verify slow_down caps at 60s
        stored = qr._store_load_session(sid, now_ts=1026.0)
        assert stored is not None
        stored["interval"] = 58
        stored["next_poll_at"] = 1026.0
        qr._store_save_session(stored, ttl_seconds=600, now_ts=1026.0)

        p4 = qr.poll_qr_session(settings_dir, sid, http_client=client, now=1026.0)
        assert p4["status"] == "slow_down" and p4["interval"] == 60


@pytest.mark.parametrize(
    ("oauth_error", "expected_status"),
    [
        ("access_denied", "denied"),
        ("expired_token", "expired"),
        ("invalid_grant", "expired"),
        ("server_error", "failed"),
    ],
)
def test_poll_terminal_oauth_errors_wipe_device_code_and_cache_snapshot(
    settings_dir, oauth_error, expected_status
):
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        form = _parse_form(request)
        if form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        if form.get("action") == "begin":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-secret-wipe",
                    "user_code": "U2",
                    "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=U2",
                    "expires_in": 300,
                    "interval": 5,
                },
            )
        poll_count += 1
        return httpx.Response(400, json={"error": oauth_error})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, http_client=client, now=2000.0)
        sid = started["session_id"]

        res = qr.poll_qr_session(settings_dir, sid, http_client=client, now=2001.0)
        assert res["status"] == expected_status
        assert poll_count == 1
        assert "dev-secret-wipe" not in json.dumps(res)

        stored = qr._store_load_session(sid, now_ts=2002.0)
        assert stored is not None and stored["device_code"] == ""

        # Re-polling terminal state never hits upstream again.
        again = qr.poll_qr_session(settings_dir, sid, http_client=client, now=2020.0)
        assert again["status"] == expected_status
        assert poll_count == 1


def test_poll_timeout_expiry_and_cancel_do_not_call_upstream(settings_dir):
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        form = _parse_form(request)
        if form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        if form.get("action") == "begin":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-exp-cancel",
                    "user_code": "U3",
                    "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=U3",
                    "expires_in": 60,
                    "interval": 5,
                },
            )
        poll_count += 1
        return httpx.Response(400, json={"error": "authorization_pending"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        s_exp = qr.start_qr_session(settings_dir, http_client=client, now=3000.0)
        expired = qr.poll_qr_session(
            settings_dir, s_exp["session_id"], http_client=client, now=3060.0
        )
        assert expired["status"] == "expired"
        assert poll_count == 0
        stored_exp = qr._store_load_session(s_exp["session_id"], now_ts=3061.0)
        assert stored_exp is not None and stored_exp["device_code"] == ""

        s_cancel = qr.start_qr_session(settings_dir, http_client=client, now=3100.0)
        cancelled = qr.cancel_qr_session(s_cancel["session_id"], now=3105.0)
        assert cancelled["status"] == "cancelled"
        polled = qr.poll_qr_session(
            settings_dir, s_cancel["session_id"], http_client=client, now=3110.0
        )
        assert polled["status"] == "cancelled"
        assert poll_count == 0
        stored_cancel = qr._store_load_session(s_cancel["session_id"], now_ts=3111.0)
        assert stored_cancel is not None and stored_cancel["device_code"] == ""


def test_cross_brand_lark_flow_preserves_open_id_and_saves_lark_domain(settings_dir):
    seen_urls: list[str] = []
    sender = FakeFeishuSender(message_id="om_welcome_lark")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if url == qr.FEISHU_ACCOUNTS_URL:
            form = _parse_form(request)
            if form.get("action") == "init":
                return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
            if form.get("action") == "begin":
                return httpx.Response(
                    200,
                    json={
                        "device_code": "dev-lark-cross",
                        "user_code": "LARK99",
                        "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=LARK99",
                        "expires_in": 300,
                        "interval": 5,
                    },
                )
            if form.get("action") == "poll":
                return httpx.Response(
                    400,
                    json={
                        "error": "authorization_pending",
                        "user_info": {
                            "open_id": "ou_lark_member_42",
                            "tenant_brand": "lark",
                        },
                    },
                )
        if url == qr.LARK_ACCOUNTS_URL:
            form = _parse_form(request)
            assert form == {"action": "poll", "device_code": "dev-lark-cross"}
            # International Lark response intentionally omits user_info!
            return httpx.Response(
                200,
                json={
                    "client_id": "cli_lark_app_001",
                    "client_secret": "lark-super-secret-xyz",
                },
            )
        if url == "https://open.larksuite.com/open-apis/auth/v3/tenant_access_token/internal":
            body = json.loads(request.content)
            assert body == {"app_id": "cli_lark_app_001", "app_secret": "lark-super-secret-xyz"}
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-lark-token"})
        if url == "https://open.larksuite.com/open-apis/bot/v3/info":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "bot": {"app_name": "PersonaRadar Lark Bot", "open_id": "ou_bot"},
                },
            )
        raise AssertionError(f"Unexpected request to {url}")

    now_ts = 1_750_000_000.0
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, brand="feishu", http_client=client, now=now_ts)
        result = qr.poll_qr_session(
            settings_dir,
            started["session_id"],
            http_client=client,
            now=now_ts + 1.0,
            feishu_client=sender,
        )

    assert result["status"] == "succeeded"
    assert result["brand"] == "lark"
    assert result["brand_switched"] is True
    assert result["welcome_sent"] is True
    assert result["bot_name"] == "PersonaRadar Lark Bot"
    assert result["recipient_open_id"] == "ou_lark_member_42"
    assert "lark-super-secret-xyz" not in json.dumps(result)
    assert "dev-lark-cross" not in json.dumps(result)

    # Verify Lark accounts + Lark Open API were called in sequence.
    assert qr.LARK_ACCOUNTS_URL in seen_urls
    assert "https://open.larksuite.com/open-apis/auth/v3/tenant_access_token/internal" in seen_urls
    assert sender.calls[0][0] == "ou_lark_member_42"

    # Verify persisted workspace settings & delivery watermarks & metadata.
    from app.core.workspace_settings import with_workspace_overrides

    reloaded = with_workspace_overrides(settings_dir)
    assert reloaded.feishu_notification_mode == "app"
    assert reloaded.feishu_domain == "lark"
    assert reloaded.feishu_app_id == "cli_lark_app_001"
    assert reloaded.feishu_app_secret.get_secret_value() == "lark-super-secret-xyz"
    assert reloaded.feishu_recipient_open_id == "ou_lark_member_42"

    prefs = read_delivery(reloaded)
    assert prefs.paper_feishu is True
    assert prefs.news_feishu is True
    assert prefs.feishu_news_since is not None
    assert prefs.feishu_realtime_since is not None

    meta = read_feishu_meta(reloaded)
    assert meta.auth_source == "qr"
    assert meta.bot_name == "PersonaRadar Lark Bot"
    assert meta.last_test_ok is True

    # Cached terminal snapshot on repeat poll (even past expires_at, while within store TTL)
    # without hitting upstream again.
    call_count_before = len(seen_urls)
    repeat = qr.poll_qr_session(
        settings_dir, started["session_id"], now=now_ts + 305.0
    )
    assert repeat["status"] == "succeeded"
    assert repeat["brand"] == "lark"
    assert len(seen_urls) == call_count_before

    # Once past store TTL (+60s retention), session is pruned -> NotFound.
    with pytest.raises(qr.FeishuQrSessionNotFoundError):
        qr.poll_qr_session(settings_dir, started["session_id"], now=now_ts + 9999.0)


@pytest.mark.parametrize("contradiction_mode", ["after_switch", "on_feishu_directly"])
def test_contradictory_final_tenant_brand_rejected_fail_closed(settings_dir, contradiction_mode):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        form = _parse_form(request)
        if url == qr.FEISHU_ACCOUNTS_URL and form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        if url == qr.FEISHU_ACCOUNTS_URL and form.get("action") == "begin":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-contradict",
                    "user_code": "C1",
                    "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=C1",
                },
            )
        if contradiction_mode == "after_switch":
            if url == qr.FEISHU_ACCOUNTS_URL:
                return httpx.Response(
                    400,
                    json={
                        "error": "authorization_pending",
                        "user_info": {"open_id": "ou_x1", "tenant_brand": "lark"},
                    },
                )
            # Lark endpoint contradicts itself by returning tenant_brand="feishu"!
            return httpx.Response(
                200,
                json={
                    "client_id": "cli_bad",
                    "client_secret": "sec_bad",
                    "user_info": {"open_id": "ou_x1", "tenant_brand": "feishu"},
                },
            )
        # Feishu endpoint returns credentials directly with tenant_brand="lark"!
        return httpx.Response(
            200,
            json={
                "client_id": "cli_bad",
                "client_secret": "sec_bad",
                "user_info": {"open_id": "ou_x1", "tenant_brand": "lark"},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, http_client=client, now=4000.0)
        res = qr.poll_qr_session(
            settings_dir, started["session_id"], http_client=client, now=4001.0
        )

    assert res["status"] == "failed"
    assert not (settings_dir.workspace_settings_dir / "feishu.json").exists()
    stored = qr._store_load_session(started["session_id"], now_ts=4002.0)
    assert stored is not None and stored["device_code"] == ""


def test_welcome_card_failure_still_persists_credentials_and_preserves_existing_toggles(
    settings_dir,
):
    from app.core.workspace_settings import write_workspace_preferences

    # Pre-configure existing toggles and active mode != "off" so reconnect must preserve toggles.
    existing_prefs = DeliveryPreferences(
        paper_feishu=False, news_feishu=False, realtime_feishu=True
    )
    write_workspace_preferences(
        settings_dir, DELIVERY_SECTION, existing_prefs.model_dump(mode="json")
    )
    existing_settings = settings_dir.model_copy(update={"feishu_notification_mode": "webhook"})

    failing_sender = FakeFeishuSender(
        fail_with=FeishuApiError("Feishu API error 230002", error_code="230002")
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == qr.FEISHU_ACCOUNTS_URL:
            form = _parse_form(request)
            if form.get("action") == "init":
                return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
            if form.get("action") == "begin":
                return httpx.Response(
                    200,
                    json={
                        "device_code": "dev-welcome-fail",
                        "user_code": "W1",
                        "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=W1",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "client_id": "cli_ok_99",
                    "client_secret": "sec_ok_99",
                    "user_info": {"open_id": "ou_member_99", "tenant_brand": "feishu"},
                },
            )
        if url == "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal":
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-ok"})
        if url == "https://open.feishu.cn/open-apis/bot/v3/info":
            return httpx.Response(200, json={"code": 0, "bot": {"app_name": "科研雷达"}})
        raise AssertionError(url)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(existing_settings, http_client=client, now=5000.0)
        res = qr.poll_qr_session(
            existing_settings,
            started["session_id"],
            http_client=client,
            now=5001.0,
            feishu_client=failing_sender,
        )

    assert res["status"] == "succeeded"
    assert res["welcome_sent"] is False
    assert "不可见" in res["welcome_detail"] or "私聊" in res["welcome_detail"]
    assert res["settings"]["feishu_app_id"] == "cli_ok_99"
    assert res["settings"]["feishu_app_secret_set"] is True
    assert "sec_ok_99" not in json.dumps(res)

    meta = read_feishu_meta(existing_settings)
    assert meta.auth_source == "qr"
    assert meta.last_test_ok is False
    assert meta.last_test_detail == res["welcome_detail"]

    prefs = read_delivery(existing_settings)
    assert prefs.paper_feishu is False  # Preserved because prev_mode was not "off"
    assert prefs.news_feishu is False
    assert prefs.realtime_feishu is True
    assert prefs.feishu_news_since is not None


def test_qr_routes_start_poll_cancel_and_not_found(workspace, monkeypatch):
    def fake_start(settings, brand="feishu"):
        return {
            "session_id": "test_session_id_12345678",
            "qr_url": "https://open.feishu.cn/page/launcher?user_code=CODE1",
            "user_code": "CODE1",
            "expires_in": 300,
            "expires_at": datetime.now(UTC).isoformat(),
            "interval": 5,
            "brand": brand,
        }

    monkeypatch.setattr("app.api.routes.workspace_settings.start_qr_session", fake_start)

    res = workspace.post(BASE + "/feishu/qr/start", json={"brand": "lark"})
    assert res.status_code == 200
    assert res.json()["brand"] == "lark"
    assert "device_code" not in res.json()

    # Empty body defaults to feishu
    res_default = workspace.post(BASE + "/feishu/qr/start")
    assert res_default.status_code == 200
    assert res_default.json()["brand"] == "feishu"

    # Missing session -> 404
    missing = workspace.get(BASE + "/feishu/qr/nonexistent_session_id_12345")
    assert missing.status_code == 404

    # Cancel endpoint works idempotently
    cancelled = workspace.post(BASE + "/feishu/qr/nonexistent_session_id_12345/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


def test_put_and_test_feishu_app_mode_binding_validation_and_redaction(workspace, monkeypatch):
    seen_candidates: list[tuple[str, str, str, str]] = []

    def fake_send_test(candidate: Settings, *, welcome: bool = False, bot_name: str = ""):
        seen_candidates.append(
            (
                candidate.feishu_domain,
                candidate.feishu_app_id,
                candidate.feishu_app_secret.get_secret_value(),
                candidate.feishu_recipient_open_id,
            )
        )
        if candidate.feishu_app_id == "cli_fail_perm":
            raise FeishuApiError("Feishu API error 99991672", error_code="99991672")
        return {
            "ok": True,
            "mode": "app",
            "bot_name": bot_name or "科研雷达机器人",
            "message_id": "om_msg_100",
            "detail": "已向您的飞书发送测试卡片，请在飞书中查收。",
        }

    monkeypatch.setattr(
        "app.api.routes.workspace_settings.send_feishu_test_message", fake_send_test
    )

    # Reject invalid open_id format
    bad_open_id = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "app",
            "domain": "feishu",
            "app_id": "cli_app_1",
            "app_secret": "app-secret-top-secret",
            "recipient_open_id": "local-scholar",
        },
    )
    assert bad_open_id.status_code == 422
    assert "app-secret-top-secret" not in bad_open_id.text

    # Save valid app config
    saved = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "app",
            "domain": "feishu",
            "app_id": "cli_app_1",
            "app_secret": "app-secret-top-secret",
            "recipient_open_id": "ou_researcher_001",
        },
    )
    assert saved.status_code == 200
    assert "app-secret-top-secret" not in saved.text
    body = saved.json()
    assert body["feishu_notification_mode"] == "app"
    assert body["feishu_domain"] == "feishu"
    assert body["feishu_app_id"] == "cli_app_1"
    assert body["feishu_app_secret_set"] is True
    assert body["feishu_meta"]["auth_source"] == "manual_app"

    # Delivery watermarks initialized on off -> app transition
    prefs = read_delivery(get_settings())
    assert prefs.feishu_news_since is not None
    assert prefs.feishu_realtime_since is not None

    # Same app_id + domain reuses stored app_secret on PUT and POST /test
    reuse_put = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "app",
            "domain": "feishu",
            "app_id": "cli_app_1",
            "recipient_open_id": "ou_researcher_002",
        },
    )
    assert reuse_put.status_code == 200
    assert get_settings().feishu_app_secret.get_secret_value() == "app-secret-top-secret"

    # Test saved config records last_test_* in feishu_meta
    test_saved = workspace.post(BASE + "/feishu/test")
    assert test_saved.status_code == 200
    assert test_saved.json()["ok"] is True
    assert test_saved.json()["message_id"] == "om_msg_100"
    assert test_saved.json()["bot_name"] == "科研雷达机器人"
    assert "app-secret-top-secret" not in test_saved.text
    assert seen_candidates[-1] == (
        "feishu",
        "cli_app_1",
        "app-secret-top-secret",
        "ou_researcher_002",
    )

    get_after = workspace.get(BASE).json()
    assert get_after["feishu_meta"]["last_test_ok"] is True
    assert get_after["feishu_meta"]["bot_name"] == "科研雷达机器人"
    assert "app-secret-top-secret" not in json.dumps(get_after)

    # Credential-AppID binding: changing app_id without app_secret MUST fail 422 on PUT and TEST!
    seen_before = len(seen_candidates)
    for method, path in (("put", BASE + "/feishu"), ("post", BASE + "/feishu/test")):
        res = getattr(workspace, method)(
            path,
            json={
                "mode": "app",
                "domain": "feishu",
                "app_id": "cli_attacker_app",
                "recipient_open_id": "ou_researcher_002",
            },
        )
        assert res.status_code == 422
        assert "app-secret-top-secret" not in res.text
    assert len(seen_candidates) == seen_before

    # Credential-Domain binding: changing domain feishu -> lark without app_secret MUST fail 422!
    for method, path in (("put", BASE + "/feishu"), ("post", BASE + "/feishu/test")):
        res = getattr(workspace, method)(
            path,
            json={
                "mode": "app",
                "domain": "lark",
                "app_id": "cli_app_1",
                "recipient_open_id": "ou_researcher_002",
            },
        )
        assert res.status_code == 422
        assert "app-secret-top-secret" not in res.text
    assert len(seen_candidates) == seen_before

    # Draft test error translates error code to Chinese hint and does NOT clobber saved meta
    draft_fail = workspace.post(
        BASE + "/feishu/test",
        json={
            "mode": "app",
            "domain": "feishu",
            "app_id": "cli_fail_perm",
            "app_secret": "draft-secret-never-echo",
            "recipient_open_id": "ou_researcher_002",
        },
    )
    assert draft_fail.status_code == 422
    assert "im:message" in draft_fail.json()["detail"]
    assert "draft-secret-never-echo" not in draft_fail.text
    assert read_feishu_meta(get_settings()).last_test_ok is True  # Saved meta untouched


def test_put_and_test_feishu_webhook_binding_ssrf_and_disconnect(workspace, monkeypatch):
    seen_webhook_calls: list[tuple[str, str]] = []

    def fake_send_test(candidate: Settings, *, welcome: bool = False, bot_name: str = ""):
        seen_webhook_calls.append(
            (
                candidate.feishu_webhook_url,
                candidate.feishu_webhook_signing_secret.get_secret_value(),
            )
        )
        return {
            "ok": True,
            "mode": "webhook",
            "bot_name": "",
            "message_id": "",
            "detail": "已通过自定义机器人 Webhook 发送测试消息，请在飞书群中查收。",
        }

    monkeypatch.setattr(
        "app.api.routes.workspace_settings.send_feishu_test_message", fake_send_test
    )

    # Reject non-Feishu host, plain HTTP, missing hook token, query/fragment, private IP literal
    bad_urls = [
        "https://attacker.example/open-apis/bot/v2/hook/abc",
        "http://open.feishu.cn/open-apis/bot/v2/hook/abc",
        "https://open.feishu.cn/open-apis/bot/v2/hook/",
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc?x=1",
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc#frag",
        "https://user:pass@open.feishu.cn/open-apis/bot/v2/hook/abc",
        "https://127.0.0.1/open-apis/bot/v2/hook/abc",
        "https://10.0.0.1/open-apis/bot/v2/hook/abc",
    ]
    for bad_url in bad_urls:
        res = workspace.put(BASE + "/feishu", json={"mode": "webhook", "webhook_url": bad_url})
        assert res.status_code == 422, f"Expected 422 for {bad_url}"

    # Reject conflicting clear_webhook_signing_secret + new secret without echoing secret
    conflict = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "webhook",
            "webhook_url": VALID_FEISHU_WEBHOOK,
            "webhook_signing_secret": "conflict-webhook-secret",
            "clear_webhook_signing_secret": True,
        },
    )
    assert conflict.status_code == 422
    assert "conflict-webhook-secret" not in conflict.text

    # Reject non-ASCII or oversized secret without echoing secret
    bad_chars = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "webhook",
            "webhook_url": VALID_FEISHU_WEBHOOK,
            "webhook_signing_secret": "secret with space",
        },
    )
    assert bad_chars.status_code == 422
    assert "secret with space" not in bad_chars.text

    too_long = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "webhook",
            "webhook_url": VALID_FEISHU_WEBHOOK,
            "webhook_signing_secret": "s" * 600,
        },
    )
    assert too_long.status_code == 422
    assert ("s" * 50) not in too_long.text

    # Save valid webhook with signing secret
    saved = workspace.put(
        BASE + "/feishu",
        json={
            "mode": "webhook",
            "webhook_url": VALID_FEISHU_WEBHOOK,
            "webhook_signing_secret": "hook-signing-secret-1",
        },
    )
    assert saved.status_code == 200
    assert "hook-signing-secret-1" not in saved.text
    assert saved.json()["feishu_webhook_signing_secret_set"] is True
    assert saved.json()["feishu_meta"]["auth_source"] == "webhook"

    # Credential-URL binding: changing webhook URL without new secret or explicit clear fails 422.
    for method, path in (("put", BASE + "/feishu"), ("post", BASE + "/feishu/test")):
        res = getattr(workspace, method)(
            path,
            json={"mode": "webhook", "webhook_url": VALID_LARK_WEBHOOK},
        )
        assert res.status_code == 422
        assert "hook-signing-secret-1" not in res.text
    assert seen_webhook_calls == []

    # Same URL reuses saved signing secret on test
    ok_same = workspace.post(
        BASE + "/feishu/test",
        json={"mode": "webhook", "webhook_url": VALID_FEISHU_WEBHOOK},
    )
    assert ok_same.status_code == 200
    assert seen_webhook_calls[-1] == (VALID_FEISHU_WEBHOOK, "hook-signing-secret-1")

    # Different URL succeeds when clear_webhook_signing_secret=True (never sends old secret!)
    ok_clear = workspace.post(
        BASE + "/feishu/test",
        json={
            "mode": "webhook",
            "webhook_url": VALID_LARK_WEBHOOK,
            "clear_webhook_signing_secret": True,
        },
    )
    assert ok_clear.status_code == 200
    assert seen_webhook_calls[-1] == (VALID_LARK_WEBHOOK, "")

    # SSRF DNS rebinding: if open.feishu.cn resolves to 127.0.0.1, PUT and TEST fail 422!
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
        ],
    )
    ssrf_put = workspace.put(
        BASE + "/feishu",
        json={"mode": "webhook", "webhook_url": VALID_FEISHU_WEBHOOK},
    )
    assert ssrf_put.status_code == 422
    ssrf_test = workspace.post(
        BASE + "/feishu/test",
        json={"mode": "webhook", "webhook_url": VALID_FEISHU_WEBHOOK},
    )
    assert ssrf_test.status_code == 422

    # Pause (mode="off", disconnect=False) preserves stored credentials & meta
    paused = workspace.put(BASE + "/feishu", json={"mode": "off", "disconnect": False})
    assert paused.status_code == 200
    assert paused.json()["feishu_notification_mode"] == "off"
    assert paused.json()["feishu_webhook_signing_secret_set"] is True
    assert paused.json()["feishu_webhook_url"] == VALID_FEISHU_WEBHOOK

    # Disconnect (mode="off", disconnect=True) wipes ALL secrets/IDs/URLs (even env vars).
    monkeypatch.setenv("FEISHU_APP_SECRET", "env-secret-must-be-wiped")
    monkeypatch.setenv("FEISHU_WEBHOOK_SIGNING_SECRET", "env-hook-secret-must-be-wiped")
    get_settings.cache_clear()
    disconnected = workspace.put(BASE + "/feishu", json={"mode": "off", "disconnect": True})
    assert disconnected.status_code == 200
    for secret in (
        "hook-signing-secret-1",
        "env-secret-must-be-wiped",
        "env-hook-secret-must-be-wiped",
    ):
        assert secret not in disconnected.text
    d_body = disconnected.json()
    assert d_body["feishu_notification_mode"] == "off"
    assert d_body["feishu_app_id"] == ""
    assert d_body["feishu_app_secret_set"] is False
    assert d_body["feishu_recipient_open_id"] == ""
    assert d_body["feishu_webhook_url"] == ""
    assert d_body["feishu_webhook_signing_secret_set"] is False
    assert d_body["feishu_meta"]["auth_source"] == "none"
    assert d_body["feishu_meta"]["bot_name"] == ""
    assert d_body["feishu_meta"]["connected_at"] is None
    assert get_settings().feishu_app_secret.get_secret_value() == ""
    assert get_settings().feishu_webhook_signing_secret.get_secret_value() == ""


def test_send_feishu_test_message_webhook_hmac_peer_check_and_size_cap(settings_dir, monkeypatch):
    sent_payloads: list[dict[str, Any]] = []
    secret = "webhook-hmac-test-secret"

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 0})

    cfg = settings_dir.model_copy(
        update={
            "feishu_notification_mode": "webhook",
            "feishu_webhook_url": VALID_FEISHU_WEBHOOK,
            "feishu_webhook_signing_secret": SecretStr(secret),
        }
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = qr.send_feishu_test_message(cfg, http_client=client)

    assert res["ok"] is True and res["mode"] == "webhook"
    assert len(sent_payloads) == 1
    payload = sent_payloads[0]
    expected = base64.b64encode(
        hmac.digest(f"{payload['timestamp']}\n{secret}".encode(), b"", "sha256")
    ).decode("ascii")
    assert payload["sign"] == expected
    assert payload["msg_type"] == "interactive"

    # Webhook peer verification failure must fail closed with UnsafeUrlError.
    def fail_peer(*_args: Any, **_kwargs: Any) -> None:
        raise ClosedConnectionPeerError("closed")

    monkeypatch.setattr(qr, "assert_public_peer", fail_peer)
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(UnsafeUrlError),
    ):
        qr.send_feishu_test_message(cfg, http_client=client)

    # Restore peer check and verify oversized webhook response (>64 KiB) fails closed.
    monkeypatch.setattr(qr, "assert_public_peer", lambda *_a, **_kw: None)

    def huge_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{" + b"x" * (70 * 1024) + b"}")

    with httpx.Client(transport=httpx.MockTransport(huge_handler)) as client:
        with pytest.raises(FeishuApiError) as err:
            qr.send_feishu_test_message(cfg, http_client=client)
        assert err.value.error_code == "response_too_large"


def test_env_only_feishu_secrets_cannot_be_bound_to_new_app_or_webhook(workspace, monkeypatch):
    monkeypatch.setenv("FEISHU_APP_SECRET", "env-only-app-secret")
    monkeypatch.setenv("FEISHU_WEBHOOK_SIGNING_SECRET", "env-only-hook-secret")
    get_settings.cache_clear()

    app_exfil = workspace.post(
        BASE + "/feishu/test",
        json={
            "mode": "app",
            "domain": "feishu",
            "app_id": "cli_arbitrary",
            "recipient_open_id": "ou_arbitrary",
        },
    )
    assert app_exfil.status_code == 422
    assert "env-only-app-secret" not in app_exfil.text

    hook_exfil = workspace.post(
        BASE + "/feishu/test",
        json={
            "mode": "webhook",
            "webhook_url": VALID_FEISHU_WEBHOOK,
        },
    )
    assert hook_exfil.status_code == 422
    assert "env-only-hook-secret" not in hook_exfil.text


@pytest.mark.parametrize("bad_open_id", ["", "oc_group_not_user", "ou_bad space"])
def test_poll_missing_or_invalid_open_id_fails_without_writing_config(settings_dir, bad_open_id):
    def handler(request: httpx.Request) -> httpx.Response:
        form = _parse_form(request)
        if form.get("action") == "init":
            return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
        if form.get("action") == "begin":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-no-openid",
                    "user_code": "NOID",
                    "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=NOID",
                },
            )
        user_info = {"open_id": bad_open_id} if bad_open_id else {}
        return httpx.Response(
            200,
            json={
                "client_id": "cli_noid",
                "client_secret": "sec_noid",
                "user_info": user_info,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, http_client=client, now=6000.0)
        res = qr.poll_qr_session(
            settings_dir, started["session_id"], http_client=client, now=6001.0
        )

    assert res["status"] == "failed"
    assert "sec_noid" not in json.dumps(res)
    assert not (settings_dir.workspace_settings_dir / "feishu.json").exists()


def test_poll_aborts_persist_if_new_session_supersedes_during_verification(
    settings_dir, monkeypatch
):
    started_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == qr.FEISHU_ACCOUNTS_URL:
            form = _parse_form(request)
            if form.get("action") == "init":
                return httpx.Response(200, json={"supported_auth_methods": ["client_secret"]})
            if form.get("action") == "begin":
                return httpx.Response(
                    200,
                    json={
                        "device_code": f"dev-{len(started_ids)}",
                        "user_code": f"C{len(started_ids)}",
                        "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=C",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "client_id": "cli_stale",
                    "client_secret": "sec_stale",
                    "user_info": {"open_id": "ou_stale_user", "tenant_brand": "feishu"},
                },
            )
        raise AssertionError(url)

    def racing_bot_info(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        # Simulate another tab starting a newer QR session while credentials are being verified.
        qr._store_set_active_id("newer_session_id_99999999", ttl_seconds=300)
        return {"bot_name": "Stale Bot", "bot_open_id": "ou_bot"}

    monkeypatch.setattr(qr, "fetch_feishu_bot_info", racing_bot_info)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        started = qr.start_qr_session(settings_dir, http_client=client, now=7000.0)
        started_ids.append(started["session_id"])
        res = qr.poll_qr_session(
            settings_dir, started["session_id"], http_client=client, now=7001.0
        )

    assert res["status"] == "cancelled"
    assert not (settings_dir.workspace_settings_dir / "feishu.json").exists()

