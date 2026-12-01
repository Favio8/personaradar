"""HTTP contract tests for the research-direction feature switches and legacy guard."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from app.core.config import Settings
from app.db.models import MemberAccount, MemberProfile
from tests.test_member_auth import FakeSession, make_account, run_request
from tests.test_member_portal import CSRF, member_cookies

DISABLED = Settings(_env_file=None, research_directions_enabled=False)
ENABLED = Settings(_env_file=None, research_directions_enabled=True)


def _get_map() -> dict[tuple[type, int], Any]:
    return {
        (MemberAccount, 1): make_account(),
        (MemberProfile, 11): MemberProfile(
            id=11,
            primary_chat_id="chat_a",
            open_id="ou_student",
            research_direction="事件相机",
            keywords=["event camera"],
            profile_data={},
            enabled=True,
        ),
    }


def test_list_reports_disabled_without_exposing_directions() -> None:
    session = FakeSession(get_map=_get_map())
    with patch(
        "app.api.routes.research_directions.get_settings", return_value=DISABLED
    ):
        response = run_request(
            session,
            "GET",
            "/api/member/research-directions",
            cookies=member_cookies(),
        )
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["items"] == []


def test_create_is_rejected_while_disabled() -> None:
    session = FakeSession(get_map=_get_map())
    with patch(
        "app.api.routes.research_directions.get_settings", return_value=DISABLED
    ):
        response = run_request(
            session,
            "POST",
            "/api/member/research-directions",
            json_body={"name": "事件相机", "description": "关注低功耗目标检测"},
            headers=CSRF,
            cookies=member_cookies(),
        )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "feature_disabled"


def test_academic_profile_reports_disabled() -> None:
    session = FakeSession(get_map=_get_map())
    with patch(
        "app.api.routes.research_directions.get_settings", return_value=DISABLED
    ):
        response = run_request(
            session,
            "GET",
            "/api/member/academic-profile",
            cookies=member_cookies(),
        )
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["has_confirmed_directions"] is False


def test_legacy_profile_write_is_blocked_once_directions_are_confirmed() -> None:
    session = FakeSession(
        get_map=_get_map(),
        scalar_results=[make_account(), 1],
    )
    with patch(
        "app.services.research_directions.get_settings", return_value=ENABLED
    ):
        response = run_request(
            session,
            "PUT",
            "/api/member/profiles/11",
            json_body={"research_direction": "旧方向文本"},
            headers=CSRF,
            cookies=member_cookies(),
        )
    assert response.status_code == 409
    assert "我的研究方向" in response.json()["detail"]
