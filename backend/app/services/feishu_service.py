import json
import logging
import time
from collections.abc import Callable
from uuid import uuid4

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# Total attempts (1 initial + retries) for a single Feishu API call. Requests
# carry a stable ``uuid`` so Feishu de-duplicates them, which makes retrying a
# transient failure safe against sending duplicate messages.
_MAX_ATTEMPTS = 3
_MAX_CHAT_MEMBER_PAGES = 200
_CLIENT_TIMEOUT_SECONDS = 15.0


class FeishuApiError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class FeishuTransportError(FeishuApiError):
    """The server may have accepted a request whose response was lost."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message, retryable=retryable)


class FeishuService:
    def __init__(
        self, settings: Settings | None = None, *, max_attempts: int = _MAX_ATTEMPTS
    ) -> None:
        self._max_attempts = max(1, min(max_attempts, _MAX_ATTEMPTS))
        config = settings or get_settings()
        if config.single_user_mode and config.feishu_notification_mode != "app":
            raise FeishuApiError("Feishu delivery is disabled in single-user mode")
        if not config.feishu_app_id or not config.feishu_app_secret.get_secret_value():
            raise FeishuApiError("FEISHU_APP_ID and FEISHU_APP_SECRET are required")
        # Local workspaces can use the same task modules without importing the Feishu SDK.
        import lark_oapi as lark

        self._client = (
            lark.Client.builder()
            .app_id(config.feishu_app_id)
            .app_secret(config.feishu_app_secret.get_secret_value())
            .log_level(lark.LogLevel.WARNING)
            .timeout(_CLIENT_TIMEOUT_SECONDS)
            .build()
        )

    @staticmethod
    def _ensure_success(response: object) -> None:
        success = getattr(response, "success", None)
        if not callable(success) or not success():
            code = getattr(response, "code", "unknown")
            raise FeishuApiError(f"Feishu API error {code}", retryable=str(code) == "99991400")

    def _execute(self, request: object, sender: Callable[[object], object]) -> object:
        """Send a prebuilt request, retrying transient failures with backoff.

        The request (and its idempotency ``uuid``) is built once by the caller
        and reused across attempts, so a retry never produces a duplicate
        message even if a prior attempt actually reached Feishu.
        """
        last_error: Exception | None = None
        for attempt in range(getattr(self, "_max_attempts", _MAX_ATTEMPTS)):
            try:
                response = sender(request)
                self._ensure_success(response)
                return response
            except FeishuApiError as exc:
                if not exc.retryable:
                    raise
                last_error = exc
            except Exception as exc:  # transport/network errors from the SDK
                last_error = FeishuTransportError(
                    f"Feishu API request failed: {type(exc).__name__}",
                    retryable=True,
                )
            if attempt < getattr(self, "_max_attempts", _MAX_ATTEMPTS) - 1:
                logger.warning(
                    "Feishu API call failed (attempt %d/%d): %s",
                    attempt + 1,
                    _MAX_ATTEMPTS,
                    last_error,
                )
                time.sleep(2**attempt)
        assert last_error is not None
        raise last_error

    def reply_text(self, message_id: str, text: str) -> str | None:
        from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

        body = (
            ReplyMessageRequestBody.builder()
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .uuid(str(uuid4()))
            .build()
        )
        request = ReplyMessageRequest.builder().message_id(message_id).request_body(body).build()
        response = self._execute(request, self._client.im.v1.message.reply)
        data = getattr(response, "data", None)
        return getattr(data, "message_id", None)

    def send_card(
        self,
        chat_id: str,
        card: dict[str, object],
        *,
        request_id: str | None = None,
    ) -> str | None:
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        body = (
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("interactive")
            .content(json.dumps(card, ensure_ascii=False))
            .uuid(request_id or str(uuid4()))
            .build()
        )
        request = (
            CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
        )
        response = self._execute(request, self._client.im.v1.message.create)
        data = getattr(response, "data", None)
        return getattr(data, "message_id", None)

    def send_card_to_user(
        self,
        open_id: str,
        card: dict[str, object],
        *,
        request_id: str | None = None,
    ) -> str | None:
        """Send an interactive card to a member's private chat with the bot.

        Requires the app to be visible to the user (availability scope in the
        Feishu admin console); otherwise the API call fails.
        """
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        body = (
            CreateMessageRequestBody.builder()
            .receive_id(open_id)
            .msg_type("interactive")
            .content(json.dumps(card, ensure_ascii=False))
            .uuid(request_id or str(uuid4()))
            .build()
        )
        request = (
            CreateMessageRequest.builder().receive_id_type("open_id").request_body(body).build()
        )
        response = self._execute(request, self._client.im.v1.message.create)
        data = getattr(response, "data", None)
        return getattr(data, "message_id", None)

    def list_chat_members(self, chat_id: str) -> list[dict[str, str | None]]:
        """Fetch all members of a group chat as ``{open_id, name}`` entries.

        ``name`` is the member's in-chat display name (group nickname when set,
        otherwise the Feishu profile name). Requires the bot to be in the chat.
        """
        from lark_oapi.api.im.v1 import GetChatMembersRequest

        members: list[dict[str, str | None]] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(_MAX_CHAT_MEMBER_PAGES):
            builder = (
                GetChatMembersRequest.builder()
                .chat_id(chat_id)
                .member_id_type("open_id")
                .page_size(100)
            )
            if page_token:
                builder = builder.page_token(page_token)
            response = self._execute(builder.build(), self._client.im.v1.chat_members.get)
            data = getattr(response, "data", None)
            for item in getattr(data, "items", None) or []:
                open_id = getattr(item, "member_id", None)
                if open_id:
                    members.append(
                        {"open_id": open_id, "name": getattr(item, "name", None) or None}
                    )
            next_token = getattr(data, "page_token", None)
            if not getattr(data, "has_more", False) or not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(next_token)
            page_token = next_token
        return members

    def send_text(self, chat_id: str, text: str) -> str | None:
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        body = (
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .uuid(str(uuid4()))
            .build()
        )
        request = (
            CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
        )
        response = self._execute(request, self._client.im.v1.message.create)
        data = getattr(response, "data", None)
        return getattr(data, "message_id", None)
