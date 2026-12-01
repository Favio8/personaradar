"""HTTP, storage, lifecycle and receipt regressions under production transaction settings."""

from __future__ import annotations

import hashlib
import io
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

import jwt
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.models import AdminAuditLog, MemberAccount
from app.db.models_support import (
    SupportAttachment,
    SupportEntry,
    SupportNotificationDelivery,
    SupportTicket,
    SupportUploadSession,
)
from app.db.session import get_db
from app.main import create_app
from app.services.feishu_service import FeishuApiError, FeishuTransportError
from app.services.support_notifications import deliver_event

pytestmark = pytest.mark.integration


class SupportDriver:
    def __init__(
        self, client: TestClient, factory: Any, config: Settings, accounts: list[int]
    ) -> None:
        self.client, self.factory, self.config, self.accounts = client, factory, config, accounts

    def member(self, method: str, path: str, *, person: int = 0, **kwargs: Any) -> Any:
        extra_headers = kwargs.pop("headers", {})
        csrf = "support-test-csrf"
        token = jwt.encode(
            {
                "sub": str(self.accounts[person]),
                "ver": 1,
                "scope": "member",
                "csrf": csrf,
                "exp": datetime.now(UTC) + timedelta(hours=1),
            },
            self.config.admin_session_secret.get_secret_value(),
            algorithm="HS256",
        )
        return self.client.request(
            method,
            "/api/member/support" + path,
            headers={
                "X-CSRF-Token": csrf,
                "Cookie": f"rr_member_session={token}; rr_member_csrf={csrf}",
                **extra_headers,
            },
            **kwargs,
        )

    def admin(self, method: str, path: str, **kwargs: Any) -> Any:
        extra_headers = kwargs.pop("headers", {})
        return self.client.request(
            method,
            "/api/admin/support" + path,
            headers={
                "Authorization": "Bearer " + self.config.admin_api_token.get_secret_value(),
                **extra_headers,
            },
            **kwargs,
        )

    def agent(self, method: str, path: str, token: str, **kwargs: Any) -> Any:
        extra_headers = kwargs.pop("headers", {})
        return self.client.request(
            method,
            "/api/agent/support" + path,
            headers={"Authorization": "Bearer " + token, **extra_headers},
            **kwargs,
        )

    def create(
        self, *, visibility: str = "public", person: int = 0, **overrides: Any
    ) -> dict[str, Any]:
        upload = self.member("POST", "/upload-sessions", person=person, json={})
        assert upload.status_code == 201, upload.text
        payload = {
            "upload_session_id": upload.json()["id"],
            "title": "反馈测试",
            "description": "页面出现异常，需要核对",
            "visibility": visibility,
            **overrides,
        }
        response = self.member("POST", "/tickets", person=person, json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    def command(self, ticket: dict[str, Any], **values: Any) -> dict[str, Any]:
        return {"expected_revision": ticket["revision"], "idempotency_key": str(uuid4()), **values}

    def configure(self, target: str = "ou_support_a") -> None:
        old = self.admin("GET", "/settings").json()
        result = self.admin(
            "PUT",
            "/settings",
            json={
                "expected_revision": old["revision"],
                "enabled": True,
                "recipient_open_id": target,
            },
        )
        assert result.status_code == 200, result.text

    def token(
        self, ticket: dict[str, Any], *, permission: str = "work", scope: str = "selected"
    ) -> dict[str, Any]:
        result = self.admin(
            "POST",
            "/agent-tokens",
            json={
                "name": "Scoped test Agent",
                "permission": permission,
                "access_scope": scope,
                "ticket_keys": [ticket["ticket_no"]],
            },
        )
        assert result.status_code == 201, result.text
        return result.json()


@pytest.fixture
def support(aihot_db: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    aihot_db.configure(autoflush=False)
    config = Settings(
        _env_file=None,
        support_tickets_enabled=True,
        support_upload_dir=str(tmp_path / "support"),
        admin_api_token="support-test-admin-token",
        admin_session_secret="support-test-session-secret-at-least-32-bytes",
        app_release="support-test-release",
        admin_frontend_url="http://testserver",
    )
    monkeypatch.setattr("app.api.security.get_settings", lambda: config)
    monkeypatch.setattr("app.api.routes.support.get_settings", lambda: config)
    monkeypatch.setattr("app.services.support_auth.get_settings", lambda: config)
    monkeypatch.setattr("app.api.routes.support.schedule_events", lambda _ids: None)
    with aihot_db() as session:
        accounts = [
            MemberAccount(
                username="support_a",
                open_id="ou_support_a",
                display_name="成员甲",
                password_hash="synthetic",
                enabled=True,
            ),
            MemberAccount(
                username="support_b",
                open_id="ou_support_b",
                display_name="成员乙",
                password_hash="synthetic",
                enabled=True,
            ),
        ]
        session.add_all(accounts)
        session.commit()
        ids = [row.id for row in accounts]

    def database() -> Any:
        with aihot_db() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield SupportDriver(client, aihot_db, config, ids)


class ReceiptBot:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    def send_card_to_user(self, open_id: str, card: dict[str, Any], *, request_id: str) -> str:
        self.calls.append({"recipient": open_id, "card": card, "request_id": request_id})
        if self.error:
            raise self.error
        return f"support-message-{len(self.calls)}"


def png_bytes() -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (30, 20), "blue").save(stream, format="PNG")
    return stream.getvalue()


def test_public_and_private_feedback_share_one_acl(support: SupportDriver) -> None:
    public = support.create(title="公开问题")
    private = support.create(visibility="private", title="私密账号材料")
    assert public["ticket_no"].startswith("FB-")
    assert support.member("GET", "/tickets", person=1).json()["total"] == 1
    assert support.member("GET", "/tickets?view=mine").json()["total"] == 2
    assert support.member("GET", "/tickets?q=私密", person=1).json()["total"] == 0
    assert support.member("GET", "/tickets/" + private["ticket_no"], person=1).status_code == 404
    assert support.admin("GET", "/tickets?view=all").json()["total"] == 2
    assert support.member("GET", "/tickets/" + public["id"], person=1).status_code == 200
    assert support.member("GET", "/settings").status_code == 404


def test_submit_retries_and_changed_payload_are_idempotent(support: SupportDriver) -> None:
    draft = support.member("POST", "/upload-sessions", json={}).json()
    payload = {
        "upload_session_id": draft["id"],
        "title": "网络重试",
        "description": "响应丢失后再次提交",
    }
    first = support.member("POST", "/tickets", json=payload)
    second = support.member("POST", "/tickets", json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert (
        support.member("POST", "/tickets", json={**payload, "title": "其他内容"}).status_code == 409
    )
    with support.factory() as session:
        assert session.scalar(select(func.count()).select_from(SupportTicket)) == 1
        assert session.scalar(select(func.count()).select_from(SupportNotificationDelivery)) == 1


def test_internal_notes_and_edits_do_not_leak_through_member_views(support: SupportDriver) -> None:
    ticket = support.create()
    result = support.admin(
        "POST",
        f"/tickets/{ticket['id']}/entries",
        json=support.command(ticket, body="internal-only-secret", visibility="internal"),
    )
    assert result.status_code == 201, result.text
    current = result.json()
    member = support.member("GET", f"/tickets/{ticket['id']}").json()
    assert "internal-only-secret" not in str(member)
    assert member["reply_count"] == 0
    assert (
        support.member(
            "POST",
            f"/tickets/{ticket['id']}/entries",
            person=1,
            json=support.command(current, body="伪造内部记录", visibility="internal"),
        ).status_code
        == 403
    )
    edited = support.member(
        "PATCH",
        f"/tickets/{ticket['id']}",
        json=support.command(current, description="修改后的公开描述"),
    )
    assert edited.status_code == 200, edited.text
    assert all("before" not in entry["data"] for entry in edited.json()["entries"])


def test_upload_publication_privacy_and_bundle_hashes(support: SupportDriver) -> None:
    draft = support.member("POST", "/upload-sessions", json={}).json()
    body = png_bytes()
    upload_path = f"/upload-sessions/{draft['id']}/files"
    response = support.member(
        "POST", upload_path, content=body, headers={"X-Filename": "screen.png"}
    )
    assert response.status_code == 201, response.text
    attachment = response.json()
    repeated = support.member(
        "POST", upload_path, content=body, headers={"X-Filename": "screen.png"}
    )
    assert repeated.json()["id"] == attachment["id"]
    assert (
        support.member("GET", f"/files/{attachment['id']}?mode=preview", person=1).status_code
        == 404
    )
    ticket = support.member(
        "POST",
        "/tickets",
        json={
            "upload_session_id": draft["id"],
            "title": "私密截图",
            "description": "截图包含账号信息",
            "visibility": "private",
            "attachment_ids": [attachment["id"]],
        },
    ).json()
    assert support.member("GET", f"/files/{attachment['id']}", person=1).status_code == 404
    preview = support.member("GET", f"/files/{attachment['id']}?mode=preview")
    assert preview.status_code == 200 and preview.headers["content-type"].startswith("image/png")
    exported = support.admin("GET", f"/tickets/{ticket['id']}/export?format=zip")
    assert exported.status_code == 200, exported.text
    with ZipFile(io.BytesIO(exported.content)) as archive:
        assert {"feedback.md", "feedback.json"} <= set(archive.namelist())
        files = [name for name in archive.namelist() if name.startswith("attachments/")]
        assert len(files) == 1 and ".." not in files[0]
        assert hashlib.sha256(archive.read(files[0])).hexdigest() == attachment["sha256"]


def test_lifecycle_and_agent_scope(support: SupportDriver) -> None:
    ticket = support.create(visibility="private")
    other = support.create(visibility="private", person=1)
    token = support.token(ticket)
    assert support.agent("GET", f"/tickets/{other['id']}", token["token"]).status_code == 404
    claimed = support.agent(
        "POST", f"/tickets/{ticket['id']}/claim", token["token"], json=support.command(ticket)
    )
    assert claimed.status_code == 200, claimed.text
    ticket = claimed.json()
    staged = support.agent(
        "POST",
        "/upload-sessions",
        token["token"],
        json={
            "purpose": "entry",
            "ticket_key": ticket["id"],
        },
    ).json()
    assert (
        support.agent(
            "POST",
            f"/tickets/{ticket['id']}/transitions",
            token["token"],
            json=support.command(ticket, status="resolved"),
        ).status_code
        == 403
    )
    payload = support.command(
        ticket,
        run_id="test-run",
        summary="修复完成",
        root_cause="已复现原因",
        verification="专项通过",
        public_summary="问题已处理",
        public_verification="请重新打开页面验证",
        next_status="pending_verification",
        release_status="deployed",
    )
    work = support.agent("POST", f"/tickets/{ticket['id']}/worklogs", token["token"], json=payload)
    assert work.status_code == 201, work.text
    repeat = support.agent(
        "POST", f"/tickets/{ticket['id']}/worklogs", token["token"], json=payload
    )
    assert repeat.status_code == 201
    assert repeat.json()["revision"] == work.json()["revision"]
    owner = support.member("GET", f"/tickets/{ticket['id']}").json()
    assert "已复现原因" not in str(owner)
    assert owner["resolution"]["public_summary"] == "问题已处理"
    resolved = support.member(
        "POST",
        f"/tickets/{ticket['id']}/transitions",
        json=support.command(owner, status="resolved"),
    )
    assert resolved.status_code == 200 and resolved.json()["status"] == "resolved"
    final = resolved.json()
    assert (
        support.agent(
            "POST",
            f"/tickets/{ticket['id']}/transitions",
            token["token"],
            json=support.command(final, status="pending", reason="agent reopen"),
        ).status_code
        == 403
    )
    assert (
        support.agent(
            "POST",
            f"/tickets/{ticket['id']}/entries",
            token["token"],
            json=support.command(final, body="late agent write"),
        ).status_code
        == 403
    )
    assert (
        support.agent(
            "POST",
            f"/upload-sessions/{staged['id']}/files",
            token["token"],
            content=b"late file",
            headers={"X-Filename": "late.log"},
        ).status_code
        == 403
    )
    assert (
        support.agent(
            "POST", f"/tickets/{ticket['id']}/worklogs", token["token"], json=payload
        ).status_code
        == 201
    )
    reopened = support.member(
        "POST",
        f"/tickets/{ticket['id']}/transitions",
        json=support.command(resolved.json(), status="pending", reason="仍然可以复现"),
    )
    assert reopened.status_code == 200 and reopened.json()["status"] == "pending"
    assert support.admin("POST", f"/agent-tokens/{token['id']}/revoke").status_code == 200
    assert (
        support.agent("GET", f"/tickets/{ticket['id']}/context", token["token"]).status_code == 401
    )


def test_private_notification_hides_body_and_routes_to_latest_receiver(
    support: SupportDriver,
) -> None:
    support.configure()
    ticket = support.create(
        visibility="private", title="secret-title", description="secret-password-and-screenshot"
    )
    support.configure("ou_support_b")
    with support.factory() as session:
        event = session.scalar(
            select(SupportEntry).where(
                SupportEntry.ticket_id == ticket["id"], SupportEntry.kind == "created"
            )
        )
        identity = event.id
    bot = ReceiptBot()
    assert deliver_event(support.factory, support.config, identity, feishu=bot)["calls"] == 1
    assert bot.calls[0]["recipient"] == "ou_support_b"
    assert "secret-" not in str(bot.calls[0]["card"])
    assert deliver_event(support.factory, support.config, identity, feishu=bot)["calls"] == 0
    assert len(bot.calls) == 1


def test_role_recipients_are_deduplicated_with_real_receipts(support: SupportDriver) -> None:
    support.configure()
    ticket = support.create()
    reply = support.member(
        "POST",
        f"/tickets/{ticket['id']}/entries",
        person=1,
        json=support.command(ticket, body="我也遇到这个问题"),
    )
    assert reply.status_code == 201, reply.text
    with support.factory() as session:
        event = session.scalar(
            select(SupportEntry).where(
                SupportEntry.ticket_id == ticket["id"], SupportEntry.kind == "comment"
            )
        )
        identity = event.id
    bot = ReceiptBot()
    assert deliver_event(support.factory, support.config, identity, feishu=bot)["calls"] == 1
    with support.factory() as session:
        rows = list(
            session.scalars(
                select(SupportNotificationDelivery).where(
                    SupportNotificationDelivery.entry_id == identity
                )
            )
        )
        assert len(rows) == 2 and {row.message_id for row in rows} == {"support-message-1"}
        assert all(row.status == "sent" for row in rows)


@pytest.mark.parametrize(
    "error,expected",
    [
        (FeishuApiError("rate-limited", retryable=True), "retry_wait"),
        (FeishuApiError("recipient-rejected"), "failed"),
        (FeishuTransportError("connection-lost"), "unknown"),
    ],
)
def test_notification_failures_preserve_the_saved_ticket(
    support: SupportDriver, error: Exception, expected: str
) -> None:
    support.configure()
    ticket = support.create()
    with support.factory() as session:
        event_id = session.scalar(
            select(SupportEntry.id).where(
                SupportEntry.ticket_id == ticket["id"], SupportEntry.kind == "created"
            )
        )
    bot = ReceiptBot(error)
    deliver_event(support.factory, support.config, event_id, feishu=bot)
    with support.factory() as session:
        row = session.scalar(
            select(SupportNotificationDelivery).where(
                SupportNotificationDelivery.entry_id == event_id
            )
        )
        assert row.status == expected and row.message_id is None
        assert session.get(SupportTicket, ticket["id"]).status == "pending"


def test_readonly_tokens_auth_and_csrf_are_enforced(support: SupportDriver) -> None:
    ticket = support.create(visibility="private")
    readonly = support.token(ticket, permission="read")
    assert (
        support.agent("GET", f"/tickets/{ticket['id']}/context", readonly["token"]).status_code
        == 200
    )
    assert (
        support.agent(
            "POST",
            f"/tickets/{ticket['id']}/claim",
            readonly["token"],
            json=support.command(ticket),
        ).status_code
        == 403
    )
    assert support.agent("GET", "/settings", readonly["token"]).status_code == 404
    assert support.client.get("/api/member/support/tickets").status_code == 401
    csrf = "csrf-probe"
    token = jwt.encode(
        {
            "sub": str(support.accounts[0]),
            "ver": 1,
            "scope": "member",
            "csrf": csrf,
            "exp": datetime.now(UTC) + timedelta(hours=1),
        },
        support.config.admin_session_secret.get_secret_value(),
        algorithm="HS256",
    )
    result = support.client.post(
        "/api/member/support/upload-sessions",
        json={},
        headers={"Cookie": f"rr_member_session={token}; rr_member_csrf={csrf}"},
    )
    assert result.status_code == 403
    with support.factory() as session:
        from app.db.models_support import SupportAgentToken

        row = session.get(SupportAgentToken, readonly["id"])
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    assert (
        support.agent("GET", f"/tickets/{ticket['id']}/context", readonly["token"]).status_code
        == 401
    )


def test_privacy_changes_and_private_duplicate_references(support: SupportDriver) -> None:
    from app.services.support_auth import SupportActor
    from app.services.support_tickets import can_publish

    first = SupportActor(kind="admin", id="first", name="First admin")
    second = SupportActor(kind="admin", id="second", name="Second admin")
    own = SupportTicket(creator_key=first.key)
    assert can_publish(first, own) and not can_publish(second, own)
    private = support.create(visibility="private")
    public = support.create(person=1)
    rejected = support.admin(
        "POST",
        f"/tickets/{private['id']}/visibility",
        json=support.command(private, visibility="public", reason="request"),
    )
    assert rejected.status_code == 403
    made_private = support.admin(
        "POST",
        f"/tickets/{public['id']}/visibility",
        json=support.command(public, visibility="private", reason="contains personal information"),
    )
    assert made_private.status_code == 200
    assert support.member("GET", f"/tickets/{public['id']}").status_code == 404
    published = support.member(
        "POST",
        f"/tickets/{public['id']}/visibility",
        person=1,
        json=support.command(made_private.json(), visibility="public"),
    )
    assert published.status_code == 200
    closed = support.admin(
        "POST",
        f"/tickets/{public['id']}/transitions",
        json=support.command(
            published.json(),
            status="closed",
            reason="关联重复处理",
            duplicate_ticket_key=private["ticket_no"],
        ),
    )
    assert (
        closed.status_code == 200
        and closed.json()["duplicate"]["ticket_no"] == private["ticket_no"]
    )
    peer = support.member("GET", f"/tickets/{public['id']}", person=1)
    assert peer.status_code == 200 and "duplicate" not in peer.json()


def test_assignment_revokes_old_selected_agent_access(support: SupportDriver) -> None:
    ticket = support.create(visibility="private")
    first = support.token(ticket)
    second = support.token(ticket)
    assigned = support.admin(
        "POST",
        f"/tickets/{ticket['id']}/assignment",
        json=support.command(ticket, agent_token_id=first["id"], reason="first handler"),
    )
    assert assigned.status_code == 200
    transferred = support.admin(
        "POST",
        f"/tickets/{ticket['id']}/assignment",
        json=support.command(assigned.json(), agent_token_id=second["id"], reason="handoff"),
    )
    assert transferred.status_code == 200
    assert support.agent("GET", f"/tickets/{ticket['id']}", first["token"]).status_code == 404
    assert support.agent("GET", f"/tickets/{ticket['id']}", second["token"]).status_code == 200


def test_stale_versions_do_not_overwrite_another_handlers_changes(support: SupportDriver) -> None:
    ticket = support.create()
    claimed = support.admin("POST", f"/tickets/{ticket['id']}/claim", json=support.command(ticket))
    assert claimed.status_code == 200
    stale = support.member(
        "PATCH", f"/tickets/{ticket['id']}", json=support.command(ticket, description="stale edit")
    )
    assert stale.status_code in {403, 409}
    assert (
        support.member("GET", f"/tickets/{ticket['id']}").json()["description"]
        == ticket["description"]
    )
    agent = support.token(claimed.json())
    conflict = support.agent(
        "POST",
        f"/tickets/{ticket['id']}/claim",
        agent["token"],
        json=support.command(claimed.json()),
    )
    assert conflict.status_code == 409


def test_expired_stage_and_foreign_file_binding_are_rejected(support: SupportDriver) -> None:
    draft = support.member("POST", "/upload-sessions", json={}).json()
    with support.factory() as session:
        row = session.get(SupportUploadSession, draft["id"])
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    result = support.member(
        "POST",
        "/tickets",
        json={"upload_session_id": draft["id"], "title": "expired", "description": "expired"},
    )
    assert result.status_code == 409
    first = support.member("POST", "/upload-sessions", json={}).json()
    file = support.member(
        "POST",
        f"/upload-sessions/{first['id']}/files",
        content=b"error log",
        headers={"X-Filename": "debug.log"},
    ).json()
    second = support.member("POST", "/upload-sessions", person=1, json={}).json()
    stolen = support.member(
        "POST",
        "/tickets",
        person=1,
        json={
            "upload_session_id": second["id"],
            "title": "foreign",
            "description": "foreign",
            "attachment_ids": [file["id"]],
        },
    )
    assert stolen.status_code == 422
    with support.factory() as session:
        assert session.scalar(select(func.count()).select_from(SupportTicket)) == 0


@pytest.mark.parametrize(
    "name,body",
    [
        ("fake.png", b"not an image"),
        ("fake.pdf", b"not a PDF"),
        ("script.svg", b"<svg/>"),
        ("binary.log", b"\x00MZ\x01"),
    ],
)
def test_malformed_attachment_types_do_not_publish_rows(
    support: SupportDriver, name: str, body: bytes
) -> None:
    draft = support.member("POST", "/upload-sessions", json={}).json()
    response = support.member(
        "POST", f"/upload-sessions/{draft['id']}/files", content=body, headers={"X-Filename": name}
    )
    assert response.status_code == 422
    with support.factory() as session:
        assert session.scalar(select(func.count()).select_from(SupportAttachment)) == 0


def test_missing_notification_config_blocks_delivery_without_losing_feedback(
    support: SupportDriver,
) -> None:
    ticket = support.create()
    with support.factory() as session:
        event_id = session.scalar(
            select(SupportEntry.id).where(
                SupportEntry.ticket_id == ticket["id"], SupportEntry.kind == "created"
            )
        )
    bot = ReceiptBot()
    deliver_event(support.factory, support.config, event_id, feishu=bot)
    assert bot.calls == []
    with support.factory() as session:
        row = session.scalar(
            select(SupportNotificationDelivery).where(
                SupportNotificationDelivery.entry_id == event_id
            )
        )
        assert row.status == "blocked"
        row.next_attempt_at = None
        session.commit()
    support.configure()
    deliver_event(support.factory, support.config, event_id, feishu=bot)
    assert len(bot.calls) == 1


def test_network_unknown_requires_explicit_retry_and_keeps_request_identity(
    support: SupportDriver,
) -> None:
    support.configure()
    ticket = support.create()
    with support.factory() as session:
        row = session.scalar(
            select(SupportNotificationDelivery).where(
                SupportNotificationDelivery.ticket_id == ticket["id"]
            )
        )
        event_id, delivery_id = row.entry_id, row.id
    lost = ReceiptBot(FeishuTransportError("response lost"))
    deliver_event(support.factory, support.config, event_id, feishu=lost)
    deliver_event(support.factory, support.config, event_id, feishu=lost)
    assert len(lost.calls) == 1
    assert support.admin("POST", f"/deliveries/{delivery_id}/retry").status_code == 202
    recovered = ReceiptBot()
    deliver_event(support.factory, support.config, event_id, feishu=recovered)
    assert recovered.calls[0]["request_id"] == lost.calls[0]["request_id"]


def test_feature_flag_and_disabled_accounts_reject_access(support: SupportDriver) -> None:
    ticket = support.create(visibility="private")
    support.config.support_tickets_enabled = False
    assert support.member("GET", "/meta").json()["enabled"] is False
    assert support.member("GET", f"/tickets/{ticket['id']}").status_code == 404
    support.config.support_tickets_enabled = True
    with support.factory() as session:
        session.get(MemberAccount, support.accounts[0]).enabled = False
        session.commit()
    assert support.member("GET", f"/tickets/{ticket['id']}").status_code in {401, 403}


def test_upload_limits_and_retry_after_removing_failed_file(support: SupportDriver) -> None:
    support.config.support_max_files_per_entry = 2
    support.config.support_max_file_mb = 1
    draft = support.member("POST", "/upload-sessions", json={}).json()
    path = f"/upload-sessions/{draft['id']}/files"
    first = support.member("POST", path, content=b"log1", headers={"X-Filename": "1.log"}).json()
    assert (
        support.member(
            "POST", path, content=b"x" * (1024 * 1024 + 1), headers={"X-Filename": "large.log"}
        ).status_code
        == 413
    )
    assert (
        support.member("POST", path, content=b"log2", headers={"X-Filename": "2.txt"}).status_code
        == 201
    )
    assert (
        support.member("POST", path, content=b"log3", headers={"X-Filename": "3.md"}).status_code
        == 422
    )
    assert support.member("DELETE", f"/files/{first['id']}").status_code == 200
    restored = support.member("POST", path, content=b"log1", headers={"X-Filename": "1.log"})
    assert restored.status_code == 201 and restored.json()["id"] == first["id"]
    assert support.member("GET", f"/files/{first['id']}").content == b"log1"


def test_ticket_total_limit_rolls_back_publication(support: SupportDriver) -> None:
    support.config.support_max_ticket_mb = 1
    draft = support.member("POST", "/upload-sessions", json={}).json()
    ids = []
    for index in range(2):
        response = support.member(
            "POST",
            f"/upload-sessions/{draft['id']}/files",
            content=str(index).encode() + b"x" * 600_000,
            headers={"X-Filename": f"{index}.txt"},
        )
        assert response.status_code == 201
        ids.append(response.json()["id"])
    payload = {
        "upload_session_id": draft["id"],
        "title": "limit",
        "description": "retained fields",
        "attachment_ids": ids,
    }
    assert support.member("POST", "/tickets", json=payload).status_code == 413
    assert support.member("GET", f"/files/{ids[0]}").status_code == 200
    accepted = support.member("POST", "/tickets", json={**payload, "attachment_ids": ids[:1]})
    assert accepted.status_code == 201
    with support.factory() as session:
        assert session.scalar(select(func.count()).select_from(SupportTicket)) == 1


def test_invalid_and_valid_uploads_in_parallel_release_database_locks(
    support: SupportDriver,
) -> None:
    draft = support.member("POST", "/upload-sessions", json={}).json()
    path = f"/upload-sessions/{draft['id']}/files"

    def upload(name: str) -> Any:
        return support.member("POST", path, content=b"synthetic text", headers={"X-Filename": name})

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(upload, name) for name in ["invalid.png", "valid.log"]]
        responses = [request.result(timeout=20) for request in requests]
    assert sorted(row.status_code for row in responses) == [201, 422]
    assert support.admin("GET", "/settings").status_code == 200


def test_concurrent_submit_and_agent_claim_are_serialized(support: SupportDriver) -> None:
    draft = support.member("POST", "/upload-sessions", json={}).json()
    payload = {
        "upload_session_id": draft["id"],
        "title": "concurrent",
        "description": "same request",
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: support.member("POST", "/tickets", json=payload), range(2))
        )
    assert [row.status_code for row in results] == [201, 201]
    assert results[0].json()["id"] == results[1].json()["id"]
    ticket = results[0].json()
    tokens = [support.token(ticket), support.token(ticket)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(
            pool.map(
                lambda token: support.agent(
                    "POST",
                    f"/tickets/{ticket['id']}/claim",
                    token["token"],
                    json=support.command(ticket),
                ),
                tokens,
            )
        )
    assert sorted(row.status_code for row in claims) == [200, 409]
    assert (
        next(row for row in claims if row.status_code == 409).json()["current_status"]
        == "processing"
    )


def test_two_notification_workers_share_one_receipt(support: SupportDriver) -> None:
    support.configure()
    ticket = support.create()
    with support.factory() as session:
        event = session.scalar(
            select(SupportEntry.id).where(SupportEntry.ticket_id == ticket["id"])
        )
    bot = ReceiptBot()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: deliver_event(support.factory, support.config, event, feishu=bot),
                range(2),
            )
        )
    assert sum(item["calls"] for item in results) == 1
    assert len(bot.calls) == 1


def test_retry_budget_and_interrupted_worker_require_review(support: SupportDriver) -> None:
    support.configure()
    ticket = support.create()
    with support.factory() as session:
        row = session.scalar(
            select(SupportNotificationDelivery).where(
                SupportNotificationDelivery.ticket_id == ticket["id"]
            )
        )
        event_id, delivery_id = row.entry_id, row.id
    bot = ReceiptBot(FeishuApiError("rate limited", retryable=True))
    for attempt in range(3):
        deliver_event(support.factory, support.config, event_id, feishu=bot)
        with support.factory() as session:
            row = session.get(SupportNotificationDelivery, delivery_id)
            assert row.automatic_attempts == attempt + 1
            if attempt < 2:
                delay = (row.next_attempt_at - datetime.now(UTC)).total_seconds()
                assert 25 <= delay <= (31 if attempt == 0 else 121)
            row.next_attempt_at = None
            session.commit()
    assert len(bot.calls) == 3
    deliver_event(support.factory, support.config, event_id, feishu=bot)
    assert len(bot.calls) == 3
    with support.factory() as session:
        row = session.get(SupportNotificationDelivery, delivery_id)
        assert row.status == "failed"
        row.status = "sending"
        row.lease_token = "interrupted-lease"
        row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        row.attempts = [{"id": "old-attempt", "status": "sending"}]
        session.commit()
    deliver_event(support.factory, support.config, event_id, feishu=bot)
    with support.factory() as session:
        row = session.get(SupportNotificationDelivery, delivery_id)
        assert row.status == "unknown" and row.attempts[0]["status"] == "unknown"
    assert len(bot.calls) == 3

    from app.services.support_notifications import _finish

    with support.factory() as session:
        _finish(
            session,
            {"ids": [delivery_id], "attempt_id": "old-attempt"},
            "interrupted-lease",
            message_id="late-verified-receipt",
            error=None,
        )
    with support.factory() as session:
        row = session.get(SupportNotificationDelivery, delivery_id)
        assert row.status == "sent" and row.message_id == "late-verified-receipt"


def test_reporter_rebinding_and_account_deletion_preserve_private_ownership(
    support: SupportDriver,
) -> None:
    support.configure()
    ticket = support.create(visibility="private")
    claimed = support.admin(
        "POST", f"/tickets/{ticket['id']}/claim", json=support.command(ticket)
    ).json()
    token = support.token(claimed)
    with support.factory() as session:
        account = session.get(MemberAccount, support.accounts[0])
        account.open_id = "ou_support_rebound"
        session.commit()
        event_id = session.scalar(
            select(SupportEntry.id).where(
                SupportEntry.ticket_id == ticket["id"], SupportEntry.kind == "assignment"
            )
        )
    assert support.member("GET", f"/tickets/{ticket['id']}").status_code == 200
    bot = ReceiptBot()
    deliver_event(support.factory, support.config, event_id, feishu=bot)
    assert bot.calls[0]["recipient"] == "ou_support_rebound"
    with support.factory() as session:
        session.delete(session.get(MemberAccount, support.accounts[0]))
        session.commit()
    assert support.member("GET", f"/tickets/{ticket['id']}", person=1).status_code == 404
    assert support.agent("GET", f"/tickets/{ticket['id']}", token["token"]).status_code == 200
    assert support.admin("GET", f"/tickets/{ticket['id']}").json()["reporter_name"] == "已注销成员"


def test_associated_context_is_rechecked_for_each_reader(support: SupportDriver) -> None:
    ticket = support.create()
    with support.factory() as session:
        row = session.get(SupportTicket, ticket["id"])
        row.context = {
            "page_path": "/portal/topics",
            "resource_refs": [
                {"kind": "topic", "id": str(uuid4()), "label": "private report title"}
            ],
        }
        session.commit()
    member = support.member("GET", f"/tickets/{ticket['id']}", person=1)
    assert member.status_code == 200
    assert "private report title" not in member.text
    assert support.admin("GET", f"/tickets/{ticket['id']}").json()["context"]["resource_refs"]


def test_agent_reads_are_audited_and_storage_orphans_are_recoverable(
    support: SupportDriver,
) -> None:
    from app.services.support_files import cleanup_expired, storage_path

    ticket = support.create()
    token = support.token(ticket, permission="read")
    assert (
        support.agent("GET", f"/tickets/{ticket['id']}/context", token["token"]).status_code == 200
    )
    with support.factory() as session:
        logged = session.scalar(
            select(AdminAuditLog).where(AdminAuditLog.action == "support_agent_request")
        )
        assert logged.resource_id == token["id"] and logged.actor == "Scoped test Agent"
    path = storage_path(support.config, f"files/{uuid4().hex}.txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"orphan from rolled back upload")
    old = (datetime.now(UTC) - timedelta(hours=25)).timestamp()
    os.utime(path, (old, old))
    with support.factory() as session:
        result = cleanup_expired(session, support.config)
    assert result["removed_files"] == 1 and not path.exists()


def test_reopened_ticket_keeps_previous_verification_evidence(support: SupportDriver) -> None:
    ticket = support.create()
    ticket = support.admin(
        "POST", f"/tickets/{ticket['id']}/claim", json=support.command(ticket)
    ).json()
    path = f"/tickets/{ticket['id']}"
    first = support.admin(
        "POST",
        path + "/transitions",
        json=support.command(
            ticket,
            status="pending_verification",
            public_summary="first result",
            verification_steps="first verification",
            release_status="answered",
        ),
    )
    assert first.status_code == 200
    ticket = support.member(
        "POST", path + "/transitions", json=support.command(first.json(), status="resolved")
    ).json()
    ticket = support.member(
        "POST",
        path + "/transitions",
        json=support.command(ticket, status="pending", reason="reproduced again"),
    ).json()
    resumed = support.admin(
        "POST",
        path + "/worklogs",
        json=support.command(
            ticket,
            run_id="reopened-run",
            summary="continue investigation",
            next_status="processing",
        ),
    )
    assert resumed.status_code == 201
    assert resumed.json()["resolution"]["verification_steps"] == "first verification"
    second = support.admin(
        "POST",
        path + "/transitions",
        json=support.command(
            resumed.json(),
            status="pending_verification",
            public_summary="second result",
            verification_steps="second verification",
            release_status="answered",
        ),
    )
    assert second.status_code == 200
    member = support.member("GET", path).json()
    assert member["resolution"]["verification_steps"] == "second verification"
    methods = {
        entry["data"].get("resolution", {}).get("verification_steps") for entry in member["entries"]
    }
    assert {"first verification", "second verification"} <= methods
    exported = support.admin("GET", path + "/export?format=markdown")
    assert "first verification" in exported.text and "second verification" in exported.text


def test_notification_attachment_counts_and_internal_removal_visibility(
    support: SupportDriver,
) -> None:
    support.configure()
    draft = support.member("POST", "/upload-sessions", json={}).json()
    files = [
        support.member(
            "POST",
            f"/upload-sessions/{draft['id']}/files",
            content=f"public log {index}".encode(),
            headers={"X-Filename": f"{index}.log"},
        ).json()["id"]
        for index in range(2)
    ]
    ticket = support.member(
        "POST",
        "/tickets",
        json={
            "upload_session_id": draft["id"],
            "title": "public attachments",
            "description": "public content",
            "attachment_ids": files,
        },
    ).json()
    upload = support.admin(
        "POST", "/upload-sessions", json={"purpose": "entry", "ticket_key": ticket["id"]}
    ).json()
    private_file = support.admin(
        "POST",
        f"/upload-sessions/{upload['id']}/files",
        content=b"internal content",
        headers={"X-Filename": "internal.log"},
    ).json()
    note = support.admin(
        "POST",
        f"/tickets/{ticket['id']}/entries",
        json=support.command(
            ticket,
            body="internal evidence",
            visibility="internal",
            upload_session_id=upload["id"],
            attachment_ids=[private_file["id"]],
        ),
    ).json()
    forwarded = support.admin(
        "POST", f"/tickets/{ticket['id']}/forward", json=support.command(note)
    ).json()
    with support.factory() as session:
        event = session.scalar(
            select(SupportEntry.id).where(
                SupportEntry.ticket_id == ticket["id"], SupportEntry.kind == "forward"
            )
        )
    bot = ReceiptBot()
    deliver_event(support.factory, support.config, event, feishu=bot)
    assert "附件 2 个" in str(bot.calls[0]["card"])
    assert "internal evidence" not in str(bot.calls[0]["card"])
    before = support.member("GET", f"/tickets/{ticket['id']}").json()
    removed = support.admin("DELETE", f"/files/{private_file['id']}")
    assert removed.status_code == 200
    after = support.member("GET", f"/tickets/{ticket['id']}").json()
    assert after["updated_at"] == before["updated_at"]
    assert not any(entry["kind"] == "attachment_removed" for entry in after["entries"])
    assert forwarded["status"] == "pending"
