import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

from app.api.routes import admin_auth
from app.api.security import AdminPrincipal, atomic_incr_with_ttl, extract_client_ip, session_secret
from app.core.config import Settings
from app.db.models import AdminAuditLog, AdminUser
from app.db.session import get_db
from app.main import app
from app.services.admin_audit import record_audit
from tests.test_member_auth import FakeSession


def _make_request(peer_host: str, xff: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if xff is not None:
        headers.append((b"x-forwarded-for", xff.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/admin/auth/login",
        "headers": headers,
        "client": (peer_host, 12345),
    }
    return Request(scope)


def _admin_token(
    *,
    user_id: int = 1,
    ver: int = 1,
    csrf: str = "admin-csrf",
    scope: str | None = "admin",
) -> str:
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "username": "admin",
        "ver": ver,
        "csrf": csrf,
        "exp": datetime.now(UTC) + timedelta(hours=1),
        "iat": datetime.now(UTC),
    }
    if scope is not None:
        payload["scope"] = scope
    return jwt.encode(payload, session_secret(), algorithm="HS256")


def _run_admin_request(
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


def test_admin_route_requires_bearer_token() -> None:
    async def request() -> int:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/api/admin/jobs/missing")
        return response.status_code

    assert asyncio.run(request()) == 401


def test_extract_client_ip_honors_trusted_proxies_only() -> None:
    untrusted_settings = Settings(_env_file=None, trusted_proxies="")
    req_spoofed = _make_request("198.51.100.7", "203.0.113.99")
    assert extract_client_ip(req_spoofed, untrusted_settings) == "198.51.100.7"

    trusted_settings = Settings(_env_file=None, trusted_proxies="127.0.0.1,10.0.0.0/8")
    # Peer is NOT in trusted_proxies -> XFF ignored.
    assert extract_client_ip(req_spoofed, trusted_settings) == "198.51.100.7"
    # Peer IS trusted -> walk right-to-left, pick rightmost non-trusted valid IP.
    req_chain = _make_request("127.0.0.1", "1.1.1.1, garbage, 203.0.113.5, 10.1.2.3")
    assert extract_client_ip(req_chain, trusted_settings) == "203.0.113.5"
    # All XFF hops are trusted -> fall back to peer host.
    req_all_trusted = _make_request("127.0.0.1", "10.0.0.1, 10.0.0.2")
    assert extract_client_ip(req_all_trusted, trusted_settings) == "127.0.0.1"


def test_record_audit_truncates_oversized_ip_address() -> None:
    session = FakeSession()
    principal = AdminPrincipal(user_id=1, username="admin")
    record_audit(session, principal, "login", "admin_session", 1, ip_address="x" * 200)
    assert len(session.added) == 1
    row = session.added[0]
    assert isinstance(row, AdminAuditLog)
    assert row.ip_address is not None and len(row.ip_address) == 64


def test_admin_jwt_requires_explicit_admin_scope() -> None:
    admin = AdminUser(
        id=1,
        username="admin",
        password_hash=admin_auth.password_hash.hash("secret-password"),
        token_version=1,
    )
    # Missing scope is rejected.
    session_missing = FakeSession(get_map={(AdminUser, 1): admin})
    resp_missing = _run_admin_request(
        session_missing,
        "GET",
        "/api/admin/auth/me",
        cookies={"rr_session": _admin_token(scope=None)},
    )
    assert resp_missing.status_code == 401

    # Explicit scope="admin" is accepted.
    session_ok = FakeSession(get_map={(AdminUser, 1): admin})
    resp_ok = _run_admin_request(
        session_ok,
        "GET",
        "/api/admin/auth/me",
        cookies={"rr_session": _admin_token(scope="admin")},
    )
    assert resp_ok.status_code == 200


def test_admin_login_sets_admin_scope_and_logout_revokes_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = AdminUser(
        id=1,
        username="admin",
        password_hash=admin_auth.password_hash.hash("super-secret-pass"),
        token_version=1,
    )
    monkeypatch.setattr(admin_auth, "get_redis", lambda: _FakeEvalRedis())
    login_session = FakeSession(scalar_results=[admin])
    login_resp = _run_admin_request(
        login_session,
        "POST",
        "/api/admin/auth/login",
        json_body={"username": "admin", "password": "super-secret-pass"},
    )
    assert login_resp.status_code == 200
    token = login_resp.cookies["rr_session"]
    csrf = login_resp.cookies["rr_csrf"]
    decoded = jwt.decode(token, session_secret(), algorithms=["HS256"])
    assert decoded["scope"] == "admin"

    # Logout increments token_version and commits, revoking the old JWT immediately.
    logout_session = FakeSession(get_map={(AdminUser, 1): admin})
    logout_resp = _run_admin_request(
        logout_session,
        "POST",
        "/api/admin/auth/logout",
        cookies={"rr_session": token, "rr_csrf": csrf},
        headers={"X-CSRF-Token": csrf},
    )
    assert logout_resp.status_code == 204
    assert admin.token_version == 2
    assert logout_session.committed

    # Reusing the revoked token fails with 401.
    me_session = FakeSession(get_map={(AdminUser, 1): admin})
    me_resp = _run_admin_request(
        me_session,
        "GET",
        "/api/admin/auth/me",
        cookies={"rr_session": token},
    )
    assert me_resp.status_code == 401


def test_admin_login_runs_dummy_verify_and_throttles_across_rotating_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_redis = _FakeEvalRedis()
    monkeypatch.setattr(admin_auth, "get_redis", lambda: fake_redis)
    trusted = Settings(_env_file=None, trusted_proxies="127.0.0.1")
    monkeypatch.setattr(admin_auth, "get_settings", lambda: trusted)

    verify_calls = 0
    real_verify = admin_auth.password_hash.verify

    def tracked_verify(password: str, hashed: str) -> bool:
        nonlocal verify_calls
        verify_calls += 1
        return real_verify(password, hashed)

    monkeypatch.setattr(
        admin_auth,
        "password_hash",
        SimpleNamespace(verify=tracked_verify, hash=admin_auth.password_hash.hash),
    )

    # Missing user still runs Argon2 verification against dummy hash.
    session = FakeSession(scalar_results=[None, 1])
    resp = _run_admin_request(
        session,
        "POST",
        "/api/admin/auth/login",
        json_body={"username": "nonexistent", "password": "wrong-password"},
    )
    assert resp.status_code == 401
    assert verify_calls == 1

    # Rotating IPs via trusted proxy still hits per-account lockout at 10 attempts.
    for idx in range(admin_auth._ACCOUNT_MAX_ATTEMPTS):
        req = _make_request("127.0.0.1", f"198.51.100.{idx + 1}")
        admin_auth._record_failed_login(req, "target-admin")
    assert fake_redis.eval_calls > 0
    with pytest.raises(admin_auth.HTTPException) as exc:
        admin_auth._check_rate_limit(_make_request("127.0.0.1", "203.0.113.250"), "target-admin")
    assert exc.value.status_code == 429


class _FakeEvalRedis:
    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self.eval_calls = 0

    def get(self, key: str) -> str | None:
        val = self.store.get(key)
        return str(val) if val is not None else None

    def eval(self, script: str, numkeys: int, key: str, ttl: int) -> int:
        assert numkeys == 1 and "INCR" in script and "EXPIRE" in script
        self.eval_calls += 1
        self.store[key] = self.store.get(key, 0) + 1
        if self.store[key] == 1 or self.ttls.get(key, -1) == -1:
            self.ttls[key] = ttl
        return self.store[key]

    def delete(self, *keys: str) -> None:
        for key in keys:
            self.store.pop(key, None)
            self.ttls.pop(key, None)


def test_atomic_incr_with_ttl_uses_lua_and_supports_stub_fallback() -> None:
    eval_redis = _FakeEvalRedis()
    assert atomic_incr_with_ttl(eval_redis, "k1", 120) == 1
    assert eval_redis.eval_calls == 1
    assert eval_redis.ttls["k1"] == 120

    class StubNoEval:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}
            self.ttls: dict[str, int] = {}

        def incr(self, key: str) -> int:
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        def expire(self, key: str, ttl: int) -> None:
            self.ttls[key] = ttl

    stub = StubNoEval()
    assert atomic_incr_with_ttl(stub, "k2", 90) == 1
    assert stub.ttls["k2"] == 90
