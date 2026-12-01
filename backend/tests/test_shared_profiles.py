"""Person-shared explicit profile settings: inherit on join, propagate on edit."""

from typing import Any
from unittest.mock import patch

from app.db.models import MemberChatSubscription, MemberProfile
from app.services.profile_learning import record_admin_update
from app.services.profiles import (
    inherit_explicit_profile,
    propagate_explicit_profile,
    set_direction,
)
from tests.test_admin_member_accounts import run_request
from tests.test_member_auth import FakeSession


def make_profile(**overrides: Any) -> MemberProfile:
    defaults: dict[str, Any] = {
        "id": 1,
        "primary_chat_id": "oc_a",
        "open_id": "ou_member",
        "research_direction": "",
        "keywords": [],
        "negative_keywords": [],
        "profile_data": {},
    }
    defaults.update(overrides)
    return MemberProfile(**defaults)


def explicit_names(profile: MemberProfile) -> list[str]:
    items = profile.profile_data.get("explicit", {}).get("directions", [])
    return [str(item.get("name")) for item in items if isinstance(item, dict)]


def test_inherit_fills_blank_profile_from_sibling() -> None:
    donor = make_profile(
        id=2,
        primary_chat_id="oc_b",
        research_direction="扩散模型",
        keywords=["扩散"],
        negative_keywords=["灌水"],
    )
    profile = make_profile(id=1, primary_chat_id="oc_a")
    session = FakeSession(scalars_results=[[donor]])

    assert inherit_explicit_profile(session, profile) is True
    assert profile.research_direction == "扩散模型"
    assert profile.keywords == ["扩散"]
    assert profile.negative_keywords == ["灌水"]
    assert "扩散模型" in explicit_names(profile)


def test_inherit_skips_profile_with_existing_content() -> None:
    profile = make_profile(id=1, research_direction="已有方向")
    session = FakeSession()

    assert inherit_explicit_profile(session, profile) is False
    assert profile.research_direction == "已有方向"
    assert session.scalars_results == []


def test_inherit_ignores_blank_siblings() -> None:
    blank = make_profile(id=2, primary_chat_id="oc_b")
    filled = make_profile(
        id=3, primary_chat_id="oc_c", research_direction="推荐系统", keywords=["RecSys"]
    )
    profile = make_profile(id=1, primary_chat_id="oc_a")
    session = FakeSession(scalars_results=[[blank, filled]])

    assert inherit_explicit_profile(session, profile) is True
    assert profile.research_direction == "推荐系统"
    assert profile.keywords == ["RecSys"]


def test_propagate_updates_siblings() -> None:
    profile = make_profile(
        id=1,
        research_direction="扩散模型",
        keywords=["扩散"],
        negative_keywords=["灌水"],
    )
    sibling = make_profile(id=2, primary_chat_id="oc_b")
    session = FakeSession(scalars_results=[[sibling]])

    with patch("app.services.profiles.object_session", return_value=session):
        assert propagate_explicit_profile(profile) == 1

    assert sibling.research_direction == "扩散模型"
    assert sibling.keywords == ["扩散"]
    assert sibling.negative_keywords == ["灌水"]
    assert "扩散模型" in explicit_names(sibling)


def test_propagate_skips_detached_profiles() -> None:
    profile = make_profile(id=1, research_direction="方向")

    assert propagate_explicit_profile(profile) == 0


def test_set_direction_propagates_to_siblings() -> None:
    profile = make_profile(id=1)
    sibling = make_profile(id=2, primary_chat_id="oc_b", research_direction="旧方向")
    session = FakeSession(scalars_results=[[sibling]])

    with patch("app.services.profiles.object_session", return_value=session):
        set_direction(profile, "多模态大模型")

    assert sibling.research_direction == "多模态大模型"
    assert sibling.keywords == profile.keywords
    assert "多模态大模型" in explicit_names(sibling)


def test_clearing_direction_propagates_to_siblings() -> None:
    profile = make_profile(id=1, research_direction="旧方向", keywords=["旧词"])
    sibling = make_profile(
        id=2, primary_chat_id="oc_b", research_direction="旧方向", keywords=["旧词"]
    )
    session = FakeSession(scalars_results=[[sibling]])

    with patch("app.services.profiles.object_session", return_value=session):
        set_direction(profile, "")

    assert sibling.research_direction == ""
    assert sibling.keywords == []


def test_record_admin_update_propagates_to_siblings() -> None:
    profile = make_profile(id=3, research_direction="检索增强")
    sibling = make_profile(id=4, primary_chat_id="oc_b")
    session = FakeSession(scalars_results=[[sibling]])

    with (
        patch("app.services.profile_learning.object_session", return_value=session),
        patch("app.services.profiles.object_session", return_value=session),
    ):
        event = record_admin_update(profile, source="self_edit")

    assert event is not None
    assert event.event_type == "admin_update"
    assert event in session.added
    assert sibling.research_direction == "检索增强"


def test_create_member_reuses_person_and_adds_chat_subscription() -> None:
    donor = make_profile(
        id=9,
        primary_chat_id="oc_old",
        open_id="ou_shared",
        research_direction="扩散模型",
        keywords=["扩散"],
    )
    session = FakeSession(scalar_results=[1, donor], scalars_results=[[], []])

    response = run_request(
        session,
        "POST",
        "/api/admin/members",
        json_body={"chat_id": "oc_new", "open_id": "ou_shared", "name": "小明"},
    )

    assert response.status_code == 201
    assert response.json()["research_direction"] == "扩散模型"
    assert not [item for item in session.added if isinstance(item, MemberProfile)]
    subscriptions = [
        item for item in session.added if isinstance(item, MemberChatSubscription)
    ]
    assert len(subscriptions) == 1
    assert subscriptions[0].chat_id == "oc_new"
    assert subscriptions[0].member_profile_id == 9


def test_update_member_updates_person_profile() -> None:
    member = make_profile(id=5, open_id="ou_shared", research_direction="旧方向")
    session = FakeSession(get_map={(MemberProfile, 5): member})

    with patch("app.services.profile_learning.object_session", return_value=session):
        response = run_request(
            session,
            "PATCH",
            "/api/admin/members/5",
            json_body={"research_direction": "多模态大模型"},
        )

    assert response.status_code == 200
    assert member.research_direction == "多模态大模型"
    assert "多模态大模型" in explicit_names(member)
