import hashlib
import hmac
import json
import subprocess
import sys
from base64 import b64encode
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile, MemberRecommendation, Paper, PushLog
from app.services import single_user_feishu as notify
from app.services.feishu_service import FeishuApiError, FeishuService, FeishuTransportError
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR
from tests.test_member_portal import make_paper, make_profile, make_recommendation

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolate_workspace_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_SETTINGS_DIR", str(tmp_path))


@pytest.fixture
def store():
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    metadata = MetaData()
    for model in (Paper, MemberProfile, MemberRecommendation, PushLog):
        table = model.__table__.to_metadata(metadata)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for name in ("member_digest_runs", "job_runs", "paper_reviews", "feishu_chats"):
        Table(
            name,
            metadata,
            Column("chat_id" if name == "feishu_chats" else "id", Integer, primary_key=True),
        )
    metadata.create_all(engine)
    with Session(engine) as session:
        decision = dict(
            deliverable=True,
            text_model="demo",
            decision=dict(
                tier="must_read",
                critic_passed=True,
                summary_zh="对比结果",
                topic_fit=["视觉"],
                evidence=[dict(source_id="document-1", page=8, locator="Table 2", observed="8 ms")],
            ),
        )
        session.add_all(
            [
                make_paper(1, "Demo"),
                make_profile(1, LOCAL_CHAT, open_id=LOCAL_SCHOLAR),
                make_recommendation(
                    1,
                    1,
                    LOCAL_CHAT,
                    1,
                    job_id="demo",
                    status="pushed",
                    combined_evidence={"decision_snapshot": decision},
                ),
                PushLog(job_id="demo", chat_id=LOCAL_CHAT, paper_id=1, status="success"),
            ]
        )
        session.commit()
        yield session


def config(mode, **kwargs):
    return Settings(_env_file=None, single_user_mode=True, feishu_notification_mode=mode, **kwargs)


def test_off(record_property):
    session = Mock()
    with patch.object(notify, "FeishuService") as service:
        result = notify.notify_single_user_scan_results(session, config("off"), job_id="demo")
        assert result == dict(mode="off", sent=0, failed=0, unknown=0, skipped=0)
        assert session.mock_calls == [] and service.mock_calls == []
    for mode in ("off", "webhook"):
        with pytest.raises(FeishuApiError, match="disabled"):
            FeishuService(config(mode))
    record_property("off", result)


def test_webhook(store, record_property):
    secret = "synthetic-signing-example"
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"code": 0})

    settings = config(
        "webhook",
        feishu_webhook_url="https://robot.example.invalid/demo",
        feishu_webhook_signing_secret=SecretStr(secret),
    )
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        patch.object(notify, "delivery_allowed", return_value=True),
    ):
        result = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", http_client=client
        )
        again = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", http_client=client
        )
    assert result["sent"] == again["skipped"] == len(sent) == 1
    payload = sent[0]
    expected = hmac.new((payload["timestamp"] + "\n" + secret).encode(), b"", hashlib.sha256)
    assert payload["sign"] == b64encode(expected.digest()).decode()
    actions = payload["card"]["elements"][-1]["actions"]
    assert len(actions) == 1 and actions[0]["url"] == settings.admin_frontend_url
    assert "value" not in actions[0]
    log = store.scalar(select(PushLog).where(PushLog.channel == "webhook"))
    assert log.status == "success" and log.message_id
    assert secret not in str([result, payload, vars(log)])
    record_property("webhook", dict(sent=result["sent"], signature_verified=True, rerun=again))


@pytest.mark.parametrize("recipient", ["", LOCAL_SCHOLAR])
def test_invalid_recipient(recipient):
    client = Mock()
    stats = notify.notify_single_user_scan_results(
        Mock(),
        config("app", feishu_recipient_open_id=recipient),
        job_id="demo",
        feishu_client=client,
    )
    assert stats["failed"] and "OPEN_ID" in stats["error"]
    assert not client.mock_calls


@pytest.mark.parametrize("outcome", ["success", "unknown", "failed"])
def test_app(store, outcome, record_property):
    recipient = "ou_synthetic_demo_recipient"
    settings = config("app", feishu_recipient_open_id=recipient)
    client = Mock(spec=FeishuService)
    client.send_card_to_user.return_value = "om_demo"
    if outcome != "success":
        error = FeishuTransportError if outcome == "unknown" else FeishuApiError
        client.send_card_to_user.side_effect = error("sensitive upstream response")
    with patch.object(notify, "delivery_allowed", return_value=True):
        stats = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", feishu_client=client
        )
        if outcome == "success":
            assert (
                notify.notify_single_user_scan_results(
                    store, settings, job_id="demo", feishu_client=client
                )["skipped"]
                == 1
            )
    target, card = client.send_card_to_user.call_args.args
    key = notify.stable_delivery_id("demo", "app", 1, recipient)
    assert client.send_card_to_user.call_count == 1 and target == recipient
    assert client.send_card_to_user.call_args.kwargs == {"request_id": key}
    values = [a["value"] for a in card["elements"][-1]["actions"]]
    assert {v["type"] for v in values} == {"interested", "not_relevant", "read_later"}
    assert all(v["paper_id"] == "1" and v["delivery_id"] == key for v in values)
    log = store.scalar(select(PushLog).where(PushLog.channel == "app"))
    assert log.status == outcome and "sensitive" not in str(log.error)
    assert log.message_id == ("om_demo" if outcome == "success" else key)
    assert stats["sent" if outcome == "success" else outcome] == 1
    record_property(
        "app_" + outcome, dict(request_id=key, receipt=log.message_id, status=log.status)
    )


@pytest.mark.parametrize("deliverable,critic", [(False, True), (True, False)])
def test_gate(store, deliverable, critic):
    rec = store.get(MemberRecommendation, 1)
    rec.combined_evidence = {
        "decision_snapshot": {
            "deliverable": deliverable,
            "decision": {"critic_passed": critic, "tier": "daily_digest"},
        }
    }
    store.commit()
    client = Mock()
    result = notify.notify_single_user_scan_results(
        store,
        config("app", feishu_recipient_open_id="ou_example"),
        job_id="demo",
        feishu_client=client,
    )
    assert result["skipped"] == 1 and not client.mock_calls


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, {"StatusCode": 0}, "success"),
        (200, {"code": 123}, "failed"),
        (503, {}, "failed"),
        (None, {}, "unknown"),
    ],
)
def test_webhook_receipts(store, status, body, expected):
    def handler(req):
        if status is None:
            raise httpx.ReadTimeout("lost", request=req)
        return httpx.Response(status, json=body)

    settings = config("webhook", feishu_webhook_url="https://robot.example.invalid/demo")
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        patch.object(notify, "delivery_allowed", return_value=True),
    ):
        notify.notify_single_user_scan_results(store, settings, job_id="demo", http_client=client)
    log = store.scalar(select(PushLog).where(PushLog.channel == "webhook"))
    assert log.status == expected


def test_app_callback(store):
    from app.workers import feishu_worker as worker

    recipient = "ou_demo"
    settings = config(
        "app",
        feishu_recipient_open_id=recipient,
        feishu_app_id="demo",
        feishu_app_secret=SecretStr("synthetic"),
    )
    sender = Mock()
    sender.send_card_to_user.return_value = "om_demo"
    with patch.object(notify, "delivery_allowed", return_value=True):
        notify.notify_single_user_scan_results(store, settings, job_id="demo", feishu_client=sender)
    card = sender.send_card_to_user.call_args.args[1]
    event = Mock()
    event.event.action.value = card["elements"][-1]["actions"][0]["value"]
    event.event.context.open_message_id = "om_demo"
    builder = Mock()
    with (
        patch.object(worker, "get_settings", return_value=settings),
        patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
        patch.object(worker.threading, "Thread"),
        patch.object(worker, "WsClient"),
        patch.object(worker, "configure_logging"),
        patch.object(worker, "SessionLocal", return_value=store),
        patch.object(worker, "handle_feedback") as feedback,
    ):
        worker.main()
        register = (
            builder.register_p2_im_message_receive_v1.return_value.register_p2_card_action_trigger
        )
        handler = register.call_args.args[0]
        event.event.operator.open_id = "ou_other"
        handler(event)
        feedback.assert_not_called()
        event.event.operator.open_id = recipient
        handler(event)
        feedback.assert_called_once_with(
            open_id=LOCAL_SCHOLAR, action_type="interested", paper_id=1, card_message_id="om_demo"
        )
        event.event.context.open_message_id = "other_card"
        handler(event)
        assert feedback.call_count == 1


def test_mock_cli():
    result = subprocess.run(
        [sys.executable, "scripts/run_demo_repro.py", "--mode", "mock"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    assert len(report["stages"]) == 5 and all(s["passed"] for s in report["stages"])
    assert report["peak_rss_bytes"] > 0 and report["elapsed_seconds"] > 0


def test_feishu_service_sets_timeout_stops_non_retryable_and_bounds_pagination(monkeypatch):
    import lark_oapi as lark

    builder = Mock()
    builder.app_id.return_value = builder
    builder.app_secret.return_value = builder
    builder.log_level.return_value = builder
    builder.timeout.return_value = builder
    builder.build.return_value = Mock()
    monkeypatch.setattr(lark.Client, "builder", lambda: builder)
    monkeypatch.setattr("app.services.feishu_service.time.sleep", lambda _s: None)

    svc = FeishuService(
        Settings(
            _env_file=None,
            single_user_mode=False,
            feishu_app_id="cli_test",
            feishu_app_secret=SecretStr("sec_test"),
        )
    )
    builder.timeout.assert_called_once_with(15.0)

    # Non-retryable FeishuApiError must stop immediately without retrying.
    calls = 0

    def permanent_fail(_req):
        nonlocal calls
        calls += 1
        resp = Mock()
        resp.success.return_value = False
        resp.code = 230001
        return resp

    with pytest.raises(FeishuApiError):
        svc._execute(object(), permanent_fail)
    assert calls == 1

    # Retryable rate-limit error (99991400) DOES retry up to _max_attempts.
    calls = 0

    def rate_limit_fail(_req):
        nonlocal calls
        calls += 1
        resp = Mock()
        resp.success.return_value = False
        resp.code = 99991400
        return resp

    with pytest.raises(FeishuApiError):
        svc._execute(object(), rate_limit_fail)
    assert calls == 3

    # Pagination stops immediately if page_token repeats.
    pages = 0

    def stuck_page(_req):
        nonlocal pages
        pages += 1
        item = Mock(member_id=f"ou_{pages}", name=f"User {pages}")
        data = Mock(items=[item], has_more=True, page_token="same-token")
        resp = Mock(data=data)
        resp.success.return_value = True
        return resp

    svc._client.im.v1.chat_members.get = stuck_page
    members = svc.list_chat_members("oc_chat")
    assert pages == 2
    assert len(members) == 2


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://open.feishu.cn/open-apis/bot/v2/hook/abc",
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://localhost/hook",
    ],
)
def test_webhook_rejects_non_https_and_private_hosts(store, bad_url):
    client = Mock()
    result = notify.notify_single_user_scan_results(
        store,
        config("webhook", feishu_webhook_url=bad_url),
        job_id="demo",
        http_client=client,
    )
    assert result["failed"] == 1
    assert "FEISHU_WEBHOOK_URL" in result["error"]
    assert not client.mock_calls


def test_app_unknown_retries_with_same_request_id_while_webhook_unknown_does_not_resend(store):
    recipient = "ou_retry_user"
    app_settings = config("app", feishu_recipient_open_id=recipient)
    client = Mock(spec=FeishuService)
    client.send_card_to_user.side_effect = [FeishuTransportError("timeout"), "om_recovered"]
    with patch.object(notify, "delivery_allowed", return_value=True):
        first = notify.notify_single_user_scan_results(
            store, app_settings, job_id="demo", feishu_client=client
        )
        second = notify.notify_single_user_scan_results(
            store, app_settings, job_id="demo", feishu_client=client
        )
    assert first["unknown"] == 1 and second["sent"] == 1
    assert client.send_card_to_user.call_count == 2
    req1 = client.send_card_to_user.call_args_list[0].kwargs["request_id"]
    req2 = client.send_card_to_user.call_args_list[1].kwargs["request_id"]
    assert req1 == req2
    app_log = store.scalar(select(PushLog).where(PushLog.channel == "app"))
    assert app_log.status == "success" and app_log.message_id == "om_recovered"

    # Webhook mode must NOT auto-resend when previous attempt is "unknown".
    attempts = 0

    def timeout_then_ok(req):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("lost", request=req)
        return httpx.Response(200, json={"code": 0})

    wh_settings = config("webhook", feishu_webhook_url="https://robot.example.invalid/demo")
    with (
        httpx.Client(transport=httpx.MockTransport(timeout_then_ok)) as http,
        patch.object(notify, "delivery_allowed", return_value=True),
    ):
        wh1 = notify.notify_single_user_scan_results(
            store, wh_settings, job_id="demo", http_client=http
        )
        wh2 = notify.notify_single_user_scan_results(
            store, wh_settings, job_id="demo", http_client=http
        )
    assert wh1["unknown"] == 1 and wh2["unknown"] == 1
    assert attempts == 1


def test_webhook_bounded_read_rejects_oversized_body_and_content_length(store):
    oversized = b'{"code":0,"pad":"' + (b"x" * (65 * 1024)) + b'"}'

    def oversized_stream(_req):
        return httpx.Response(200, content=oversized)

    settings = config("webhook", feishu_webhook_url="https://robot.example.invalid/demo")
    with (
        httpx.Client(transport=httpx.MockTransport(oversized_stream)) as client,
        patch.object(notify, "delivery_allowed", return_value=True),
    ):
        res = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", http_client=client
        )
    assert res["unknown"] == 1 and res["sent"] == 0
    log = store.scalar(select(PushLog).where(PushLog.channel == "webhook"))
    assert log.status == "unknown" and log.error == "FeishuTransportError"

    # Also verify early rejection on oversized Content-Length header.
    def huge_header(_req):
        return httpx.Response(200, headers={"content-length": str(100 * 1024)}, content=b"{}")

    with (
        httpx.Client(transport=httpx.MockTransport(huge_header)) as client,
        pytest.raises(FeishuTransportError, match="size limit"),
    ):
        notify._post_webhook(settings, client, {"header": {}, "elements": []})


def test_webhook_closed_connection_peer_error_marked_unknown_and_not_resent(store, monkeypatch):
    from app.services.safe_http import ClosedConnectionPeerError

    settings = config(
        "webhook",
        feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/demo-token",
    )
    calls = 0

    def fake_post(_settings, _client, _card):
        nonlocal calls
        calls += 1
        raise ClosedConnectionPeerError("socket already closed")

    monkeypatch.setattr(notify, "_validate_webhook_url", lambda url, **_kw: url)
    monkeypatch.setattr(notify, "_post_webhook", fake_post)
    with patch.object(notify, "delivery_allowed", return_value=True):
        first = notify.notify_single_user_scan_results(store, settings, job_id="demo")
        second = notify.notify_single_user_scan_results(store, settings, job_id="demo")

    assert first["unknown"] == 1 and first["failed"] == 0 and first["sent"] == 0
    assert second["unknown"] == 1 and calls == 1
    log = store.scalar(select(PushLog).where(PushLog.channel == "webhook"))
    assert log.status == "unknown" and log.error == "ClosedConnectionPeerError"


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example.com/hook",
        "https://evil.example.com/open-apis/bot/v2/hook/abc",
        "https://open.feishu.cn/open-apis/other/abc",
        "https://open.feishu.cn/open-apis/bot/v2/hook/",
        "https://open.feishu.cn/open-apis/bot/v2/hook/a/b",
        "https://open.feishu.cn:8443/open-apis/bot/v2/hook/abc",
    ],
)
def test_webhook_resolve_enforces_official_feishu_or_lark_host(bad_url):
    from app.services.safe_http import UnsafeUrlError

    with pytest.raises(UnsafeUrlError):
        notify._validate_webhook_url(bad_url, resolve=True)


@pytest.mark.parametrize(
    "good_url",
    [
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc-123",
        "https://open.larksuite.com/open-apis/bot/v2/hook/xyz_789",
    ],
)
def test_webhook_resolve_accepts_official_feishu_and_lark_hosts(good_url, monkeypatch):
    monkeypatch.setattr(
        "app.services.safe_http.socket.getaddrinfo",
        lambda *_a, **_kw: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    assert notify._validate_webhook_url(good_url, resolve=True) == good_url


@pytest.mark.parametrize(
    "bad_open_id",
    ["oc_group_chat", "ou_with space", "ou_" + "a" * 130, "not_an_open_id", "ou_"],
)
def test_app_mode_rejects_malformed_recipient_open_id(bad_open_id):
    client = Mock()
    stats = notify.notify_single_user_scan_results(
        Mock(),
        config("app", feishu_recipient_open_id=bad_open_id),
        job_id="demo",
        feishu_client=client,
    )
    assert stats["failed"] == 1 and "FEISHU_RECIPIENT_OPEN_ID" in stats["error"]
    client.send_card_to_user.assert_not_called()


def test_decision_card_resilience_mobile_links_and_templates():
    paper = make_paper(7, "Robust Memory Systems")
    rec = make_recommendation(1, 7, LOCAL_CHAT, 1, job_id="job-1", status="pushed")
    snapshot = {
        "text_model": "minicpm",
        "decision": {
            "tier": "must_read",
            "critic_passed": True,
            "summary_zh": "核心摘要",
            "topic_fit": None,
            "evidence": [
                {"source_id": "doc-1", "locator": "Table 1"},  # missing observed -> skipped
                {"source_id": "doc-1", "page": 3, "locator": "Fig 2", "observed": "92.1%"},
                "malformed-entry",
            ],
        },
    }

    interactive_card = notify.build_decision_feishu_card(
        paper,
        rec,
        snapshot,
        workbench_url="http://127.0.0.1:3000",
        interactive=True,
        delivery_id="del-1",
        desktop_managed=True,
    )
    assert interactive_card["config"] == {"wide_screen_mode": True}
    assert interactive_card["header"]["template"] == "orange"
    md = interactive_card["elements"][0]["content"]
    assert "92.1%" in md and "Table 1" not in md
    # Put "查看原文" BEFORE the feedback action element so elements[-1] stays feedback.
    assert interactive_card["elements"][-2]["actions"][0]["text"]["content"] == "查看原文"
    assert interactive_card["elements"][-2]["actions"][0]["url"] == paper.url
    assert [a["value"]["type"] for a in interactive_card["elements"][-1]["actions"]] == [
        "interested",
        "not_relevant",
        "read_later",
    ]

    # Non-interactive desktop_managed replaces loopback workbench URL with paper URL.
    digest_snapshot = {
        "decision": {"tier": "daily_digest", "critic_passed": True, "topic_fit": None}
    }
    for loopback in ("http://localhost:3000", "http://127.0.0.1:8000", "http://[::1]:3000"):
        desktop_card = notify.build_decision_feishu_card(
            paper,
            rec,
            digest_snapshot,
            workbench_url=loopback,
            interactive=False,
            desktop_managed=True,
        )
        assert desktop_card["header"]["template"] == "turquoise"
        actions = desktop_card["elements"][-1]["actions"]
        assert len(actions) == 1
        assert actions[0]["text"]["content"] == "查看原文"
        assert actions[0]["url"] == paper.url

    # Unsafe javascript: URL is always stripped even when desktop_managed=False.
    unsafe_card = notify.build_decision_feishu_card(
        paper,
        rec,
        digest_snapshot,
        workbench_url="javascript:alert(1)",
        interactive=False,
        desktop_managed=False,
    )
    assert unsafe_card["elements"][-1]["actions"][0]["url"] == paper.url


@pytest.mark.parametrize("worker_online", [True, False])
def test_desktop_managed_interactive_buttons_gated_by_worker_online(
    store, monkeypatch, worker_online
):
    monkeypatch.setattr(notify, "is_feishu_worker_online", lambda: worker_online)
    settings = config(
        "app",
        desktop_managed=True,
        feishu_recipient_open_id="ou_desktop_user",
        admin_frontend_url="http://127.0.0.1:3000",
    )
    client = Mock(spec=FeishuService)
    client.send_card_to_user.return_value = "om_desktop_1"
    with patch.object(notify, "delivery_allowed", return_value=True):
        stats = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", feishu_client=client
        )
    assert stats["sent"] == 1
    card = client.send_card_to_user.call_args.args[1]
    last_actions = card["elements"][-1]["actions"]
    if worker_online:
        assert {a["value"]["type"] for a in last_actions} == {
            "interested",
            "not_relevant",
            "read_later",
        }
    else:
        assert len(last_actions) == 1
        assert "value" not in last_actions[0]
        assert last_actions[0]["text"]["content"] == "查看原文"
        assert "127.0.0.1" not in last_actions[0]["url"]


def test_feishu_service_applies_lark_domain(monkeypatch):
    import lark_oapi as lark

    builder = Mock()
    builder.app_id.return_value = builder
    builder.app_secret.return_value = builder
    builder.log_level.return_value = builder
    builder.timeout.return_value = builder
    builder.domain.return_value = builder
    builder.build.return_value = Mock()
    monkeypatch.setattr(lark.Client, "builder", lambda: builder)

    FeishuService(
        Settings(
            _env_file=None,
            single_user_mode=True,
            feishu_notification_mode="app",
            feishu_domain="lark",
            feishu_app_id="cli_lark",
            feishu_app_secret=SecretStr("sec_lark"),
        )
    )
    builder.domain.assert_called_once_with(lark.LARK_DOMAIN)

    builder.domain.reset_mock()
    FeishuService(
        Settings(
            _env_file=None,
            single_user_mode=True,
            feishu_notification_mode="app",
            feishu_domain="feishu",
            feishu_app_id="cli_cn",
            feishu_app_secret=SecretStr("sec_cn"),
        )
    )
    builder.domain.assert_not_called()


def test_structured_feishu_api_error_code_without_leaking_upstream_text(store, tmp_path):
    from app.services.desktop_delivery import read_feishu_meta

    settings = config(
        "app",
        workspace_settings_dir=tmp_path,
        feishu_recipient_open_id="ou_error_user",
    )
    client = Mock(spec=FeishuService)
    client.send_card_to_user.side_effect = FeishuApiError(
        "sensitive upstream payload token=xyz", error_code="230001"
    )
    with patch.object(notify, "delivery_allowed", return_value=True):
        stats = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", feishu_client=client
        )
    assert stats["failed"] == 1
    assert stats["error_code"] == "230001"
    log = store.scalar(select(PushLog).where(PushLog.channel == "app"))
    assert log.status == "failed"
    assert log.error == "FeishuApiError:230001"
    assert "sensitive" not in log.error and "xyz" not in log.error

    meta = read_feishu_meta(settings)
    assert meta.last_delivery_kind == "papers"
    assert meta.last_delivery_status == "failed"
    assert meta.last_delivery_error_code == "230001"
