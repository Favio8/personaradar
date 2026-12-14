import contextlib
import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import lark_oapi as lark
import lark_oapi.ws.client as lark_ws_client
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    CallBackToast,
    P2CardActionTriggerResponse,
)
from lark_oapi.ws import Client as WsClient
from sqlalchemy import and_, or_, select

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.redis import get_redis
from app.db.models import PushLog
from app.db.session import SessionLocal
from app.services.commands import ALL_MENTION_KEY, mentions_bot
from app.services.feedback import handle_feedback
from app.services.feishu_service import FEISHU_HEARTBEAT_KEY
from app.services.message_handler import (
    IncomingMessage,
    MessageHandler,
    extract_text_content,
)
from app.services.single_user import LOCAL_SCHOLAR
from app.services.single_user_feishu import stable_delivery_id

logger = logging.getLogger(__name__)

_DEFAULT_WS_CLIENT = WsClient
_WS_ENDPOINT_TIMEOUT_SECONDS = 15.0
_CONFIG_WATCH_INTERVAL_SECONDS = 5.0
_HEARTBEAT_INTERVAL_SECONDS = 30.0
_HEARTBEAT_TTL_SECONDS = 300
_WS_REQUESTS_PATCH_LOCK = threading.Lock()

_SINGLE_USER_FEEDBACK_ACTIONS = frozenset({"interested", "not_relevant", "read_later"})
_FEEDBACK_TOAST_TEXT: dict[str, str] = {
    "interested": "已记录：感兴趣",
    "not_relevant": "已记录：不相关",
    "read_later": "已加入稍后阅读",
    "deep_dive": "已记录：深度解读意向",
}


class _TimeoutRequestsProxy:
    """Wrap lark_oapi.ws.client.requests so endpoint discovery never hangs without a timeout."""

    def __init__(
        self,
        base_requests: Any,
        *,
        timeout: float,
        proxies: dict[str, str] | None = None,
    ) -> None:
        self._base = base_requests
        self._timeout = timeout
        self._proxies = proxies

    def post(self, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout", self._timeout)
        if self._proxies and "proxies" not in kwargs:
            kwargs["proxies"] = self._proxies
        return self._base.post(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


def _feishu_config_signature(settings: Settings) -> tuple[str, str, str, str]:
    return (
        settings.feishu_notification_mode,
        settings.feishu_app_id.strip(),
        settings.feishu_app_secret.get_secret_value().strip(),
        settings.feishu_domain,
    )


def _write_ready_marker() -> None:
    ready_file = os.environ.get("PERSONARADAR_SERVICE_READY", "").strip()
    if not ready_file:
        return
    target = Path(ready_file)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text("ready", encoding="utf-8")
        try:
            os.replace(temp, target)
        except PermissionError:
            target.write_text("ready", encoding="utf-8")
    except OSError:
        logger.warning("Failed to write Feishu ready marker %s", target, exc_info=True)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


def _write_heartbeat() -> None:
    try:
        get_redis().set(
            FEISHU_HEARTBEAT_KEY,
            datetime.now(UTC).isoformat(),
            ex=_HEARTBEAT_TTL_SECONDS,
        )
    except Exception:
        logger.exception("Failed to write Feishu worker heartbeat")


def _clear_heartbeat() -> None:
    try:
        get_redis().delete(FEISHU_HEARTBEAT_KEY)
    except Exception:
        logger.debug("Best-effort Feishu heartbeat cleanup skipped", exc_info=True)


def _exit_for_reload() -> None:
    os._exit(0)


def _patch_ws_client(
    client: Any,
    *,
    on_connected: Callable[[], None],
    timeout: float = _WS_ENDPOINT_TIMEOUT_SECONDS,
) -> None:
    """Add HTTP timeout/proxy support and initial-connect hook to a real lark_oapi WsClient."""
    orig_get_conn_url = client._get_conn_url

    def _get_conn_url_with_timeout() -> str:
        proxy = ""
        try:
            proxy = get_settings().topic_search_proxy.strip()
        except Exception:
            logger.debug("Could not read topic_search_proxy for Feishu WS endpoint", exc_info=True)
        proxies = {"http": proxy, "https": proxy} if proxy else None
        with _WS_REQUESTS_PATCH_LOCK:
            orig_requests = lark_ws_client.requests
            lark_ws_client.requests = _TimeoutRequestsProxy(
                orig_requests,
                timeout=timeout,
                proxies=proxies,
            )
            try:
                return str(orig_get_conn_url())
            finally:
                lark_ws_client.requests = orig_requests

    client._get_conn_url = _get_conn_url_with_timeout

    initial_connected = threading.Event()
    orig_connect = client._connect

    async def _tracked_connect() -> None:
        await orig_connect()
        if not initial_connected.is_set():
            initial_connected.set()
            on_connected()

    client._connect = _tracked_connect


def _parse_card_feedback(
    data: Any,
) -> tuple[str, int, str, str | None, dict[str, Any]] | None:
    event = getattr(data, "event", None) or data
    action = getattr(event, "action", None)
    operator = getattr(event, "operator", None)
    context = getattr(event, "context", None)
    value_raw = getattr(action, "value", None) if action is not None else None
    value: dict[str, Any] = value_raw if isinstance(value_raw, dict) else {}
    if value.get("action") != "feedback":
        return None
    open_id = ""
    if operator is not None:
        open_id = str(getattr(operator, "open_id", "") or "")
    if not open_id:
        logger.warning("card action missing operator open_id")
        return None
    try:
        paper_id = int(str(value.get("paper_id")))
    except (TypeError, ValueError):
        logger.warning("card action has invalid paper_id=%s", value.get("paper_id"))
        return None
    if paper_id <= 0:
        logger.warning("card action has non-positive paper_id=%s", paper_id)
        return None
    action_type = str(value.get("type") or "")
    message_id = None
    if context is not None:
        message_id = getattr(context, "open_message_id", None) or getattr(
            context, "message_id", None
        )
    return open_id, paper_id, action_type, (str(message_id) if message_id else None), value


def _is_allowed_feedback(
    current_settings: Settings,
    open_id: str,
    paper_id: int,
    action_type: str,
    message_id: str | None,
    value: dict[str, Any],
) -> bool:
    if current_settings.single_user_mode:
        job = str(value.get("job_id") or "")
        expected_delivery_id = stable_delivery_id(job, "app", paper_id, open_id)
        return (
            current_settings.feishu_notification_mode == "app"
            and open_id == current_settings.feishu_recipient_open_id.strip()
            and bool(message_id)
            and action_type in _SINGLE_USER_FEEDBACK_ACTIONS
            and value.get("delivery_id") == expected_delivery_id
        )
    return action_type in _FEEDBACK_TOAST_TEXT


def _toast_response(action_type: str | None) -> P2CardActionTriggerResponse:
    response = P2CardActionTriggerResponse()
    content = _FEEDBACK_TOAST_TEXT.get(action_type or "")
    if content:
        toast = CallBackToast()
        toast.type = "info"
        toast.content = content
        response.toast = toast
    return response


def build_incoming_message(event: P2ImMessageReceiveV1) -> IncomingMessage | None:
    if event.event is None or event.event.message is None or event.event.sender is None:
        return None
    message = event.event.message
    sender = event.event.sender
    sender_id = sender.sender_id
    if (
        message.chat_type not in {"group", "p2p"}
        or sender_id is None
        or not sender_id.open_id
        or not message.message_id
        or not message.chat_id
    ):
        return None
    if message.message_type != "text":
        # Non-text group messages stay silent; private ones pass through so the
        # handler can explain that only text commands are supported.
        if message.chat_type != "p2p":
            return None
        return IncomingMessage(
            message_id=message.message_id,
            chat_id=message.chat_id,
            open_id=sender_id.open_id,
            user_id=sender_id.user_id,
            tenant_key=sender.tenant_key,
            text="",
            mention_keys=[],
            chat_type="p2p",
            message_type=message.message_type or "",
        )
    if not message.content:
        return None
    mentions = message.mentions or []
    raw_text = extract_text_content(message.content)
    if (
        message.chat_type == "group"
        and any(mention.key == ALL_MENTION_KEY for mention in mentions)
        and not mentions_bot([mention.name for mention in mentions], raw_text)
    ):
        # @everyone broadcasts reach the bot too; stay silent unless the bot
        # itself was explicitly mentioned alongside the broadcast.
        logger.debug("Ignoring @all broadcast message %s", message.message_id)
        return None
    mention_keys = [mention.key for mention in mentions if mention.key is not None]
    return IncomingMessage(
        message_id=message.message_id,
        chat_id=message.chat_id,
        open_id=sender_id.open_id,
        user_id=sender_id.user_id,
        tenant_key=sender.tenant_key,
        text=raw_text,
        mention_keys=mention_keys,
        chat_type=message.chat_type,
    )


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.single_user_mode and settings.feishu_notification_mode != "app":
        logger.info("Feishu listener disabled in single-user mode")
        return
    app_id = settings.feishu_app_id.strip()
    app_secret = settings.feishu_app_secret.get_secret_value().strip()
    if not app_id or not app_secret:
        raise RuntimeError("FEISHU_APP_ID and FEISHU_APP_SECRET are required")
    startup_sig = _feishu_config_signature(settings)
    message_handler = None if settings.single_user_mode else MessageHandler()

    stop_event = threading.Event()
    ws_alive = threading.Event()
    executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="feishu-event")

    def heartbeat() -> None:
        while not stop_event.is_set():
            if ws_alive.is_set():
                _write_heartbeat()
            if stop_event.wait(_HEARTBEAT_INTERVAL_SECONDS):
                break

    def watch_config() -> None:
        while not stop_event.wait(_CONFIG_WATCH_INTERVAL_SECONDS):
            try:
                current = get_settings()
            except Exception:
                logger.warning("Failed to reload settings in Feishu config watcher", exc_info=True)
                continue
            if _feishu_config_signature(current) != startup_sig:
                logger.info("Feishu configuration changed; exiting cleanly for reload")
                ws_alive.clear()
                stop_event.set()
                _clear_heartbeat()
                _exit_for_reload()
                return

    def _on_connected() -> None:
        ws_alive.set()
        _write_ready_marker()
        _write_heartbeat()

    def _on_reconnecting() -> None:
        ws_alive.clear()
        _clear_heartbeat()

    def _on_reconnected() -> None:
        _on_connected()

    def _handle_message(event: P2ImMessageReceiveV1) -> None:
        try:
            incoming = build_incoming_message(event)
            if incoming is not None and message_handler is not None:
                message_handler.handle(incoming)
        except Exception:
            logger.exception("Unhandled Feishu message event")

    def _handle_card_action(data: Any) -> str | None:
        try:
            parsed = _parse_card_feedback(data)
            if parsed is None:
                return None
            open_id, paper_id, action_type, message_id, value = parsed
            current_settings = get_settings()
            if current_settings.single_user_mode:
                job = str(value.get("job_id") or "")
                expected_delivery_id = stable_delivery_id(job, "app", paper_id, open_id)
                if not _is_allowed_feedback(
                    current_settings, open_id, paper_id, action_type, message_id, value
                ):
                    return None
                assert message_id is not None
                with SessionLocal() as session:
                    receipt = session.scalar(
                        select(PushLog)
                        .where(
                            PushLog.job_id == job,
                            PushLog.paper_id == paper_id,
                            PushLog.channel == "app",
                            PushLog.status.in_(("success", "unknown")),
                            or_(
                                and_(
                                    PushLog.status == "success",
                                    PushLog.message_id == message_id,
                                ),
                                and_(
                                    PushLog.status == "unknown",
                                    PushLog.message_id == expected_delivery_id,
                                ),
                            ),
                        )
                        .with_for_update()
                    )
                    if receipt is None:
                        return None
                    if receipt.status == "success":
                        if open_id not in (receipt.pushed_to_open_ids or []):
                            return None
                    else:
                        # Reconcile an unknown receipt proven by matching delivery_id + open_id.
                        receipt.status = "success"
                        receipt.message_id = message_id
                        receipt.pushed_to_open_ids = [open_id]
                        receipt.error = None
                        if receipt.pushed_at is None:
                            receipt.pushed_at = datetime.now(UTC)
                        session.commit()
                open_id = LOCAL_SCHOLAR
            result = handle_feedback(
                open_id=open_id,
                action_type=action_type,
                paper_id=paper_id,
                card_message_id=message_id,
            )
            logger.info("card feedback result=%s open_id=%s paper_id=%s", result, open_id, paper_id)
            return action_type
        except Exception:
            logger.exception("Unhandled Feishu card action event")
            return None

    def on_message(event: P2ImMessageReceiveV1) -> None:
        if not ws_alive.is_set():
            _handle_message(event)
            return
        try:
            executor.submit(_handle_message, event)
        except RuntimeError:
            logger.warning("Feishu event executor already shut down; dropping message event")

    def on_card_action(data: Any) -> P2CardActionTriggerResponse:
        if not ws_alive.is_set():
            handled = _handle_card_action(data)
            return _toast_response(handled)
        parsed = _parse_card_feedback(data)
        if parsed is None:
            return P2CardActionTriggerResponse()
        open_id, paper_id, action_type, message_id, value = parsed
        try:
            current_settings = get_settings()
        except Exception:
            logger.exception("Failed to load settings during Feishu card action")
            return P2CardActionTriggerResponse()
        if not _is_allowed_feedback(
            current_settings, open_id, paper_id, action_type, message_id, value
        ):
            return P2CardActionTriggerResponse()
        try:
            executor.submit(_handle_card_action, data)
        except RuntimeError:
            logger.warning("Feishu event executor already shut down; dropping card action event")
            return P2CardActionTriggerResponse()
        return _toast_response(action_type)

    event_handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .register_p2_card_action_trigger(on_card_action)
        .build()
    )
    ws_kwargs: dict[str, Any] = {
        "log_level": lark.LogLevel.WARNING,
        "event_handler": event_handler,
    }
    if settings.feishu_domain == "lark":
        ws_kwargs["domain"] = lark.LARK_DOMAIN
    client = WsClient(app_id, app_secret, **ws_kwargs)
    client.on_reconnecting = _on_reconnecting
    client.on_reconnected = _on_reconnected
    is_real_client = isinstance(client, _DEFAULT_WS_CLIENT)
    if is_real_client:
        _patch_ws_client(client, on_connected=_on_connected)

    logger.info("Starting Feishu long-connection worker (domain=%s)", settings.feishu_domain)
    try:
        if not is_real_client:
            ws_alive.set()
        threading.Thread(target=heartbeat, name="feishu-heartbeat", daemon=True).start()
        if settings.single_user_mode:
            threading.Thread(target=watch_config, name="feishu-config-watch", daemon=True).start()
        client.start()
    finally:
        ws_alive.clear()
        stop_event.set()
        _clear_heartbeat()
        executor.shutdown(wait=True)


if __name__ == "__main__":
    main()
