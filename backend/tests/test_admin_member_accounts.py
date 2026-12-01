import asyncio
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.db.models import AdminAuditLog, MemberAccount
from app.db.session import get_db
from app.main import app
from tests.test_member_auth import FakeSession, make_account


def admin_headers() -> dict[str, str]:
    token = get_settings().admin_api_token.get_secret_value()
    return {"Authorization": f"Bearer {token}"}


def run_request(
    session: FakeSession,
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    async def request() -> Any:
        app.dependency_overrides[get_db] = lambda: session
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                return await client.request(
                    method,
                    url,
                    json=json_body,
                    headers=admin_headers() if headers is None else headers,
                )
        finally:
            app.dependency_overrides.pop(get_db, None)

    return asyncio.run(request())


def test_member_accounts_require_admin() -> None:
    response = run_request(FakeSession(), "GET", "/api/admin/member-accounts", headers={})
    assert response.status_code == 401


def test_create_account_records_audit() -> None:
    session = FakeSession(execute_results=[[]])
    response = run_request(
        session,
        "POST",
        "/api/admin/member-accounts",
        json_body={
            "username": "20230001",
            "password": "initial-pass-1",
            "open_id": "ou_student",
            "display_name": "小明",
        },
    )
    assert response.status_code == 201
    assert response.json()["username"] == "20230001"
    accounts = [item for item in session.added if isinstance(item, MemberAccount)]
    audits = [item for item in session.added if isinstance(item, AdminAuditLog)]
    assert len(accounts) == 1
    assert accounts[0].open_id == "ou_student"
    assert accounts[0].password_hash != "initial-pass-1"
    assert len(audits) == 1
    assert audits[0].action == "create"
    assert "password_hash" not in audits[0].after_data
    assert session.committed


def test_create_account_conflict_returns_409() -> None:
    class ConflictSession(FakeSession):
        def flush(self) -> None:
            raise IntegrityError("stmt", {}, Exception("duplicate"))

    response = run_request(
        ConflictSession(),
        "POST",
        "/api/admin/member-accounts",
        json_body={
            "username": "20230001",
            "password": "initial-pass-1",
            "open_id": "ou_student",
        },
    )
    assert response.status_code == 409


def test_reset_password_invalidates_sessions() -> None:
    account = make_account()
    old_hash = account.password_hash
    session = FakeSession(get_map={(MemberAccount, 1): account})
    response = run_request(
        session,
        "POST",
        "/api/admin/member-accounts/1/reset-password",
        json_body={"new_password": "fresh-pass-42"},
    )
    assert response.status_code == 200
    assert account.token_version == 2
    assert account.password_hash != old_hash
    audits = [item for item in session.added if isinstance(item, AdminAuditLog)]
    assert audits and audits[0].action == "reset_password"


def test_disable_account_bumps_token_version() -> None:
    account = make_account()
    session = FakeSession(get_map={(MemberAccount, 1): account}, execute_results=[[]])
    response = run_request(
        session,
        "PATCH",
        "/api/admin/member-accounts/1",
        json_body={"enabled": False},
    )
    assert response.status_code == 200
    assert account.enabled is False
    assert account.token_version == 2


def test_update_username() -> None:
    account = make_account()
    session = FakeSession(get_map={(MemberAccount, 1): account}, execute_results=[[]])
    response = run_request(
        session,
        "PATCH",
        "/api/admin/member-accounts/1",
        json_body={"username": " 20239999 "},
    )
    assert response.status_code == 200
    assert account.username == "20239999"
    assert account.token_version == 1  # 改学号不强制下线会话


def test_delete_account_records_audit() -> None:
    account = make_account()
    session = FakeSession(get_map={(MemberAccount, 1): account})
    response = run_request(session, "DELETE", "/api/admin/member-accounts/1")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "id": 1}
    assert session.deleted == [account]
    audits = [item for item in session.added if isinstance(item, AdminAuditLog)]
    assert audits and audits[0].action == "delete"
    assert "password_hash" not in audits[0].before_data
    assert session.committed


def test_delete_missing_account_returns_404() -> None:
    response = run_request(FakeSession(), "DELETE", "/api/admin/member-accounts/99")
    assert response.status_code == 404


def test_people_marks_bound_accounts() -> None:
    from app.db.models import MemberProfile

    profile_a = MemberProfile(
        id=11, primary_chat_id="chat_a", open_id="ou_student", name="小明", enabled=True
    )
    session = FakeSession(
        execute_results=[
            [(profile_a, "chat_a", True, "群A"), (profile_a, "chat_b", True, "群B")],
            [("ou_student", "20230001")],
        ]
    )
    response = run_request(session, "GET", "/api/admin/member-accounts/people")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    person = body["items"][0]
    assert person["open_id"] == "ou_student"
    assert person["bound_username"] == "20230001"
    assert [chat["chat_id"] for chat in person["chats"]] == ["chat_a", "chat_b"]


class _NestedContext:
    def __init__(self, session: "BulkSession") -> None:
        self.session = session
        self.start = len(session.added)

    def __enter__(self) -> "BulkSession":
        return self.session

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if exc_type is IntegrityError:
            del self.session.added[self.start :]
        return False


class BulkSession(FakeSession):
    """FakeSession that simulates savepoints with per-username flush conflicts."""

    def __init__(
        self, *, conflict_usernames: set[str] | None = None, **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self.conflict_usernames = conflict_usernames or set()

    def begin_nested(self) -> _NestedContext:
        return _NestedContext(self)

    def flush(self) -> None:
        if self.added:
            last = self.added[-1]
            if isinstance(last, MemberAccount) and last.username in self.conflict_usernames:
                raise IntegrityError("stmt", {}, Exception("duplicate"))


def test_bulk_create_accounts_creates_all_with_audits() -> None:
    session = BulkSession()
    response = run_request(
        session,
        "POST",
        "/api/admin/member-accounts/bulk",
        json_body={
            "items": [
                {"username": "26171111467", "password": "12345678", "open_id": "ou_zhou"},
                {"username": "26171214114", "password": "12345678", "open_id": "ou_li"},
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["created"] == 2
    assert body["failed"] == 0
    assert all(entry["status"] == "created" for entry in body["results"])
    accounts = [item for item in session.added if isinstance(item, MemberAccount)]
    assert len(accounts) == 2
    assert accounts[0].username == "26171111467"
    audits = [item for item in session.added if isinstance(item, AdminAuditLog)]
    assert len(audits) == 2
    assert all(audit.action == "create" for audit in audits)
    assert session.committed


def test_bulk_create_accounts_persists_display_name() -> None:
    session = BulkSession()
    response = run_request(
        session,
        "POST",
        "/api/admin/member-accounts/bulk",
        json_body={
            "items": [
                {
                    "username": "26171111467",
                    "password": "12345678",
                    "open_id": "ou_zhou",
                    "display_name": "周同学",
                }
            ]
        },
    )
    assert response.status_code == 200
    accounts = [item for item in session.added if isinstance(item, MemberAccount)]
    assert accounts[0].display_name == "周同学"


def test_bulk_create_accounts_partial_conflict() -> None:
    session = BulkSession(conflict_usernames={"26171111467"})
    response = run_request(
        session,
        "POST",
        "/api/admin/member-accounts/bulk",
        json_body={
            "items": [
                {"username": "26171111467", "password": "12345678", "open_id": "ou_zhou"},
                {"username": "26171214114", "password": "12345678", "open_id": "ou_li"},
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["created"] == 1
    assert body["failed"] == 1
    assert body["results"][0]["status"] == "conflict"
    assert body["results"][1]["status"] == "created"
    accounts = [item for item in session.added if isinstance(item, MemberAccount)]
    assert [account.username for account in accounts] == ["26171214114"]
    audits = [item for item in session.added if isinstance(item, AdminAuditLog)]
    assert len(audits) == 1


def test_bulk_create_accounts_rejects_duplicate_within_batch() -> None:
    session = BulkSession()
    response = run_request(
        session,
        "POST",
        "/api/admin/member-accounts/bulk",
        json_body={
            "items": [
                {"username": "26171111467", "password": "12345678", "open_id": "ou_zhou"},
                {"username": "26171111467", "password": "12345678", "open_id": "ou_li"},
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["created"] == 1
    assert response.json()["results"][1]["status"] == "conflict"
    assert "批次内" in response.json()["results"][1]["detail"]


def test_bulk_create_accounts_validation() -> None:
    response = run_request(
        FakeSession(),
        "POST",
        "/api/admin/member-accounts/bulk",
        json_body={"items": []},
    )
    assert response.status_code == 422
    response = run_request(
        FakeSession(),
        "POST",
        "/api/admin/member-accounts/bulk",
        json_body={
            "items": [{"username": "26171111467", "password": "short", "open_id": "ou_zhou"}]
        },
    )
    assert response.status_code == 422
