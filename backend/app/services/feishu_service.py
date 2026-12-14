import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# Total attempts (1 initial + retries) for a single Feishu API call. Requests
# carry a stable ``uuid`` so Feishu de-duplicates them, which makes retrying a
# transient failure safe against sending duplicate messages.
_MAX_ATTEMPTS = 3
_MAX_CHAT_MEMBER_PAGES = 200
_CLIENT_TIMEOUT_SECONDS = 15.0
_MAX_HTTP_RESPONSE_BYTES = 64 * 1024
FEISHU_HEARTBEAT_KEY = "research-radar:heartbeat:feishu"
FEISHU_HEARTBEAT_MAX_AGE_SECONDS = 120

_ERROR_HINTS: dict[str, str] = {
    "99991663": "App ID 或 App Secret 无效，请核对凭据或重新扫码连接。",
    "99991664": "App ID 或 App Secret 无效，请核对凭据或重新扫码连接。",
    "99991668": "应用凭据已失效，请重新扫码连接或更新 App Secret。",
    "99991672": (
        "机器人缺少发消息权限（im:message / im:message:send_as_bot），"
        "请检查应用权限并发布版本。"
    ),
    "99991400": "飞书接口触发限流，请稍后重试。",
    "230001": "接收人 open_id 无效或消息格式不被接受，请核对接收人。",
    "230002": (
        "机器人尚未进入目标会话或对接收人不可见，"
        "请在飞书中先打开机器人私聊或检查应用可见范围。"
    ),
    "230013": "该用户不在机器人应用可见范围内，请检查飞书后台应用可见范围或发布状态。",
}


def feishu_open_base_url(domain: str = "feishu") -> str:
    return "https://open.larksuite.com" if domain == "lark" else "https://open.feishu.cn"


def feishu_error_hint(
    error_code: str | None,
    fallback: str = "飞书接口拒绝了请求，请检查机器人配置与权限。",
) -> str:
    if not error_code:
        return fallback
    code = str(error_code).strip()
    return _ERROR_HINTS.get(code, f"{fallback}（错误码 {code}）")


def _read_bounded_json(
    response: httpx.Response, *, max_bytes: int = _MAX_HTTP_RESPONSE_BYTES
) -> dict[str, object]:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise FeishuTransportError("Feishu response exceeded size limit", retryable=False)
        chunks.append(chunk)
    try:
        parsed = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FeishuTransportError("Invalid JSON response from Feishu", retryable=True) from None
    if not isinstance(parsed, dict):
        raise FeishuTransportError("Unexpected JSON payload from Feishu", retryable=False)
    return parsed


def is_feishu_worker_online(max_age_seconds: int = FEISHU_HEARTBEAT_MAX_AGE_SECONDS) -> bool:
    """Return True only when a Feishu long-connection worker has a fresh Redis heartbeat."""
    try:
        from app.core.redis import get_redis

        raw = get_redis().get(FEISHU_HEARTBEAT_KEY)
        if not raw:
            return False
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        seen = datetime.fromisoformat(text)
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=UTC)
        return datetime.now(UTC) - seen <= timedelta(seconds=max_age_seconds)
    except Exception:
        return False


def fetch_feishu_bot_info(
    app_id: str,
    app_secret: str,
    *,
    domain: str = "feishu",
    proxy: str | None = None,
    timeout: float = 10.0,
    http_client: httpx.Client | None = None,
) -> dict[str, str]:
    """Validate app credentials via tenant_access_token and read bot display info."""
    clean_id = app_id.strip()
    clean_secret = app_secret.strip()
    if not clean_id or not clean_secret:
        raise FeishuApiError(
            "FEISHU_APP_ID and FEISHU_APP_SECRET are required",
            error_code="missing_credentials",
        )
    base = feishu_open_base_url(domain)

    def _run(client: httpx.Client) -> dict[str, str]:
        try:
            with client.stream(
                "POST",
                f"{base}/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": clean_id, "app_secret": clean_secret},
                timeout=timeout,
            ) as token_resp:
                token_data = _read_bounded_json(token_resp)
                if token_resp.status_code != 200 or token_data.get("code") != 0:
                    code = str(token_data.get("code") or token_resp.status_code)
                    raise FeishuApiError(
                        f"Feishu API error {code}",
                        retryable=code == "99991400",
                        error_code=code,
                    )
        except FeishuApiError:
            raise
        except httpx.HTTPError as exc:
            raise FeishuTransportError(
                f"Feishu token request failed: {type(exc).__name__}", retryable=True
            ) from None

        token = str(token_data.get("tenant_access_token") or "").strip()
        if not token:
            raise FeishuApiError(
                "Feishu token response missing access token", error_code="empty_token"
            )

        bot_name = ""
        bot_open_id = ""
        try:
            with client.stream(
                "GET",
                f"{base}/open-apis/bot/v3/info",
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
            ) as info_resp:
                info_data = _read_bounded_json(info_resp)
                if info_resp.status_code == 200 and info_data.get("code") == 0:
                    bot = info_data.get("bot")
                    if isinstance(bot, dict):
                        bot_name = str(bot.get("app_name") or "").strip()
                        bot_open_id = str(bot.get("open_id") or "").strip()
        except Exception:
            # Credential validity is proven by tenant_access_token; bot info is best-effort.
            logger.debug("Best-effort Feishu bot/v3/info lookup failed", exc_info=True)
        return {"bot_name": bot_name, "bot_open_id": bot_open_id}

    if http_client is not None:
        return _run(http_client)
    with httpx.Client(
        proxy=proxy or None,
        trust_env=proxy is None,
        timeout=timeout,
        follow_redirects=False,
    ) as client:
        return _run(client)


class FeishuApiError(RuntimeError):
    def __init__(
        self, message: str, *, retryable: bool = False, error_code: str | None = None
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.error_code = error_code


class FeishuTransportError(FeishuApiError):
    """The server may have accepted a request whose response was lost."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message, retryable=retryable, error_code="transport_error")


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

        builder = (
            lark.Client.builder()
            .app_id(config.feishu_app_id)
            .app_secret(config.feishu_app_secret.get_secret_value())
            .log_level(lark.LogLevel.WARNING)
            .timeout(_CLIENT_TIMEOUT_SECONDS)
        )
        if config.feishu_domain == "lark":
            builder = builder.domain(lark.LARK_DOMAIN)
        self._client = builder.build()

    @staticmethod
    def _ensure_success(response: object) -> None:
        success = getattr(response, "success", None)
        if not callable(success) or not success():
            code = getattr(response, "code", "unknown")
            code_str = str(code)
            raise FeishuApiError(
                f"Feishu API error {code}",
                retryable=code_str == "99991400",
                error_code=code_str,
            )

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
