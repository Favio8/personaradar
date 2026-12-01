"""Account isolation, state transitions and review snapshots on real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.models import (
    AdminAuditLog,
    FeishuChat,
    MemberAccount,
    MemberBookmark,
    MemberChatSubscription,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    Paper,
)
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_research_directions import ResearchDirection, ResearchDirectionVersion
from app.db.session import get_db
from app.main import create_app
from app.services.feedback import handle_feedback
from app.services.profile_checks import check_snapshot
from app.services.profile_learning import record_feedback_event

pytestmark = pytest.mark.integration


class LibraryDriver:
    def __init__(
        self,
        factory: Any,
        config: Settings,
        accounts: list[int],
        profiles: list[int],
        paper: int,
        direction: int,
    ) -> None:
        self.factory, self.config = factory, config
        self.accounts, self.profiles, self.paper, self.direction = (
            accounts,
            profiles,
            paper,
            direction,
        )
        app = create_app()

        def database() -> Any:
            with factory() as session:
                yield session

        app.dependency_overrides[get_db] = database
        self.client = TestClient(app)

    def member(self, method: str, path: str, *, person: int = 0, **kwargs: Any) -> Any:
        csrf = "library-test-csrf"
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
            "/api/member" + path,
            headers={
                "X-CSRF-Token": csrf,
                "Cookie": f"rr_member_session={token}; rr_member_csrf={csrf}",
            },
            **kwargs,
        )

    def admin(self, method: str, path: str = "", **kwargs: Any) -> Any:
        return self.client.request(
            method,
            "/api/admin/profile-checks" + path,
            headers={
                "Authorization": "Bearer " + self.config.admin_api_token.get_secret_value(),
            },
            **kwargs,
        )


@pytest.fixture
def library(aihot_db: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    aihot_db.configure(autoflush=False)
    config = Settings(
        _env_file=None,
        research_directions_enabled=True,
        lab_directions_enabled=True,
        lab_recommendations_enabled=True,
        admin_api_token="library-test-admin-token",
        admin_session_secret="library-test-session-secret-at-least-32-bytes",
    )
    for module in [
        "app.api.security",
        "app.api.routes.admin_profile_checks",
        "app.api.routes.member_portal",
    ]:
        monkeypatch.setattr(module + ".get_settings", lambda: config)
    monkeypatch.setattr("app.services.feedback.SessionLocal", aihot_db)
    monkeypatch.setattr("app.workers.tasks.enqueue_process_feedback", lambda *args: None)
    with aihot_db() as session:
        session.add_all([FeishuChat(chat_id="a"), FeishuChat(chat_id="b")])
        accounts = [
            MemberAccount(
                username=f"student_{i}",
                open_id=f"ou_{i}",
                password_hash="test",
                display_name=f"成员{i}",
            )
            for i in range(2)
        ]
        profiles = [
            MemberProfile(open_id=f"ou_{i}", primary_chat_id="a", name=f"成员{i}") for i in range(2)
        ]
        paper = Paper(
            source="arxiv",
            external_id="test",
            title="Event camera paper",
            abstract="事件相机",
            authors=["A"],
            url="https://example.org/paper",
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
        )
        direction = LabDirection(
            name="事件方向",
            name_key="event",
            description="事件视觉",
            status="active",
            profile_status="pending",
        )
        session.add_all([*accounts, *profiles, paper, direction])
        session.flush()
        for chat in ["a", "b"]:
            session.add(MemberChatSubscription(member_profile_id=profiles[0].id, chat_id=chat))
            session.add(
                MemberRecommendation(
                    member_profile_id=profiles[0].id,
                    chat_id=chat,
                    paper_id=paper.id,
                    score=90,
                    reason="相关",
                    rank=1,
                    status="pushed",
                )
            )
        session.commit()
        driver = LibraryDriver(
            aihot_db,
            config,
            [row.id for row in accounts],
            [row.id for row in profiles],
            paper.id,
            direction.id,
        )
    yield driver
    driver.client.close()


def test_bookmarks_preserve_independent_state_and_restore_old_card(library: LibraryDriver) -> None:
    paper = library.paper
    assert library.member("PUT", f"/bookmarks/{paper}").status_code == 200
    assert library.member("PUT", f"/bookmarks/{paper}").status_code == 200
    handle_feedback("ou_0", "interested", paper)
    saved = library.member("GET", "/bookmarks").json()
    assert saved["total"] == 1
    assert library.member("GET", "/bookmarks?q=missing").json()["total"] == 0
    assert library.member("GET", "/bookmarks?q=camera&page_size=1").json()["total"] == 1
    assert library.member("DELETE", f"/bookmarks/{paper}").status_code == 204
    assert library.member("DELETE", f"/bookmarks/{paper}").status_code == 204
    assert library.member("GET", "/bookmarks").json()["total"] == 0
    recs = library.member("GET", "/recommendations").json()["items"]
    assert len(recs) == 2
    assert all("read_later" not in row["feedback_actions"] for row in recs)
    assert all("interested" in row["feedback_actions"] for row in recs)
    assert handle_feedback("ou_0", "read_later", paper)["duplicate"] is True
    assert library.member("GET", "/bookmarks").json()["total"] == 1
    with library.factory() as session:
        assert session.scalar(select(func.count()).select_from(MemberFeedback)) == 2


def test_bookmarks_and_history_are_person_scoped(library: LibraryDriver) -> None:
    handle_feedback("ou_0", "read_later", library.paper)
    assert library.member("GET", "/bookmarks", person=1).json()["total"] == 0
    assert library.member("GET", "/feedback-history", person=1).json()["total"] == 0
    assert library.member("PUT", f"/bookmarks/{library.paper}", person=1).status_code == 404
    assert library.member("DELETE", f"/bookmarks/{library.paper}", person=1).status_code == 204
    assert library.member("GET", "/bookmarks").json()["total"] == 1
    assert library.client.get("/api/member/bookmarks").status_code == 401
    assert library.client.get("/api/admin/profile-checks").status_code == 401
    assert library.member("GET", "/bookmarks?page=0").status_code == 422


def test_concurrent_card_saves_are_unique(library: LibraryDriver) -> None:
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(
            pool.map(lambda _: handle_feedback("ou_0", "read_later", library.paper), range(5))
        )
    assert all(result["ok"] for result in results)
    with library.factory() as session:
        assert session.scalar(select(func.count()).select_from(MemberBookmark)) == 1
        assert session.scalar(select(func.count()).select_from(MemberFeedback)) == 1


def test_feedback_explanations_follow_real_events(library: LibraryDriver) -> None:
    for action in ["interested", "not_relevant", "read_later", "deep_dive"]:
        handle_feedback("ou_0", action, library.paper)
    before = library.member("GET", "/feedback-history").json()
    assert {row["action"]: row["state"] for row in before["items"]}["interested"] == "pending"
    with library.factory() as session:
        record_feedback_event(
            session, library.profiles[0], library.paper, "interested", ["事件相机"]
        )
        record_feedback_event(session, library.profiles[0], library.paper, "not_relevant", [])
        old = session.scalar(select(MemberFeedback).where(MemberFeedback.action == "deep_dive"))
        old.created_at = datetime.now(UTC) - timedelta(days=100)
        session.commit()
    result = library.member("GET", "/feedback-history").json()
    by_action = {row["action"]: row for row in result["items"]}
    assert by_action["interested"]["state"] == "applied"
    assert by_action["interested"]["topics"] == ["事件相机"]
    assert by_action["interested"]["weight_delta"] == result["policy"]["interested"]
    assert by_action["not_relevant"]["state"] == "no_topics"
    assert by_action["deep_dive"]["state"] == "expired"
    library.member("DELETE", f"/bookmarks/{library.paper}")
    result = library.member("GET", "/feedback-history").json()
    assert (
        next(row for row in result["items"] if row["action"] == "read_later")["state"] == "removed"
    )


def test_check_filters_and_review_snapshots(library: LibraryDriver) -> None:
    result = library.admin("GET").json()
    assert result["total"] == 3
    assert library.admin("GET", "?issue=unconfirmed").json()["total"] == 2
    assert library.admin("GET", "?q=student_1").json()["total"] == 1
    assert len(library.admin("GET", "?page_size=1").json()["items"]) == 1
    assert library.admin("GET", "?issue=invalid").status_code == 422
    item = next(row for row in result["items"] if row["kind"] == "direction")
    assert {"owner_unavailable", "empty_materials", "profile_pending"} == set(item["issues"])
    path = f"/direction/{library.direction}/reviews"
    assert (
        library.admin(
            "POST",
            path,
            json={"fingerprint": item["fingerprint"], "note": "已核对，等待负责人补充"},
        ).status_code
        == 200
    )
    assert library.admin("GET", "?review_state=reviewed").json()["total"] == 1
    with library.factory() as session:
        assert session.scalar(select(func.count()).select_from(AdminAuditLog)) == 1
        direction = session.get(LabDirection, library.direction)
        direction.description = "更新后的方向"
        direction.updated_at = datetime.now(UTC)
        session.commit()
    assert (
        library.admin(
            "POST", path, json={"fingerprint": item["fingerprint"], "note": "旧快照"}
        ).status_code
        == 409
    )
    assert library.admin("GET", "?review_state=reviewed").json()["total"] == 0


def test_confirmed_directions_and_removed_materials(library: LibraryDriver) -> None:
    with library.factory() as session:
        personal = ResearchDirection(owner_account_id=library.accounts[0])
        session.add(personal)
        session.flush()
        version = ResearchDirectionVersion(
            direction_id=personal.id,
            version_no=1,
            relation_type="primary",
            confirmed_at=datetime.now(UTC),
        )
        session.add(version)
        session.flush()
        personal.active_version_id = version.id
        owner = session.get(MemberAccount, library.accounts[1])
        owner.enabled = False
        direction = session.get(LabDirection, library.direction)
        direction.owner_account_id = owner.id
        session.add_all(
            [
                LabDirectionMaterial(
                    direction_id=direction.id,
                    kind="paper",
                    title="failed",
                    source_kind="manual",
                    dedupe_key="failed",
                    processing_status="failed",
                ),
                LabDirectionMaterial(
                    direction_id=direction.id,
                    kind="paper",
                    title="removed",
                    source_kind="manual",
                    dedupe_key="removed",
                    processing_status="ready",
                    removed_at=datetime.now(UTC),
                ),
            ]
        )
        session.commit()
    result = library.admin("GET").json()
    assert result["total"] == 1
    item = result["items"][0]
    assert "owner_unavailable" in item["issues"] and "failed_materials" in item["issues"]
    assert item["details"]["material_count"] == 1
    assert item["details"]["ready_count"] == 0


def test_feature_switches_scope_checks(library: LibraryDriver) -> None:
    with library.factory() as session:
        assert check_snapshot(session, Settings(_env_file=None)) == []


def test_member_check_refreshes_after_draft_change(library: LibraryDriver) -> None:
    item = library.admin("GET", "?q=student_0").json()["items"][0]
    path = f"/member/{library.accounts[0]}/reviews"
    assert (
        library.admin(
            "POST",
            path,
            json={
                "fingerprint": item["fingerprint"],
                "note": "等待本人完善方向",
            },
        ).status_code
        == 200
    )
    with library.factory() as session:
        session.add(ResearchDirection(owner_account_id=library.accounts[0]))
        session.commit()
    updated = library.admin("GET", "?q=student_0").json()["items"][0]
    assert updated["review_state"] == "needs_review"
    assert updated["details"]["direction_count"] == 1
    assert updated["fingerprint"] != item["fingerprint"]
