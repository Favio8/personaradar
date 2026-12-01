from typing import Any

import pytest

from app.api.routes import admin_management
from app.db.models import AdminAuditLog, FeishuChat
from app.services.feishu_service import FeishuApiError
from tests.test_admin_member_accounts import run_request
from tests.test_member_auth import FakeSession


def make_chat(**overrides: Any) -> FeishuChat:
    defaults: dict[str, Any] = {
        "id": 1,
        "chat_id": "oc_chat",
        "chat_name": "组会群",
        "enabled": True,
    }
    defaults.update(overrides)
    return FeishuChat(**defaults)


def test_sync_members_unknown_chat_returns_404() -> None:
    response = run_request(FakeSession(), "POST", "/api/admin/chats/99/sync-members")
    assert response.status_code == 404


def test_sync_members_upserts_profiles_and_audits(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = make_chat()
    session = FakeSession(
        get_map={(FeishuChat, 1): chat},
        scalars_results=[["ou_existing"]],
    )

    class FakeFeishu:
        def list_chat_members(self, chat_id: str) -> list[dict[str, str | None]]:
            assert chat_id == "oc_chat"
            return [
                {"open_id": "ou_existing", "name": "小明"},
                {"open_id": "ou_new", "name": "小红"},
                {"open_id": None, "name": "ignored"},
            ]

    calls: list[tuple[str, str, str | None]] = []

    def fake_ensure_profile(
        session: Any, chat_id: str, open_id: str, name: str | None = None
    ) -> None:
        calls.append((chat_id, open_id, name))

    monkeypatch.setattr(admin_management, "FeishuService", FakeFeishu)
    monkeypatch.setattr(admin_management, "ensure_profile", fake_ensure_profile)

    response = run_request(session, "POST", "/api/admin/chats/1/sync-members")
    assert response.status_code == 200
    assert response.json() == {"total": 3, "created": 1, "updated": 1}
    assert calls == [("oc_chat", "ou_existing", "小明"), ("oc_chat", "ou_new", "小红")]
    audits = [item for item in session.added if isinstance(item, AdminAuditLog)]
    assert len(audits) == 1
    assert audits[0].action == "sync_members"
    assert audits[0].after_data == {"total": 3, "created": 1, "updated": 1}
    assert session.committed


def test_sync_members_feishu_error_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    session = FakeSession(get_map={(FeishuChat, 1): make_chat()})

    class FailingFeishu:
        def list_chat_members(self, chat_id: str) -> list[dict[str, str | None]]:
            raise FeishuApiError("Feishu API error 99991663: app not available")

    monkeypatch.setattr(admin_management, "FeishuService", FailingFeishu)

    response = run_request(session, "POST", "/api/admin/chats/1/sync-members")
    assert response.status_code == 502
    assert "99991663" in response.json()["detail"]
    assert not session.committed
