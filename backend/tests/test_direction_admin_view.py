"""Unit tests for the read-only admin academic-profile view."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from app.db.models import MemberProfile
from app.db.models_research_directions import (
    DRAFT_STATUS_DRAFT,
    DRAFT_STATUS_FAILED,
    DRAFT_STATUS_GENERATING,
    TASK_RUNNING,
    ResearchDirection,
    ResearchDirectionVersion,
)
from app.services.direction_admin_view import derive_status, status_by_open_id
from tests.test_admin_member_accounts import run_request
from tests.test_member_auth import FakeSession, make_account

CONFIRMED_AT = datetime(2026, 10, 23, 19, 38, 47, tzinfo=UTC)


def make_direction(**overrides: Any) -> ResearchDirection:
    defaults: dict[str, Any] = {
        "id": 1,
        "owner_account_id": 1,
        "draft_payload": {"name": "事件相机运动估计"},
        "draft_revision": 1,
        "draft_status": DRAFT_STATUS_DRAFT,
        "active_version_id": None,
        "is_active_primary": False,
    }
    defaults.update(overrides)
    return ResearchDirection(**defaults)


def make_version(**overrides: Any) -> ResearchDirectionVersion:
    defaults: dict[str, Any] = {
        "id": 5,
        "direction_id": 1,
        "version_no": 1,
        "relation_type": "primary",
        "confirmed_at": CONFIRMED_AT,
    }
    defaults.update(overrides)
    return ResearchDirectionVersion(**defaults)


def make_member() -> MemberProfile:
    return MemberProfile(
        id=11,
        primary_chat_id="chat_a",
        open_id="ou_student",
        name="小明",
        research_direction="事件相机",
        keywords=[],
        negative_keywords=[],
        profile_data={},
        enabled=True,
    )


def test_derive_status_unbound_and_empty() -> None:
    assert derive_status(account_exists=False, directions=[], versions={}) == {"state": "unbound"}
    assert derive_status(account_exists=True, directions=[], versions={}) == {"state": "none"}


def test_derive_status_confirmed_prefers_active_primary() -> None:
    primary = make_direction(
        id=2,
        is_active_primary=True,
        active_version_id=5,
        draft_payload={"name": "事件相机运动估计"},
    )
    focus = make_direction(id=3, active_version_id=6, draft_payload={"name": "其他方向"})
    status = derive_status(
        account_exists=True,
        directions=[primary, focus],
        versions={5: make_version(), 6: make_version(id=6, direction_id=3, version_no=4)},
    )
    assert status == {
        "state": "confirmed",
        "direction_id": 2,
        "direction_name": "事件相机运动估计",
        "version_no": 1,
        "confirmed_at": CONFIRMED_AT,
    }


def test_derive_status_failed_and_generating() -> None:
    failed = make_direction(
        draft_status=DRAFT_STATUS_FAILED,
        draft_payload={"name": "方向A", "generation_error": "llm timeout"},
    )
    assert derive_status(account_exists=True, directions=[failed], versions={}) == {
        "state": "failed",
        "direction_id": 1,
        "direction_name": "方向A",
        "generation_error": "llm timeout",
    }

    generating = make_direction(
        draft_status=DRAFT_STATUS_GENERATING, draft_payload={"name": "方向B"}
    )
    assert (
        derive_status(account_exists=True, directions=[generating], versions={})["state"]
        == "generating"
    )

    queued = make_direction(id=9, draft_payload={"name": "方向C"})
    status = derive_status(
        account_exists=True,
        directions=[queued],
        versions={},
        task_statuses={9: [TASK_RUNNING]},
    )
    assert status == {"state": "generating", "direction_id": 9, "direction_name": "方向C"}


def test_derive_status_draft_uses_first_direction() -> None:
    first = make_direction(id=4, draft_payload={"name": "方向D"})
    assert derive_status(account_exists=True, directions=[first], versions={}) == {
        "state": "draft",
        "direction_id": 4,
        "direction_name": "方向D",
        "draft_status": DRAFT_STATUS_DRAFT,
    }


def test_status_by_open_id_confirmed() -> None:
    account = make_account()
    primary = make_direction(is_active_primary=True, active_version_id=5)
    session = FakeSession(scalars_results=[[account], [primary], [make_version()], []])
    status = status_by_open_id(session, {account.open_id})
    assert status[account.open_id]["state"] == "confirmed"
    assert status[account.open_id]["version_no"] == 1


def test_status_by_open_id_unbound_and_empty() -> None:
    unbound = FakeSession(scalars_results=[[]])
    assert status_by_open_id(unbound, {"ou_missing"}) == {"ou_missing": {"state": "unbound"}}

    account = make_account()
    empty = FakeSession(scalars_results=[[account], [], []])
    assert status_by_open_id(empty, {account.open_id}) == {account.open_id: {"state": "none"}}


def test_academic_profile_route_requires_admin() -> None:
    response = run_request(
        FakeSession(), "GET", "/api/admin/members/11/academic-profile", headers={}
    )
    assert response.status_code == 401


def test_academic_profile_route_missing_member() -> None:
    response = run_request(FakeSession(get_map={}), "GET", "/api/admin/members/11/academic-profile")
    assert response.status_code == 404


def test_academic_profile_route_returns_view() -> None:
    session = FakeSession(get_map={(MemberProfile, 11): make_member()})
    with patch(
        "app.api.routes.admin_management.direction_admin_view.profile_view",
        return_value={"state": "confirmed", "directions": []},
    ):
        response = run_request(session, "GET", "/api/admin/members/11/academic-profile")
    assert response.status_code == 200
    assert response.json() == {"state": "confirmed", "directions": []}


def test_member_list_includes_academic_status() -> None:
    account = make_account()
    member = make_member()
    primary = make_direction(is_active_primary=True, active_version_id=5)
    session = FakeSession(
        scalar_results=[1],
        scalars_results=[[member], [account], [primary], [make_version()], []],
        execute_results=[[], [], []],
    )
    response = run_request(session, "GET", "/api/admin/members?page=1&page_size=20")
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["academic_profile"]["state"] == "confirmed"
    assert item["academic_profile"]["version_no"] == 1
