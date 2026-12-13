import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from app.db.models import (
    FeishuChat,
    MemberAccount,
    MemberChatSubscription,
    MemberNewsFeedPref,
    MemberProfile,
    MemberRecommendation,
    NewsFeed,
    NewsItem,
    NewsMatch,
    NewsPushLog,
    Paper,
    PaperSummary,
)
from app.db.session import get_db
from app.main import app
from tests.test_member_auth import FakeSession, make_account, member_token

CSRF = {"X-CSRF-Token": "csrf-token"}


def member_cookies() -> dict[str, str]:
    return {"rr_member_session": member_token(), "rr_member_csrf": "csrf-token"}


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
                cookies=member_cookies(),
            ) as client:
                return await client.request(method, url, json=json_body, headers=headers or {})
        finally:
            app.dependency_overrides.pop(get_db, None)

    return asyncio.run(request())


def make_profile(profile_id: int, chat_id: str, **overrides: Any) -> MemberProfile:
    defaults: dict[str, Any] = {
        "id": profile_id,
        "primary_chat_id": chat_id,
        "open_id": "ou_student",
        "name": "小明",
        "research_direction": "事件相机",
        "keywords": ["event camera"],
        "negative_keywords": [],
        "profile_data": {},
        "enabled": True,
    }
    defaults.update(overrides)
    return MemberProfile(**defaults)


def make_recommendation(
    rec_id: int, profile_id: int, chat_id: str, paper_id: int, **overrides: Any
) -> MemberRecommendation:
    defaults: dict[str, Any] = {
        "id": rec_id,
        "chat_id": chat_id,
        "member_profile_id": profile_id,
        "paper_id": paper_id,
        "score": 88,
        "reason": "高度相关",
        "rank": 1,
        "channel": "digest",
        "status": "pushed",
        "recommended_at": datetime(2026, 7, 20, tzinfo=UTC),
        "pushed_at": datetime(2026, 7, 20, 14, tzinfo=UTC),
    }
    defaults.update(overrides)
    return MemberRecommendation(**defaults)


def make_paper(paper_id: int, title: str) -> Paper:
    return Paper(
        id=paper_id,
        source="arxiv",
        external_id=str(paper_id),
        title=title,
        abstract="abstract",
        authors=["Alice"],
        url=f"https://arxiv.org/abs/{paper_id}",
        categories=["cs.CV"],
        published_at=datetime(2026, 7, 19, tzinfo=UTC),
        raw={},
    )


def make_chat(chat_id: str, chat_name: str) -> FeishuChat:
    return FeishuChat(chat_id=chat_id, chat_name=chat_name, enabled=True)


def make_subscription(
    subscription_id: int, profile_id: int, chat_id: str, enabled: bool = True
) -> MemberChatSubscription:
    return MemberChatSubscription(
        id=subscription_id,
        member_profile_id=profile_id,
        chat_id=chat_id,
        enabled=enabled,
    )


def portal_session(**kwargs: Any) -> FakeSession:
    get_map = kwargs.pop("get_map", {})
    get_map.setdefault((MemberAccount, 1), make_account())
    return FakeSession(get_map=get_map, **kwargs)


def test_recommendations_aggregate_across_chats() -> None:
    profile = make_profile(11, "chat_a")
    summary = PaperSummary(
        paper_id=101, summary_zh="中文摘要", contributions=["核心贡献"], model="fixture"
    )
    rows = [
        (make_recommendation(1, 11, "chat_a", 101), make_paper(101, "Paper A"), summary, "群A"),
        (
            make_recommendation(2, 11, "chat_b", 102, status="selected", pushed_at=None),
            make_paper(102, "Paper B"),
            None,
            "群B",
        ),
    ]
    session = portal_session(
        scalar_results=[profile],
        scalars_results=[["chat_a", "chat_b"]],
        execute_results=[[(2, 0, 0, 0)], rows, [(101, "interested")], [(101, 2)]],
    )
    response = run_request(session, "GET", "/api/member/recommendations")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["facets"] == {"all": 2, "must_read": 0, "visual": 0, "downgraded": 0}
    assert [item["chat_name"] for item in body["items"]] == ["群A", "群B"]
    assert body["items"][0]["feedback_actions"] == ["interested"]
    # Group-shared comment counts surface per paper.
    assert body["items"][0]["comment_count"] == 2
    assert body["items"][1]["comment_count"] == 0
    assert body["items"][0]["paper"]["summary_zh"] == "中文摘要"
    assert body["items"][0]["paper"]["contributions"] == ["核心贡献"]
    # Selected-but-not-pushed recommendations stay visible with their status.
    assert body["items"][1]["status"] == "selected"
    assert body["items"][1]["pushed_at"] is None


def test_recommendations_empty_without_profiles() -> None:
    session = portal_session(scalar_results=[None])
    response = run_request(session, "GET", "/api/member/recommendations")
    assert response.status_code == 200
    assert response.json() == {
        "items": [], "total": 0, "page": 1, "page_size": 20,
        "facets": {"all": 0, "must_read": 0, "visual": 0, "downgraded": 0},
        "collection_facets": {"all": 0, "interested": 0, "archived": 0},
        "window_fallback": False,
        "window_date": None,
    }


def test_overview_reports_stats_and_interests() -> None:
    profile = make_profile(
        11,
        "chat_a",
        profile_data={
            "explicit": {"directions": [], "negative_topics": []},
            "inferred": {
                "directions": [{"topic": "4D 重建", "weight": 2.0}],
                "negative_topics": [],
            },
            "temporary": {"directions": [{"topic": "扩散模型"}]},
        },
    )
    session = portal_session(
        scalar_results=[profile, 2],
        scalars_results=[
            [make_chat("chat_a", "群A")],
            [make_subscription(1, 11, "chat_a")],
        ],
        execute_results=[
            [("chat_a", "群A")],  # chat names
            [("digest", "pushed", "chat_a", 3), ("realtime", "selected", "chat_a", 1)],
            [("interested", 2)],
        ],
    )
    response = run_request(session, "GET", "/api/member/overview")
    assert response.status_code == 200
    body = response.json()
    assert body["stats"]["total_recommendations"] == 4
    assert body["stats"]["pushed"] == 3
    assert body["stats"]["by_channel"] == {"digest": 3, "realtime": 1}
    assert body["stats"]["feedback_counts"] == {"interested": 2}
    assert body["stats"]["feedback_rate"] == round(2 / 3, 4)
    assert body["stats"]["news_pushed"] == 0
    assert body["interests"][0]["inferred_topics"] == ["4D 重建"]
    assert body["interests"][0]["temporary_topics"] == ["扩散模型"]


def test_feedback_requires_own_recommendation() -> None:
    session = portal_session(scalar_results=[make_profile(11, "chat_a"), None])
    with patch("app.api.routes.member_portal.handle_feedback") as handler:
        response = run_request(
            session,
            "POST",
            "/api/member/feedback",
            json_body={"paper_id": 999, "action": "interested"},
            headers=CSRF,
        )
    assert response.status_code == 404
    handler.assert_not_called()


def test_feedback_delegates_to_shared_handler() -> None:
    session = portal_session(scalar_results=[make_profile(11, "chat_a"), 1])
    with patch(
        "app.api.routes.member_portal.handle_feedback",
        return_value={"ok": True, "duplicate": False},
    ) as handler:
        response = run_request(
            session,
            "POST",
            "/api/member/feedback",
            json_body={"paper_id": 101, "action": "interested"},
            headers=CSRF,
        )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "duplicate": False}
    handler.assert_called_once_with("ou_student", "interested", 101, session=session)


def test_feedback_rejects_unknown_action() -> None:
    session = portal_session()
    response = run_request(
        session,
        "POST",
        "/api/member/feedback",
        json_body={"paper_id": 101, "action": "shrug"},
        headers=CSRF,
    )
    assert response.status_code == 422


def test_update_profile_rejects_foreign_profile() -> None:
    foreign = make_profile(7, "chat_x", open_id="ou_other")
    session = portal_session(get_map={(MemberProfile, 7): foreign})
    response = run_request(
        session,
        "PUT",
        "/api/member/profiles/7",
        json_body={"keywords": ["nerf"]},
        headers=CSRF,
    )
    assert response.status_code == 403


def test_update_profile_applies_changes_immediately() -> None:
    profile = make_profile(11, "chat_a")
    session = portal_session(get_map={(MemberProfile, 11): profile})
    response = run_request(
        session,
        "PUT",
        "/api/member/profiles/11",
        json_body={
            "research_direction": "  事件相机 4D 重建 ",
            "keywords": [" event camera ", "event camera", "4D"],
            "negative_keywords": ["survey"],
        },
        headers=CSRF,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["research_direction"] == "事件相机 4D 重建"
    assert body["keywords"] == ["event camera", "4D"]
    assert body["negative_keywords"] == ["survey"]
    # Explicit profile layer is re-synced so learning uses the new inputs.
    explicit = profile.profile_data["explicit"]
    assert explicit["directions"]
    assert session.committed


def test_news_feeds_inherit_official_defaults() -> None:
    feed = NewsFeed(
        id=1,
        name="HF",
        url="https://hf.example/rss",
        homepage=None,
        source_kind="official_rss",
        enabled=True,
    )
    session = portal_session(scalars_results=[[], [feed]])
    response = run_request(session, "GET", "/api/member/news-feeds")
    assert response.status_code == 200
    body = response.json()
    assert body["customized"] is False
    assert body["items"][0]["id"] == 1
    assert body["items"][0]["enabled"] is True
    assert body["items"][0]["is_default"] is True


def test_news_feeds_customized_keeps_disabled_official() -> None:
    feed = NewsFeed(
        id=1,
        name="HF",
        url="https://hf.example/rss",
        homepage=None,
        source_kind="official_rss",
        enabled=True,
    )
    pref_row = MemberNewsFeedPref(id=1, open_id="ou_student", feed_id=1, enabled=False)
    session = portal_session(scalars_results=[[pref_row], [feed]])
    response = run_request(session, "GET", "/api/member/news-feeds")
    assert response.status_code == 200
    body = response.json()
    assert body["customized"] is True
    assert body["items"][0]["enabled"] is False


def test_news_list_empty_without_profiles() -> None:
    session = portal_session(scalars_results=[[]])
    response = run_request(session, "GET", "/api/member/news")
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "page": 1, "page_size": 20}


def test_news_list_isolates_other_chats() -> None:
    session = portal_session(scalars_results=[[make_profile(11, "chat_a")]])
    response = run_request(session, "GET", "/api/member/news?chat_id=chat_b")
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 0


def test_news_list_returns_own_pushed_item() -> None:
    log = NewsPushLog(
        id=3,
        chat_id="chat_a",
        news_item_id=9,
        status="success",
        pushed_to_open_ids=["ou_student"],
        pushed_at=datetime(2026, 9, 7, 10, tzinfo=UTC),
    )
    item = NewsItem(
        id=9,
        feed_id=1,
        external_id="e9",
        title="Open transformer weights",
        summary="release",
        summary_zh="开放权重",
        url="https://example.com/n/9",
        author="Editor",
        published_at=datetime(2026, 9, 7, 8, tzinfo=UTC),
        raw={},
    )
    feed = NewsFeed(
        id=1,
        name="HF",
        url="https://hf.example/rss",
        homepage=None,
        source_kind="official_rss",
        enabled=True,
    )
    match = NewsMatch(
        id=1,
        news_item_id=9,
        member_profile_id=11,
        score=88,
        reason="与研究方向相关",
        matched_keywords=["transformer"],
    )
    session = portal_session(
        scalar_results=[make_profile(11, "chat_a"), 1],
        scalars_results=[["chat_a"], [match], [], [feed]],
        execute_results=[[(log, item, feed, "群A")]],
    )
    response = run_request(session, "GET", "/api/member/news?q=transformer")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["news"]["title"] == "Open transformer weights"
    assert body["items"][0]["chat_name"] == "群A"
    assert body["items"][0]["score"] == 88
    assert body["items"][0]["reason"] == "与研究方向相关"


def test_update_news_feeds_rejects_foreign_private_feed_with_400() -> None:
    foreign_private = NewsFeed(
        id=42,
        name="Other Private Feed",
        url="https://other.example/private.xml",
        homepage=None,
        source_kind="member_rss",
        visibility="private",
        owner_open_id="ou_other",
        enabled=True,
    )
    session = portal_session(scalars_results=[[foreign_private]])
    response = run_request(
        session,
        "PUT",
        "/api/member/news-feeds",
        json_body={"feeds": [{"feed_id": 42, "enabled": True}]},
        headers=CSRF,
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "资讯源不存在"
    assert not session.committed
