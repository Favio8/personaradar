"""API tests for push logs listing filters."""

from datetime import UTC, datetime

from app.db.models import Paper, PushLog
from tests.test_admin_member_accounts import run_request
from tests.test_member_auth import FakeSession


def make_log(**overrides: object) -> PushLog:
    defaults: dict[str, object] = {
        "id": 1,
        "chat_id": "oc_group",
        "paper_id": 1,
        "job_id": None,
        "message_id": "om_msg",
        "status": "success",
        "channel": "digest",
        "error": None,
        "pushed_at": datetime(2026, 8, 25, 1, 0, tzinfo=UTC),
        "created_at": datetime(2026, 8, 25, 1, 0, tzinfo=UTC),
    }
    defaults.update(overrides)
    return PushLog(**defaults)


def make_paper(title: str = "Paper Title") -> Paper:
    return Paper(
        id=1,
        source="arxiv",
        external_id="2608.00001",
        title=title,
        abstract="abstract",
        url="https://arxiv.org/abs/2608.00001",
        published_at=datetime(2026, 8, 25, tzinfo=UTC),
    )


def test_list_push_logs_requires_admin() -> None:
    response = run_request(FakeSession(), "GET", "/api/admin/push-logs", headers={})
    assert response.status_code == 401


def test_list_push_logs_filters_by_channel() -> None:
    session = FakeSession(
        scalar_results=[1],
        execute_results=[[(make_log(channel="realtime"), "Realtime Paper")]],
    )
    response = run_request(session, "GET", "/api/admin/push-logs?channel=realtime")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["channel"] == "realtime"
    assert body["items"][0]["paper_title"] == "Realtime Paper"


def test_list_push_logs_returns_digest_channel_field() -> None:
    session = FakeSession(
        scalar_results=[1],
        execute_results=[[(make_log(), "Digest Paper")]],
    )
    response = run_request(session, "GET", "/api/admin/push-logs")
    assert response.status_code == 200
    assert response.json()["items"][0]["channel"] == "digest"


def test_list_push_logs_accepts_date_range() -> None:
    session = FakeSession(
        scalar_results=[1],
        execute_results=[[(make_log(), "Paper Title")]],
    )
    response = run_request(
        session,
        "GET",
        "/api/admin/push-logs?date_from=2026-08-24&date_to=2026-08-25",
    )
    assert response.status_code == 200
    assert response.json()["total"] == 1
