import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.db.models import (
    MemberAccount,
    MemberProfile,
    Paper,
    PaperComment,
    ProfileEvent,
)
from app.db.session import get_db
from app.main import app
from app.schemas.llm import CommentAnalysis
from app.workers import tasks as tasks_module
from app.workers.tasks import process_comment
from tests.test_admin_member_accounts import admin_headers
from tests.test_member_auth import FakeResult, FakeSession, make_account
from tests.test_member_portal import (
    CSRF,
    make_paper,
    make_profile,
    make_recommendation,
    portal_session,
    run_request,
)


def make_comment(**overrides: Any) -> PaperComment:
    defaults: dict[str, Any] = {
        "id": 7,
        "member_profile_id": 11,
        "chat_id": "chat_a",
        "paper_id": 101,
        "content": "这个方法可以迁移到事件相机",
        "analysis_status": "pending",
    }
    defaults.update(overrides)
    return PaperComment(**defaults)


# ---------------------------------------------------------------------------
# POST /api/member/comments
# ---------------------------------------------------------------------------


def test_submit_comment_requires_own_recommendation() -> None:
    session = portal_session(scalar_results=[make_profile(11, "chat_a"), None])
    with patch("app.api.routes.member_portal.enqueue_process_comment") as enqueue:
        response = run_request(
            session,
            "POST",
            "/api/member/comments",
            json_body={"paper_id": 999, "content": "很有启发"},
            headers=CSRF,
        )
    assert response.status_code == 404
    enqueue.assert_not_called()


def test_submit_comment_rejects_blank_and_overlong_content() -> None:
    session = portal_session()
    blank = run_request(
        session,
        "POST",
        "/api/member/comments",
        json_body={"paper_id": 101, "content": "   "},
        headers=CSRF,
    )
    assert blank.status_code == 422
    overlong = run_request(
        session,
        "POST",
        "/api/member/comments",
        json_body={"paper_id": 101, "content": "字" * 1001},
        headers=CSRF,
    )
    assert overlong.status_code == 422


def test_submit_comment_rejects_duplicate_content() -> None:
    rec = make_recommendation(1, 11, "chat_a", 101)
    session = portal_session(
        scalar_results=[make_profile(11, "chat_a"), rec, 5],
    )
    with patch("app.api.routes.member_portal.enqueue_process_comment") as enqueue:
        response = run_request(
            session,
            "POST",
            "/api/member/comments",
            json_body={"paper_id": 101, "content": "重复点评"},
            headers=CSRF,
        )
    assert response.status_code == 409
    enqueue.assert_not_called()


def test_submit_comment_stores_content_and_enqueues_analysis() -> None:
    rec = make_recommendation(1, 11, "chat_a", 101)
    session = portal_session(
        scalar_results=[make_profile(11, "chat_a"), rec, None],
    )
    with patch(
        "app.api.routes.member_portal.enqueue_process_comment", return_value="task-1"
    ) as enqueue:
        response = run_request(
            session,
            "POST",
            "/api/member/comments",
            json_body={"paper_id": 101, "content": "  方法很新颖，值得复现  "},
            headers=CSRF,
        )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert session.committed
    comment = session.added[0]
    assert isinstance(comment, PaperComment)
    # Attributed to the profile that received the paper, original text kept verbatim.
    assert comment.member_profile_id == 11
    assert comment.paper_id == 101
    assert comment.content == "方法很新颖，值得复现"
    enqueue.assert_called_once()


# ---------------------------------------------------------------------------
# GET /api/member/comments
# ---------------------------------------------------------------------------


class CapturingSession(FakeSession):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.executed: list[Any] = []

    def execute(self, statement: Any) -> FakeResult:
        self.executed.append(statement)
        return super().execute(statement)


def test_list_comments_scoped_to_requester_chats() -> None:
    commenter = make_profile(21, "chat_a", open_id="ou_other", name="小红")
    comment = make_comment(member_profile_id=21, sentiment="positive", analysis_status="done")
    session = CapturingSession(
        get_map={(MemberAccount, 1): make_account()},
        scalar_results=[make_profile(11, "chat_a")],
        scalars_results=[["chat_a"]],
        execute_results=[[(comment, commenter)], [("chat_a", "群A")]],
    )
    response = run_request(session, "GET", "/api/member/comments?paper_id=101")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["member_name"] == "小红"
    assert item["chat_name"] == "群A"
    assert item["content"] == "这个方法可以迁移到事件相机"
    assert item["sentiment"] == "positive"
    assert item["analysis_status"] == "done"
    # Group scope is enforced in SQL: only the requester's chats are queried.
    sql = str(session.executed[0].compile(compile_kwargs={"literal_binds": True}))
    assert "'chat_a'" in sql
    assert "paper_comments" in sql


def test_list_comments_empty_without_profiles() -> None:
    session = portal_session(scalar_results=[None])
    response = run_request(session, "GET", "/api/member/comments?paper_id=101")
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "paper_id": 101}


def test_list_comments_falls_back_to_sibling_profile_name() -> None:
    """Empty Feishu-synced name resolves via the person's other profile."""
    commenter = make_profile(21, "chat_a", open_id="ou_other", name="")
    comment = make_comment(member_profile_id=21)
    session = CapturingSession(
        get_map={(MemberAccount, 1): make_account()},
        scalar_results=[make_profile(11, "chat_a")],
        scalars_results=[["chat_a"]],
        execute_results=[
            [(comment, commenter)],
            [("chat_a", "群A")],
            [("ou_other", "小红")],  # sibling profile carries the name
        ],
    )
    response = run_request(session, "GET", "/api/member/comments?paper_id=101")
    assert response.status_code == 200
    assert response.json()["items"][0]["member_name"] == "小红"


# ---------------------------------------------------------------------------
# GET /api/member/comments/history
# ---------------------------------------------------------------------------


def test_comment_history_group_shared_scope() -> None:
    own = make_profile(11, "chat_a")
    other = make_profile(21, "chat_a", open_id="ou_other", name="小红")
    paper = make_paper(101, "Paper A")
    session = CapturingSession(
        get_map={(MemberAccount, 1): make_account()},
        scalar_results=[own, 2],
        scalars_results=[["chat_a", "chat_b"]],
        execute_results=[
            [
                (make_comment(id=7, member_profile_id=21), other, paper),
                (make_comment(id=8, member_profile_id=11), own, paper),
            ],
            [("chat_a", "群A"), ("chat_b", "群B")],
        ],
    )
    response = run_request(session, "GET", "/api/member/comments/history")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [item["id"] for item in body["items"]] == [7, 8]
    assert body["items"][0]["member_name"] == "小红"
    assert body["items"][0]["paper_title"] == "Paper A"
    # Both of the requester's chats are scoped into the SQL.
    sql = str(session.executed[0].compile(compile_kwargs={"literal_binds": True}))
    assert "'chat_a'" in sql and "'chat_b'" in sql


def test_comment_history_mine_only_restricts_to_own_profiles() -> None:
    own = make_profile(11, "chat_a")
    session = CapturingSession(
        get_map={(MemberAccount, 1): make_account()},
        scalar_results=[own, 1],
        scalars_results=[["chat_a", "chat_b"]],
        execute_results=[
            [(make_comment(id=9, member_profile_id=11), own, make_paper(102, "Paper B"))],
            [("chat_a", "群A"), ("chat_b", "群B")],
        ],
    )
    response = run_request(session, "GET", "/api/member/comments/history?mine_only=true")
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == 9
    sql = str(session.executed[0].compile(compile_kwargs={"literal_binds": True}))
    assert "member_profile_id IN (11)" in sql


def test_comment_history_rejects_foreign_chat() -> None:
    session = portal_session(
        scalar_results=[make_profile(11, "chat_a")],
        scalars_results=[["chat_a"]],
    )
    response = run_request(session, "GET", "/api/member/comments/history?chat_id=chat_z")
    assert response.status_code == 403


def test_comment_history_search_matches_content_or_title() -> None:
    session = CapturingSession(
        get_map={(MemberAccount, 1): make_account()},
        scalar_results=[make_profile(11, "chat_a"), 0],
        scalars_results=[["chat_a"]],
        execute_results=[[], [("chat_a", "群A")]],
    )
    response = run_request(session, "GET", "/api/member/comments/history?q=camera")
    assert response.status_code == 200
    sql = str(session.executed[0].compile(compile_kwargs={"literal_binds": True})).lower()
    assert "%camera%" in sql
    assert "lower(papers.title) like" in sql


# ---------------------------------------------------------------------------
# Admin: GET /api/admin/comments (+ /stats)
# ---------------------------------------------------------------------------


def run_admin_request(
    session: FakeSession, url: str, *, headers: dict[str, str] | None = None
) -> Any:
    async def request() -> Any:
        app.dependency_overrides[get_db] = lambda: session
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                return await client.get(
                    url, headers=admin_headers() if headers is None else headers
                )
        finally:
            app.dependency_overrides.pop(get_db, None)

    return asyncio.run(request())


def test_admin_comments_lists_all_groups_with_filters() -> None:
    profile = make_profile(21, "chat_a", open_id="ou_other", name="小红")
    comment = make_comment(
        id=7, member_profile_id=21, sentiment="positive", topics=["event camera"]
    )
    paper = make_paper(101, "Paper A")
    session = CapturingSession(
        scalar_results=[1],
        execute_results=[[(comment, profile, paper, "群A")]],
    )
    response = run_admin_request(
        session, "/api/admin/comments?sentiment=positive&chat_id=chat_a"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["member_name"] == "小红"
    assert item["member_open_id"] == "ou_other"
    assert item["chat_id"] == "chat_a"
    assert item["chat_name"] == "群A"
    assert item["paper_title"] == "Paper A"
    assert item["topics"] == ["event camera"]
    sql = str(session.executed[0].compile(compile_kwargs={"literal_binds": True}))
    assert "'chat_a'" in sql and "'positive'" in sql


def test_admin_comments_requires_auth() -> None:
    response = run_admin_request(FakeSession(), "/api/admin/comments", headers={})
    assert response.status_code == 401


def test_admin_comments_stats_groups_by_sentiment() -> None:
    session = FakeSession(
        scalar_results=[5],
        execute_results=[[("positive", 3), ("negative", 2), (None, 0)]],
    )
    response = run_admin_request(session, "/api/admin/comments/stats")
    assert response.status_code == 200
    assert response.json() == {
        "total": 5,
        "by_sentiment": {"positive": 3, "negative": 2},
    }


# ---------------------------------------------------------------------------
# process_comment Celery task
# ---------------------------------------------------------------------------


class TaskSession(FakeSession):
    """Context-manager session for ``with SessionLocal()`` blocks in tasks."""

    def __enter__(self) -> "TaskSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def scalars(self, statement: Any) -> FakeResult:
        # update_inferred_profile re-reads events, including the one just added.
        events = [obj for obj in self.added if isinstance(obj, ProfileEvent)]
        if events:
            return FakeResult(events)
        return super().scalars(statement)


def run_process_comment(
    monkeypatch: pytest.MonkeyPatch,
    comment: PaperComment,
    profile: MemberProfile,
) -> dict[str, Any]:
    """Patch SessionLocal for both task phases and run process_comment."""
    paper = make_paper(101, "Paper A")
    first = TaskSession(
        get_map={(PaperComment, comment.id): comment, (Paper, 101): paper},
        scalar_results=[None],  # PaperSummary lookup inside topics_for_paper
    )
    second = TaskSession(
        get_map={
            (PaperComment, comment.id): comment,
            (MemberProfile, profile.id): profile,
        }
    )
    sessions = [first, second]
    monkeypatch.setattr(tasks_module, "SessionLocal", lambda: sessions.pop(0))
    result = process_comment(comment.id)
    return {"result": result, "second": second}


def test_process_comment_llm_success_backfills_and_learns(monkeypatch: pytest.MonkeyPatch) -> None:
    comment = make_comment()
    profile = make_profile(11, "chat_a")
    analysis = CommentAnalysis(topics=["event camera", "transfer learning"], sentiment="positive")
    with patch("app.services.llm_service.LlmService") as llm_cls:
        llm_cls.return_value.analyze_comment.return_value = analysis
        outcome = run_process_comment(monkeypatch, comment, profile)

    assert outcome["result"]["analysis_status"] == "done"
    assert outcome["result"]["sentiment"] == "positive"
    assert comment.sentiment == "positive"
    assert comment.topics == ["event camera", "transfer learning"]
    assert comment.analysis_status == "done"

    events = [obj for obj in outcome["second"].added if isinstance(obj, ProfileEvent)]
    assert len(events) == 1
    assert events[0].event_type == "feedback_comment"
    assert events[0].payload["topics"] == ["event camera", "transfer learning"]
    assert events[0].payload["weight_delta"] == 0.4
    # Positive topics land in the inferred profile directions.
    inferred = profile.profile_data["inferred"]
    assert {item["name"] for item in inferred["directions"]} == {
        "event camera",
        "transfer learning",
    }
    assert inferred["negative_topics"] == []


def test_process_comment_negative_routes_to_negative_topics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comment = make_comment(content="这类综述灌水严重")
    profile = make_profile(11, "chat_a")
    analysis = CommentAnalysis(topics=["survey"], sentiment="negative")
    with patch("app.services.llm_service.LlmService") as llm_cls:
        llm_cls.return_value.analyze_comment.return_value = analysis
        outcome = run_process_comment(monkeypatch, comment, profile)

    assert outcome["result"]["sentiment"] == "negative"
    events = [obj for obj in outcome["second"].added if isinstance(obj, ProfileEvent)]
    assert events[0].event_type == "feedback_comment_negative"
    assert events[0].payload["weight_delta"] == 0.3
    inferred = profile.profile_data["inferred"]
    assert [item["name"] for item in inferred["negative_topics"]] == ["survey"]
    assert inferred["directions"] == []


def test_process_comment_neutral_archives_without_learning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comment = make_comment()
    profile = make_profile(11, "chat_a")
    analysis = CommentAnalysis(topics=[], sentiment="neutral")
    with patch("app.services.llm_service.LlmService") as llm_cls:
        llm_cls.return_value.analyze_comment.return_value = analysis
        outcome = run_process_comment(monkeypatch, comment, profile)

    assert outcome["result"]["analysis_status"] == "done"
    assert comment.sentiment == "neutral"
    events = [obj for obj in outcome["second"].added if isinstance(obj, ProfileEvent)]
    assert events == []


def test_process_comment_falls_back_when_llm_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comment = make_comment()
    profile = make_profile(11, "chat_a")

    class FailingLlm:
        def __init__(self) -> None:
            raise RuntimeError("llm down")

    with patch("app.services.llm_service.LlmService", FailingLlm):
        outcome = run_process_comment(monkeypatch, comment, profile)

    # Fallback keeps the comment useful: positive sentiment + paper topics.
    assert outcome["result"]["analysis_status"] == "fallback"
    assert comment.analysis_status == "fallback"
    assert comment.sentiment == "positive"
    assert comment.topics == ["cs.CV"]  # from make_paper categories
    events = [obj for obj in outcome["second"].added if isinstance(obj, ProfileEvent)]
    assert events[0].event_type == "feedback_comment"
    assert outcome["second"].committed


def test_process_comment_skips_already_analyzed(monkeypatch: pytest.MonkeyPatch) -> None:
    comment = make_comment(analysis_status="done")
    profile = make_profile(11, "chat_a")
    paper = make_paper(101, "Paper A")
    session = TaskSession(
        get_map={(PaperComment, 7): comment, (Paper, 101): paper, (MemberProfile, 11): profile}
    )
    monkeypatch.setattr(tasks_module, "SessionLocal", lambda: session)

    result = process_comment(7)

    assert result == {"ok": True, "skipped": True, "reason": "already_analyzed"}
