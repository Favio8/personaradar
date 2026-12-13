import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from lark_oapi.ws import Client as WsClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.redis import get_redis
from app.db.models import PushLog
from app.db.session import SessionLocal
from app.services.commands import ALL_MENTION_KEY, mentions_bot
from app.services.feedback import handle_feedback
from app.services.message_handler import (
    IncomingMessage,
    MessageHandler,
    extract_text_content,
)
from app.services.single_user import LOCAL_SCHOLAR
from app.services.single_user_feishu import stable_delivery_id

logger = logging.getLogger(__name__)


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
    if not settings.feishu_app_id or not settings.feishu_app_secret.get_secret_value():
        raise RuntimeError("FEISHU_APP_ID and FEISHU_APP_SECRET are required")
    message_handler = None if settings.single_user_mode else MessageHandler()

    stop_event = threading.Event()
    ws_alive = threading.Event()
    executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="feishu-event")

    def heartbeat() -> None:
        redis = get_redis()
        while not stop_event.is_set():
            if ws_alive.is_set():
                try:
                    redis.set(
                        "research-radar:heartbeat:feishu",
                        datetime.now(UTC).isoformat(),
                        ex=300,
                    )
                except Exception:
                    logger.exception("Failed to write Feishu worker heartbeat")
            if stop_event.wait(30):
                break

    def _handle_message(event: P2ImMessageReceiveV1) -> None:
        try:
            incoming = build_incoming_message(event)
            if incoming is not None and message_handler is not None:
                message_handler.handle(incoming)
        except Exception:
            logger.exception("Unhandled Feishu message event")

    def _handle_card_action(data: Any) -> None:
        try:
            event = getattr(data, "event", None) or data
            action = getattr(event, "action", None)
            operator = getattr(event, "operator", None)
            context = getattr(event, "context", None)
            value_raw = getattr(action, "value", None) if action is not None else None
            value: dict[str, Any] = value_raw if isinstance(value_raw, dict) else {}
            if value.get("action") != "feedback":
                return
            open_id = ""
            if operator is not None:
                open_id = str(getattr(operator, "open_id", "") or "")
            if not open_id:
                logger.warning("card action missing operator open_id")
                return
            try:
                paper_id = int(str(value.get("paper_id")))
            except (TypeError, ValueError):
                logger.warning("card action has invalid paper_id=%s", value.get("paper_id"))
                return
            action_type = str(value.get("type") or "")
            message_id = None
            if context is not None:
                message_id = getattr(context, "open_message_id", None) or getattr(
                    context, "message_id", None
                )
            if settings.single_user_mode:
                job = str(value.get("job_id") or "")
                if (
                    open_id != settings.feishu_recipient_open_id.strip()
                    or not message_id
                    or action_type not in {"interested", "not_relevant", "read_later"}
                    or value.get("delivery_id") != stable_delivery_id(job, "app", paper_id, open_id)
                ):
                    return
                with SessionLocal() as session:
                    receipt = session.scalar(
                        select(PushLog).where(
                            PushLog.job_id == job,
                            PushLog.paper_id == paper_id,
                            PushLog.message_id == message_id,
                            PushLog.channel == "app",
                            PushLog.status == "success",
                        )
                    )
                    if not receipt or open_id not in (receipt.pushed_to_open_ids or []):
                        return
                open_id = LOCAL_SCHOLAR
            result = handle_feedback(
                open_id=open_id,
                action_type=action_type,
                paper_id=paper_id,
                card_message_id=str(message_id) if message_id else None,
            )
            logger.info("card feedback result=%s open_id=%s paper_id=%s", result, open_id, paper_id)
        except Exception:
            logger.exception("Unhandled Feishu card action event")

    def on_message(event: P2ImMessageReceiveV1) -> None:
        if not ws_alive.is_set():
            _handle_message(event)
            return
        try:
            executor.submit(_handle_message, event)
        except RuntimeError:
            logger.warning("Feishu event executor already shut down; dropping message event")

    def on_card_action(data: Any) -> None:
        if not ws_alive.is_set():
            _handle_card_action(data)
            return
        try:
            executor.submit(_handle_card_action, data)
        except RuntimeError:
            logger.warning("Feishu event executor already shut down; dropping card action event")

    event_handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .register_p2_card_action_trigger(on_card_action)
        .build()
    )
    client = WsClient(
        settings.feishu_app_id,
        settings.feishu_app_secret.get_secret_value(),
        log_level=lark.LogLevel.WARNING,
        event_handler=event_handler,
    )
    logger.info("Starting Feishu long-connection worker")
    try:
        ws_alive.set()
        threading.Thread(target=heartbeat, name="feishu-heartbeat", daemon=True).start()
        client.start()
    finally:
        ws_alive.clear()
        stop_event.set()
        executor.shutdown(wait=True)


if __name__ == "__main__":
    main()
