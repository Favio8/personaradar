import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.db.models import CommandLog, FeishuChat, MemberChatSubscription, MemberProfile
from app.services import message_handler as handler_module
from app.services.message_handler import (
    DM_DISABLED_PROFILE_TEXT,
    DM_NO_ENABLED_CHAT_TEXT,
    DM_NO_PROFILE_TEXT,
    DM_NON_TEXT_TEXT,
    IncomingMessage,
    MessageHandler,
)
from app.workers.feishu_worker import build_incoming_message
from tests.test_member_auth import FakeSession


class FakeSessionCM(FakeSession):
    def __enter__(self) -> "FakeSessionCM":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class FakeFeishu:
    def __init__(self) -> None:
        self.replies: list[tuple[str, str]] = []

    def reply_text(self, message_id: str, text: str) -> str | None:
        self.replies.append((message_id, text))
        return "om_reply"


def make_profile(**overrides: Any) -> MemberProfile:
    defaults: dict[str, Any] = {
        "id": 1,
        "primary_chat_id": "oc_group",
        "open_id": "ou_member",
        "research_direction": "",
        "keywords": [],
        "negative_keywords": [],
        "profile_data": {},
        "enabled": True,
    }
    defaults.update(overrides)
    return MemberProfile(**defaults)


def make_chat(chat_id: str, chat_name: str) -> FeishuChat:
    return FeishuChat(chat_id=chat_id, chat_name=chat_name, enabled=True)


def make_subscription(
    profile_id: int, chat_id: str, enabled: bool = True
) -> MemberChatSubscription:
    return MemberChatSubscription(
        member_profile_id=profile_id,
        chat_id=chat_id,
        enabled=enabled,
    )


def dm_session(
    profile: MemberProfile | None,
    *,
    chats: list[FeishuChat] | None = None,
    subscriptions: list[MemberChatSubscription] | None = None,
) -> FakeSessionCM:
    return FakeSessionCM(
        scalar_results=[None, profile],
        scalars_results=[subscriptions or [], chats or []],
    )


def make_incoming(text: str, *, message_type: str = "text") -> IncomingMessage:
    return IncomingMessage(
        message_id="om_dm_1",
        chat_id="oc_p2p_chat",
        open_id="ou_member",
        user_id=None,
        tenant_key="tenant",
        text=text,
        mention_keys=[],
        chat_type="p2p",
        message_type=message_type,
    )


def patch_sessions(
    monkeypatch: pytest.MonkeyPatch, main_session: FakeSessionCM
) -> list[FakeSessionCM]:
    """First SessionLocal() call yields ``main_session``, later calls empty ones."""
    created: list[FakeSessionCM] = []

    def factory() -> FakeSessionCM:
        session = main_session if not created else FakeSessionCM()
        created.append(session)
        return session

    monkeypatch.setattr(handler_module, "SessionLocal", factory)
    return created


def make_event(
    chat_type: str,
    *,
    message_type: str = "text",
    mentions: list[Any] | None = None,
    text: str = "今日推荐",
) -> Any:
    message = SimpleNamespace(
        chat_type=chat_type,
        message_type=message_type,
        message_id="om_evt",
        chat_id="oc_any",
        content=json.dumps({"text": text}),
        mentions=mentions,
    )
    sender = SimpleNamespace(
        sender_id=SimpleNamespace(open_id="ou_member", user_id=None),
        tenant_key="tenant",
    )
    return SimpleNamespace(event=SimpleNamespace(message=message, sender=sender))


def make_mention(key: str, name: str) -> Any:
    return SimpleNamespace(key=key, name=name)


def test_build_incoming_message_accepts_p2p() -> None:
    incoming = build_incoming_message(make_event("p2p"))
    assert incoming is not None
    assert incoming.chat_type == "p2p"
    assert incoming.text == "今日推荐"


def test_build_incoming_message_keeps_group_and_rejects_others() -> None:
    group = build_incoming_message(make_event("group"))
    assert group is not None
    assert group.chat_type == "group"
    assert build_incoming_message(make_event("topic")) is None


def test_build_incoming_message_ignores_all_mention_in_group() -> None:
    """@everyone broadcasts must not trigger the bot when it is not @'d itself."""
    event = make_event("group", mentions=[make_mention("@_all", "所有人")])
    assert build_incoming_message(event) is None


def test_build_incoming_message_keeps_all_mention_when_bot_also_mentioned() -> None:
    event = make_event(
        "group",
        text="@_all @_user_1 今日推荐",
        mentions=[make_mention("@_all", "所有人"), make_mention("@_user_1", "科研雷达")],
    )
    incoming = build_incoming_message(event)
    assert incoming is not None
    assert incoming.mention_keys == ["@_all", "@_user_1"]


def test_build_incoming_message_keeps_group_without_all_mention() -> None:
    event = make_event(
        "group",
        text="@_user_1 今日推荐",
        mentions=[make_mention("@_user_1", "科研雷达")],
    )
    assert build_incoming_message(event) is not None


def test_build_incoming_message_non_text_group_is_ignored() -> None:
    event = make_event("group", message_type="image")
    assert build_incoming_message(event) is None


def test_build_incoming_message_non_text_p2p_passes_through() -> None:
    event = make_event("p2p", message_type="audio")
    incoming = build_incoming_message(event)
    assert incoming is not None
    assert incoming.message_type == "audio"
    assert incoming.text == ""


def test_dm_non_text_message_gets_text_only_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSessionCM(scalar_results=[None])
    patch_sessions(monkeypatch, session)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(  # type: ignore[arg-type]
        make_incoming("", message_type="image")
    )

    assert feishu.replies == [("om_dm_1", DM_NON_TEXT_TEXT)]
    logs = [item for item in session.added if isinstance(item, CommandLog)]
    assert len(logs) == 1
    assert not any(isinstance(item, MemberProfile) for item in session.added)
    assert session.committed

    dup_session = FakeSessionCM(scalar_results=[1])
    patch_sessions(monkeypatch, dup_session)
    MessageHandler(feishu=feishu).handle(  # type: ignore[arg-type]
        make_incoming("", message_type="image")
    )
    assert len(feishu.replies) == 1


def test_dm_only_disabled_profiles_gets_disabled_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disabled = make_profile(id=3, enabled=False)
    session = dm_session(
        disabled,
        chats=[make_chat("oc_group", "科研群")],
        subscriptions=[make_subscription(3, "oc_group")],
    )
    patch_sessions(monkeypatch, session)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("查看我的方向"))  # type: ignore[arg-type]

    assert feishu.replies == [("om_dm_1", DM_DISABLED_PROFILE_TEXT)]


def test_dm_without_profile_gets_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    session = dm_session(None)
    patch_sessions(monkeypatch, session)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("今日推荐"))  # type: ignore[arg-type]

    assert feishu.replies == [("om_dm_1", DM_NO_PROFILE_TEXT)]
    logs = [item for item in session.added if isinstance(item, CommandLog)]
    assert len(logs) == 1
    assert logs[0].chat_id == "oc_p2p_chat"
    assert not any(isinstance(item, MemberProfile) for item in session.added)
    assert session.committed


def test_dm_set_direction_updates_person_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_profile(id=1)
    session = dm_session(
        profile,
        chats=[make_chat("oc_group_a", "群A"), make_chat("oc_group_b", "群B")],
        subscriptions=[
            make_subscription(1, "oc_group_a"),
            make_subscription(1, "oc_group_b", enabled=False),
        ],
    )
    patch_sessions(monkeypatch, session)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("我的方向是 事件相机"))  # type: ignore[arg-type]

    assert profile.research_direction == "事件相机"
    assert len(feishu.replies) == 1
    assert "账号画像" in feishu.replies[0][1]
    assert session.committed


def test_dm_show_profile_lists_chats(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_profile(id=1, research_direction="事件相机")
    session = dm_session(
        profile,
        chats=[make_chat("oc_group_a", "群A"), make_chat("oc_group_b", "群B")],
        subscriptions=[
            make_subscription(1, "oc_group_a"),
            make_subscription(1, "oc_group_b"),
        ],
    )
    patch_sessions(monkeypatch, session)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("查看我的方向"))  # type: ignore[arg-type]

    response = feishu.replies[0][1]
    assert "【账号画像】" in response
    assert "群A" in response
    assert "群B" in response
    assert "事件相机" in response


def test_dm_daily_digest_uses_recent_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_profile(id=7, primary_chat_id="oc_group_a")
    session = dm_session(
        profile,
        chats=[make_chat("oc_group_a", "科研群")],
        subscriptions=[make_subscription(7, "oc_group_a")],
    )
    patch_sessions(monkeypatch, session)
    calls: list[tuple[int, str]] = []

    def fake_enqueue(member_profile_id: int, chat_id: str) -> tuple[str, str]:
        calls.append((member_profile_id, chat_id))
        return "job-77", "task-77"

    monkeypatch.setattr(handler_module, "enqueue_member_digest", fake_enqueue)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("今日推荐"))  # type: ignore[arg-type]

    assert calls == [(7, "oc_group_a")]
    response = feishu.replies[0][1]
    assert "job-77" in response
    assert "科研群" in response


def test_dm_daily_digest_prefers_enabled_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """The digest job must target an enabled chat, not a disabled subscription."""
    profile = make_profile(id=52, primary_chat_id="oc_old_group")
    session = dm_session(
        profile,
        chats=[make_chat("oc_old_group", "旧群"), make_chat("oc_new_group", "新群")],
        subscriptions=[
            make_subscription(52, "oc_old_group", enabled=False),
            make_subscription(52, "oc_new_group"),
        ],
    )
    patch_sessions(monkeypatch, session)
    calls: list[tuple[int, str]] = []

    def fake_enqueue(member_profile_id: int, chat_id: str) -> tuple[str, str]:
        calls.append((member_profile_id, chat_id))
        return "job-88", "task-88"

    monkeypatch.setattr(handler_module, "enqueue_member_digest", fake_enqueue)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("今日推荐"))  # type: ignore[arg-type]

    assert calls == [(52, "oc_new_group")]
    response = feishu.replies[0][1]
    assert "新群" in response
    assert "旧群" not in response


def test_dm_daily_digest_all_chats_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """No enabled chat means a guidance reply, not a doomed job."""
    profile = make_profile(id=45, primary_chat_id="oc_old_group")
    session = dm_session(
        profile,
        chats=[make_chat("oc_old_group", "旧群")],
        subscriptions=[make_subscription(45, "oc_old_group", enabled=False)],
    )
    patch_sessions(monkeypatch, session)

    def fail_enqueue(*args: object, **kwargs: object) -> tuple[str, str]:
        raise AssertionError("no job should be enqueued when every chat is disabled")

    monkeypatch.setattr(handler_module, "enqueue_member_digest", fail_enqueue)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("今日推荐"))  # type: ignore[arg-type]

    assert feishu.replies == [("om_dm_1", DM_NO_ENABLED_CHAT_TEXT)]


def test_dm_search_prefers_enabled_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_profile(id=52, primary_chat_id="oc_old_group")
    session = dm_session(
        profile,
        chats=[make_chat("oc_old_group", "旧群"), make_chat("oc_new_group", "新群")],
        subscriptions=[
            make_subscription(52, "oc_old_group", enabled=False),
            make_subscription(52, "oc_new_group"),
        ],
    )
    patch_sessions(monkeypatch, session)
    digest_calls: list[dict[str, object]] = []
    search_calls: list[tuple[int, str]] = []

    def fake_enqueue_digest(kind: str, chat_id: str, **kwargs: object) -> tuple[str, str]:
        digest_calls.append({"kind": kind, "chat_id": chat_id, **kwargs})
        return "job-99", "task-99"

    def fake_record_search(member_profile_id: int, query: str) -> None:
        search_calls.append((member_profile_id, query))

    monkeypatch.setattr(handler_module, "enqueue_digest", fake_enqueue_digest)
    monkeypatch.setattr(handler_module, "enqueue_record_search", fake_record_search)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("搜索 medical imaging"))  # type: ignore[arg-type]

    assert digest_calls == [
        {
            "kind": "feishu_search",
            "chat_id": "oc_new_group",
            "query": "medical imaging",
            "max_results": 10,
            "requester_open_id": "ou_member",
            "source_message_id": "om_dm_1",
        }
    ]
    assert search_calls == [(52, "medical imaging")]
    assert "新群" in feishu.replies[0][1]


def test_dm_test_digest_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = make_profile()
    session = dm_session(
        profile,
        chats=[make_chat("oc_group", "科研群")],
        subscriptions=[make_subscription(1, "oc_group")],
    )
    patch_sessions(monkeypatch, session)

    def fail_enqueue(*args: object, **kwargs: object) -> tuple[str, str]:
        raise AssertionError("enqueue_digest should not be called from DM 立即测试")

    monkeypatch.setattr(handler_module, "enqueue_digest", fail_enqueue)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("立即测试"))  # type: ignore[arg-type]

    assert "请在群里" in feishu.replies[0][1]


def test_dm_duplicate_message_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSessionCM(scalar_results=[123])
    patch_sessions(monkeypatch, session)
    feishu = FakeFeishu()

    MessageHandler(feishu=feishu).handle(make_incoming("今日推荐"))  # type: ignore[arg-type]

    assert feishu.replies == []
    assert not session.added
    assert not session.committed
