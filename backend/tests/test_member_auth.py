import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from httpx import ASGITransport, AsyncClient
from pwdlib import PasswordHash

from app.api.security import session_secret
from app.db.models import MemberAccount
from app.db.session import get_db
from app.main import app

password_hash = PasswordHash.recommended()
PASSWORD = "password123"


class FakeResult(list):
    def all(self) -> list[Any]:
        return list(self)

    def one(self) -> Any:
        if len(self) != 1:
            raise AssertionError(f"expected one row, got {len(self)}")
        return self[0]


class FakeSession:
    def __init__(
        self,
        *,
        get_map: dict[tuple[type, int], Any] | None = None,
        scalar_results: list[Any] | None = None,
        scalars_results: list[list[Any]] | None = None,
        execute_results: list[list[Any]] | None = None,
    ) -> None:
        self.get_map = get_map or {}
        self.scalar_results = list(scalar_results or [])
        self.scalars_results = list(scalars_results or [])
        self.execute_results = list(execute_results or [])
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.committed = False

    def get(self, model: type, pk: int) -> Any:
        return self.get_map.get((model, pk))

    def scalar(self, statement: Any) -> Any:
        return self.scalar_results.pop(0) if self.scalar_results else None

    def scalars(self, statement: Any) -> FakeResult:
        return FakeResult(self.scalars_results.pop(0) if self.scalars_results else [])

    def execute(self, statement: Any) -> FakeResult:
        return FakeResult(self.execute_results.pop(0) if self.execute_results else [])

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    def delete(self, instance: Any) -> None:
        self.deleted.append(instance)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        return None

    def refresh(self, instance: Any) -> None:
        return None


def make_account(**overrides: Any) -> MemberAccount:
    defaults: dict[str, Any] = {
        "id": 1,
        "username": "20230001",
        "password_hash": password_hash.hash(PASSWORD),
        "open_id": "ou_student",
        "display_name": "小明",
        "token_version": 1,
        "enabled": True,
    }
    defaults.update(overrides)
    return MemberAccount(**defaults)


def member_token(
    *,
    account_id: int = 1,
    ver: int = 1,
    csrf: str = "csrf-token",
    scope: str | None = "member",
    expired: bool = False,
) -> str:
    delta = timedelta(hours=-1 if expired else 1)
    payload: dict[str, Any] = {
        "sub": str(account_id),
        "username": "20230001",
        "ver": ver,
        "csrf": csrf,
        "exp": datetime.now(UTC) + delta,
        "iat": datetime.now(UTC),
    }
    if scope is not None:
        payload["scope"] = scope
    return jwt.encode(payload, session_secret(), algorithm="HS256")


def run_request(
    session: FakeSession,
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    async def request() -> Any:
        app.dependency_overrides[get_db] = lambda: session
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                cookies=cookies or {},
            ) as client:
                return await client.request(method, url, json=json_body, headers=headers or {})
        finally:
            app.dependency_overrides.pop(get_db, None)

    return asyncio.run(request())


def test_member_login_success_sets_scoped_session() -> None:
    account = make_account()
    session = FakeSession(scalar_results=[account])
    response = run_request(
        session,
        "POST",
        "/api/member/auth/login",
        json_body={"username": "20230001", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert response.json()["username"] == "20230001"
    assert "rr_member_session" in response.cookies
    assert "rr_member_csrf" in response.cookies
    payload = jwt.decode(
        response.cookies["rr_member_session"], session_secret(), algorithms=["HS256"]
    )
    assert payload["scope"] == "member"
    assert session.committed


def test_member_login_returns_admin_display_name_without_extra_query() -> None:
    account = make_account(display_name="李四")
    session = FakeSession(scalar_results=[account])
    response = run_request(
        session,
        "POST",
        "/api/member/auth/login",
        json_body={"username": "20230001", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "李四"
    assert session.execute_results == []


def test_member_login_falls_back_to_feishu_profile_name() -> None:
    account = make_account(display_name=None)
    session = FakeSession(
        scalar_results=[account],
        execute_results=[[("ou_student", "张三")]],
    )
    response = run_request(
        session,
        "POST",
        "/api/member/auth/login",
        json_body={"username": "20230001", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "张三"
    assert session.execute_results == []


def test_member_login_rejects_wrong_password() -> None:
    session = FakeSession(scalar_results=[make_account()])
    response = run_request(
        session,
        "POST",
        "/api/member/auth/login",
        json_body={"username": "20230001", "password": "wrong-password"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "学号或密码错误"


def test_member_login_rejects_short_password_with_readable_422() -> None:
    session = FakeSession()
    response = run_request(
        session,
        "POST",
        "/api/member/auth/login",
        json_body={"username": "20230001", "password": "short"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list)
    assert any("password" in item.get("loc", []) for item in detail)


def test_member_login_rejects_disabled_account() -> None:
    session = FakeSession(scalar_results=[make_account(enabled=False)])
    response = run_request(
        session,
        "POST",
        "/api/member/auth/login",
        json_body={"username": "20230001", "password": PASSWORD},
    )
    assert response.status_code == 401


def test_member_me_returns_bound_chats() -> None:
    account = make_account()
    session = FakeSession(
        get_map={(MemberAccount, 1): account},
        execute_results=[[]],
    )
    response = run_request(
        session,
        "GET",
        "/api/member/auth/me",
        cookies={"rr_member_session": member_token()},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "20230001"
    assert body["open_id"] == "ou_student"
    assert body["chats"] == []


def test_member_me_prefers_admin_display_name() -> None:
    account = make_account(display_name="李四")
    session = FakeSession(
        get_map={(MemberAccount, 1): account},
        execute_results=[],
    )
    response = run_request(
        session,
        "GET",
        "/api/member/auth/me",
        cookies={"rr_member_session": member_token()},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "李四"
    # A set display name must not trigger the Feishu-name fallback query.
    assert session.execute_results == []


def test_member_me_falls_back_to_feishu_profile_name() -> None:
    account = make_account(display_name=None)
    session = FakeSession(
        get_map={(MemberAccount, 1): account},
        execute_results=[[("ou_student", "张三")]],
    )
    response = run_request(
        session,
        "GET",
        "/api/member/auth/me",
        cookies={"rr_member_session": member_token()},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "张三"


def test_member_me_without_any_known_name_returns_null() -> None:
    account = make_account(display_name="   ")
    session = FakeSession(
        get_map={(MemberAccount, 1): account},
        execute_results=[[]],
    )
    response = run_request(
        session,
        "GET",
        "/api/member/auth/me",
        cookies={"rr_member_session": member_token()},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] is None


def test_member_token_rejected_on_admin_endpoint() -> None:
    session = FakeSession()
    response = run_request(
        session,
        "GET",
        "/api/admin/auth/me",
        cookies={"rr_session": member_token()},
    )
    assert response.status_code == 401


def test_admin_style_token_rejected_on_member_endpoint() -> None:
    session = FakeSession(get_map={(MemberAccount, 1): make_account()})
    response = run_request(
        session,
        "GET",
        "/api/member/auth/me",
        cookies={"rr_member_session": member_token(scope=None)},
    )
    assert response.status_code == 401


def test_stale_token_version_rejected() -> None:
    session = FakeSession(get_map={(MemberAccount, 1): make_account(token_version=2)})
    response = run_request(
        session,
        "GET",
        "/api/member/auth/me",
        cookies={"rr_member_session": member_token(ver=1)},
    )
    assert response.status_code == 401


def test_change_password_bumps_token_version() -> None:
    account = make_account()
    session = FakeSession(get_map={(MemberAccount, 1): account})
    response = run_request(
        session,
        "POST",
        "/api/member/auth/change-password",
        json_body={"current_password": PASSWORD, "new_password": "new-password-456"},
        cookies={
            "rr_member_session": member_token(),
            "rr_member_csrf": "csrf-token",
        },
        headers={"X-CSRF-Token": "csrf-token"},
    )
    assert response.status_code == 200
    assert account.token_version == 2
    assert password_hash.verify("new-password-456", account.password_hash)
    assert session.committed


def test_change_password_requires_csrf() -> None:
    account = make_account()
    session = FakeSession(get_map={(MemberAccount, 1): account})
    response = run_request(
        session,
        "POST",
        "/api/member/auth/change-password",
        json_body={"current_password": PASSWORD, "new_password": "new-password-456"},
        cookies={"rr_member_session": member_token()},
    )
    assert response.status_code == 403
