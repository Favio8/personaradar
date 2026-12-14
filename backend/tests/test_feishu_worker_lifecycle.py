import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import lark_oapi as lark
import lark_oapi.ws.client as lark_ws_client
import pytest
from lark_oapi.core.json import JSON as LARK_JSON
from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import PushLog
from app.services import single_user_feishu as notify
from app.services.feishu_service import FEISHU_HEARTBEAT_KEY, FeishuTransportError
from app.services.single_user import LOCAL_SCHOLAR
from app.workers import feishu_worker as worker
from tests.test_single_user_feishu_and_demo import store as store  # noqa: F401


def _settings(**kwargs) -> Settings:
    defaults = dict(
        _env_file=None,
        single_user_mode=True,
        feishu_notification_mode="app",
        feishu_domain="feishu",
        feishu_app_id="cli_demo",
        feishu_app_secret=SecretStr("sec_demo"),
        feishu_recipient_open_id="ou_initial",
    )
    defaults.update(kwargs)
    return Settings(**defaults)


def _make_card_event(
    *,
    action_type: str = "interested",
    paper_id: int = 1,
    job_id: str = "demo",
    open_id: str = "ou_initial",
    message_id: str = "om_card_1",
    delivery_id: str | None = None,
) -> Mock:
    event = Mock()
    event.event.action.value = {
        "action": "feedback",
        "type": action_type,
        "paper_id": str(paper_id),
        "job_id": job_id,
        "delivery_id": delivery_id or notify.stable_delivery_id(job_id, "app", paper_id, open_id),
    }
    event.event.operator.open_id = open_id
    event.event.context.open_message_id = message_id
    return event


def test_hot_recipient_update_uses_dynamic_get_settings(store: Session) -> None:
    initial = _settings(feishu_recipient_open_id="ou_old")
    updated = _settings(feishu_recipient_open_id="ou_new")
    active = {"settings": initial}

    sender = Mock()
    sender.send_card_to_user.return_value = "om_new_card"
    with patch.object(notify, "delivery_allowed", return_value=True):
        notify.notify_single_user_scan_results(store, updated, job_id="demo", feishu_client=sender)

    builder = Mock()
    fake_redis = Mock()
    with (
        patch.object(worker, "get_settings", side_effect=lambda: active["settings"]),
        patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
        patch.object(worker.threading, "Thread"),
        patch.object(worker, "WsClient"),
        patch.object(worker, "configure_logging"),
        patch.object(worker, "get_redis", return_value=fake_redis),
        patch.object(worker, "SessionLocal", return_value=store),
        patch.object(worker, "handle_feedback") as feedback,
    ):
        worker.main()
        handler = (
            builder.register_p2_im_message_receive_v1.return_value.register_p2_card_action_trigger.call_args.args[
                0
            ]
        )

        # Simulate hot recipient update in workspace settings without restarting worker.
        active["settings"] = updated

        # Stale startup recipient is now rejected.
        handler(_make_card_event(open_id="ou_old", message_id="om_new_card"))
        feedback.assert_not_called()

        # Updated recipient is accepted immediately.
        handler(_make_card_event(open_id="ou_new", message_id="om_new_card"))
        feedback.assert_called_once_with(
            open_id=LOCAL_SCHOLAR,
            action_type="interested",
            paper_id=1,
            card_message_id="om_new_card",
        )


def test_lark_domain_passed_to_ws_client() -> None:
    lark_settings = _settings(feishu_domain="lark")
    feishu_settings = _settings(feishu_domain="feishu")
    fake_redis = Mock()

    for current, expect_domain in ((lark_settings, lark.LARK_DOMAIN), (feishu_settings, None)):
        builder = Mock()
        with (
            patch.object(worker, "get_settings", return_value=current),
            patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
            patch.object(worker.threading, "Thread"),
            patch.object(worker, "WsClient") as ws_cls,
            patch.object(worker, "configure_logging"),
            patch.object(worker, "get_redis", return_value=fake_redis),
        ):
            worker.main()
            kwargs = ws_cls.call_args.kwargs
            if expect_domain is None:
                assert "domain" not in kwargs
            else:
                assert kwargs["domain"] == expect_domain


def test_reconnect_hooks_update_heartbeat_ready_marker_and_ws_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready_file = tmp_path / "ready-feishu.tmp"
    monkeypatch.setenv("PERSONARADAR_SERVICE_READY", str(ready_file))

    settings = _settings(feishu_recipient_open_id="ou_live")
    builder = Mock()
    fake_redis = Mock()
    ws_instance = Mock()
    submitted_during_disconnect: list[object] = []

    def fake_start() -> None:
        handler = (
            builder.register_p2_im_message_receive_v1.return_value.register_p2_card_action_trigger.call_args.args[
                0
            ]
        )
        # Drop connection -> clears ws_alive and removes Redis heartbeat immediately.
        ws_instance.on_reconnecting()
        fake_redis.delete.assert_called_with(FEISHU_HEARTBEAT_KEY)
        assert not ready_file.exists()

        # While ws_alive is cleared, on_card_action falls back to synchronous path (not executor).
        with patch.object(worker, "SessionLocal") as session_local:
            session_local.return_value.__enter__.return_value.scalar.return_value = None
            resp_offline = handler(_make_card_event(open_id="ou_live"))
            assert isinstance(resp_offline, P2CardActionTriggerResponse)
            assert resp_offline.toast is None
            submitted_during_disconnect.append(session_local.call_count)

        # Reconnect -> restores ws_alive, writes ready marker, writes immediate Redis heartbeat.
        ws_instance.on_reconnected()
        assert ready_file.read_text(encoding="utf-8") == "ready"
        assert fake_redis.set.call_count == 1
        assert fake_redis.set.call_args.args[0] == FEISHU_HEARTBEAT_KEY
        assert fake_redis.set.call_args.kwargs["ex"] == 300

        # Now ws_alive is restored -> returns toast immediately via async executor path.
        resp_online = handler(_make_card_event(open_id="ou_live", action_type="read_later"))
        assert isinstance(resp_online, P2CardActionTriggerResponse)
        assert resp_online.toast is not None
        assert resp_online.toast.type == "info"
        assert resp_online.toast.content == "已加入稍后阅读"

    ws_instance.start.side_effect = fake_start

    with (
        patch.object(worker, "get_settings", return_value=settings),
        patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
        patch.object(worker.threading, "Thread"),
        patch.object(worker, "WsClient", return_value=ws_instance),
        patch.object(worker, "configure_logging"),
        patch.object(worker, "get_redis", return_value=fake_redis),
        patch.object(worker, "SessionLocal") as session_local,
    ):
        session_local.return_value.__enter__.return_value.scalar.return_value = None
        worker.main()

    assert submitted_during_disconnect == [1]
    # Clean shutdown in finally also deletes heartbeat key.
    assert fake_redis.delete.call_count >= 2


def test_on_card_action_returns_immediate_chinese_toast_when_ws_alive() -> None:
    recipient = "ou_toast_user"
    settings = _settings(feishu_recipient_open_id=recipient)
    receipt = PushLog(
        job_id="demo",
        chat_id="feishu:app:demo",
        paper_id=1,
        channel="app",
        status="success",
        message_id="om_toast",
        pushed_to_open_ids=[recipient],
    )

    def _make_session() -> Mock:
        sess = Mock()
        sess.__enter__ = Mock(return_value=sess)
        sess.__exit__ = Mock(return_value=None)
        sess.scalar.return_value = receipt
        return sess

    builder = Mock()
    fake_redis = Mock()
    ws_instance = Mock()
    responses: dict[str, P2CardActionTriggerResponse] = {}
    feedback_called = threading.Event()
    calls_lock = threading.Lock()
    recorded_calls: list[dict[str, object]] = []

    def fake_feedback(**kwargs) -> dict[str, object]:
        with calls_lock:
            recorded_calls.append(kwargs)
            if len(recorded_calls) == 3:
                feedback_called.set()
        return {"ok": True}

    def fake_start() -> None:
        handler = (
            builder.register_p2_im_message_receive_v1.return_value.register_p2_card_action_trigger.call_args.args[
                0
            ]
        )
        for kind in ("interested", "not_relevant", "read_later"):
            responses[kind] = handler(
                _make_card_event(action_type=kind, open_id=recipient, message_id="om_toast")
            )
        # Unauthorized click must receive empty response (no toast) and not invoke feedback.
        responses["unauthorized"] = handler(
            _make_card_event(action_type="interested", open_id="ou_intruder", message_id="om_toast")
        )
        assert feedback_called.wait(timeout=5.0)

    ws_instance.start.side_effect = fake_start

    with (
        patch.object(worker, "_CONFIG_WATCH_INTERVAL_SECONDS", 60.0),
        patch.object(worker, "_HEARTBEAT_INTERVAL_SECONDS", 60.0),
        patch.object(worker, "get_settings", return_value=settings),
        patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
        patch.object(worker, "WsClient", return_value=ws_instance),
        patch.object(worker, "configure_logging"),
        patch.object(worker, "get_redis", return_value=fake_redis),
        patch.object(worker, "SessionLocal", side_effect=_make_session),
        patch.object(worker, "handle_feedback", side_effect=fake_feedback),
    ):
        worker.main()

    expected_toasts = {
        "interested": "已记录：感兴趣",
        "not_relevant": "已记录：不相关",
        "read_later": "已加入稍后阅读",
    }
    for kind, expected_text in expected_toasts.items():
        resp = responses[kind]
        assert isinstance(resp, P2CardActionTriggerResponse)
        assert resp.toast is not None
        assert resp.toast.type == "info"
        assert resp.toast.content == expected_text
        serialized = json.loads(LARK_JSON.marshal(resp))
        assert serialized == {"toast": {"type": "info", "content": expected_text}}

    assert responses["unauthorized"].toast is None
    assert {call["action_type"] for call in recorded_calls} == {
        "interested",
        "not_relevant",
        "read_later",
    }
    assert all(call["open_id"] == LOCAL_SCHOLAR for call in recorded_calls)


def test_unknown_push_log_receipt_is_reconciled_on_card_action(store: Session) -> None:
    recipient = "ou_timeout_user"
    settings = _settings(feishu_recipient_open_id=recipient)
    sender = Mock()
    sender.send_card_to_user.side_effect = FeishuTransportError("lost response after delivery")

    with patch.object(notify, "delivery_allowed", return_value=True):
        stats = notify.notify_single_user_scan_results(
            store, settings, job_id="demo", feishu_client=sender
        )
    assert stats["unknown"] == 1
    expected_delivery_id = notify.stable_delivery_id("demo", "app", 1, recipient)
    log_before = store.scalar(select(PushLog).where(PushLog.channel == "app"))
    assert log_before is not None
    assert log_before.status == "unknown"
    assert log_before.message_id == expected_delivery_id
    assert not log_before.pushed_to_open_ids

    builder = Mock()
    fake_redis = Mock()
    with (
        patch.object(worker, "get_settings", return_value=settings),
        patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
        patch.object(worker.threading, "Thread"),
        patch.object(worker, "WsClient"),
        patch.object(worker, "configure_logging"),
        patch.object(worker, "get_redis", return_value=fake_redis),
        patch.object(worker, "SessionLocal", return_value=store),
        patch.object(worker, "handle_feedback") as feedback,
    ):
        worker.main()
        handler = (
            builder.register_p2_im_message_receive_v1.return_value.register_p2_card_action_trigger.call_args.args[
                0
            ]
        )

        # User clicks on the delivered card whose send HTTP response timed out.
        handler(
            _make_card_event(
                action_type="interested",
                open_id=recipient,
                message_id="om_recovered_123",
                delivery_id=expected_delivery_id,
            )
        )
        feedback.assert_called_once_with(
            open_id=LOCAL_SCHOLAR,
            action_type="interested",
            paper_id=1,
            card_message_id="om_recovered_123",
        )

        log_after = store.scalar(select(PushLog).where(PushLog.channel == "app"))
        assert log_after is not None
        assert log_after.status == "success"
        assert log_after.message_id == "om_recovered_123"
        assert log_after.pushed_to_open_ids == [recipient]
        assert log_after.error is None
        assert log_after.pushed_at is not None

        # Subsequent click with a different message_id is rejected now that receipt is reconciled.
        handler(
            _make_card_event(
                action_type="not_relevant",
                open_id=recipient,
                message_id="om_forged_other",
                delivery_id=expected_delivery_id,
            )
        )
        assert feedback.call_count == 1

        # Subsequent click on the reconciled message_id succeeds normally.
        handler(
            _make_card_event(
                action_type="read_later",
                open_id=recipient,
                message_id="om_recovered_123",
                delivery_id=expected_delivery_id,
            )
        )
        assert feedback.call_count == 2


def test_patch_ws_client_sets_timeout_proxy_and_initial_connect_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready_file = tmp_path / "ready-real.tmp"
    monkeypatch.setenv("PERSONARADAR_SERVICE_READY", str(ready_file))

    client = worker._DEFAULT_WS_CLIENT(
        "cli_real",
        "sec_real",
        log_level=lark.LogLevel.WARNING,
        domain=lark.LARK_DOMAIN,
    )
    connected = threading.Event()
    worker._patch_ws_client(client, on_connected=connected.set, timeout=15.0)

    captured: dict[str, object] = {}

    class _FakeResp:
        status_code = 200
        content = json.dumps(
            {
                "code": 0,
                "data": {
                    "URL": "wss://msg-frontier.larksuite.com/ws/v2?device_id=dev1&service_id=42"
                },
            }
        ).encode("utf-8")

    def fake_post(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _FakeResp()

    orig_requests = lark_ws_client.requests
    proxy_settings = _settings(topic_search_proxy="http://127.0.0.1:7890")
    with (
        patch.object(worker, "get_settings", return_value=proxy_settings),
        patch.object(lark_ws_client.requests, "post", side_effect=fake_post),
    ):
        url = client._get_conn_url()

    assert url.startswith("wss://msg-frontier.larksuite.com")
    assert captured["url"] == lark.LARK_DOMAIN + "/callback/ws/endpoint"
    assert captured["kwargs"]["timeout"] == 15.0
    assert captured["kwargs"]["proxies"] == {
        "http": "http://127.0.0.1:7890",
        "https": "http://127.0.0.1:7890",
    }
    # Global requests module on lark_ws_client must be restored after call.
    assert lark_ws_client.requests is orig_requests

    # Initial _connect() triggers on_connected only when handshake succeeds.
    async def _exercise_connect() -> None:
        with (
            patch.object(client, "_get_conn_url", return_value=url),
            patch.object(lark_ws_client.websockets, "connect", side_effect=OSError("net down")),
        ):
            with pytest.raises(OSError):
                await client._connect()
            assert not connected.is_set()

        fake_conn = Mock()

        async def _fake_ws_connect(*_args, **_kwargs):
            return fake_conn

        with (
            patch.object(client, "_get_conn_url", return_value=url),
            patch.object(lark_ws_client.websockets, "connect", side_effect=_fake_ws_connect),
            patch.object(lark_ws_client.loop, "create_task", side_effect=lambda coro: coro.close()),
        ):
            await client._connect()
            assert connected.is_set()

    asyncio.run(_exercise_connect())


def test_config_watcher_exits_cleanly_on_credential_or_mode_change() -> None:
    initial = _settings(feishu_notification_mode="app", feishu_app_secret=SecretStr("sec_1"))
    changed = _settings(feishu_notification_mode="off", feishu_app_secret=SecretStr("sec_1"))
    state = {"settings": initial}

    builder = Mock()
    fake_redis = Mock()
    ws_instance = Mock()
    reload_called = threading.Event()

    def fake_exit() -> None:
        reload_called.set()

    def fake_start() -> None:
        state["settings"] = changed
        assert reload_called.wait(timeout=3.0)

    ws_instance.start.side_effect = fake_start

    with (
        patch.object(worker, "_CONFIG_WATCH_INTERVAL_SECONDS", 0.02),
        patch.object(worker, "_HEARTBEAT_INTERVAL_SECONDS", 60.0),
        patch.object(worker, "get_settings", side_effect=lambda: state["settings"]),
        patch.object(worker.lark.EventDispatcherHandler, "builder", return_value=builder),
        patch.object(worker, "WsClient", return_value=ws_instance),
        patch.object(worker, "configure_logging"),
        patch.object(worker, "get_redis", return_value=fake_redis),
        patch.object(worker, "_exit_for_reload", side_effect=fake_exit),
    ):
        worker.main()

    assert reload_called.is_set()
    fake_redis.delete.assert_called_with(FEISHU_HEARTBEAT_KEY)
