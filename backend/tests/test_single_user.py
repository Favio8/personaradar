from datetime import UTC, datetime, time, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.core.config import get_settings
from app.db.models import (
    FeishuChat,
    JobRun,
    MemberAccount,
    MemberProfile,
    MemberRecommendation,
    NewsFeed,
    NewsItem,
    NewsPushLog,
    ProfileEvent,
    PushLog,
)
from app.db.session import get_db
from app.schemas.llm import MatchAssessment, NewsAnalysis
from app.services.jobs import create_job
from app.services.news_pipeline import NewsPipelineService, news_content_date
from app.services.pipeline import PipelineService
from app.services.radar_scan import execute_scan
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR, delivery_chats
from app.workers import tasks
from tests.test_pipeline_integration import FakeArxivRssService, FakeArxivService, FakeLlmService


@pytest.mark.integration
def test_scan_reuses_active_request_and_reports_partial_result(
    aihot_db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setenv("SINGLE_USER_MODE", "true")
        patch.setenv("LLM_PROVIDER", "openai")
        patch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:8001/v1")
        patch.setenv("OPENAI_MODEL", "test")
        patch.setenv("OPENAI_API_KEY", "test")
        get_settings.cache_clear()
        try:
            patch.setattr(main, "SessionLocal", aihot_db)
            queued = Mock()
            patch.setattr("app.api.routes.radar.run_workspace_scan.apply_async", queued)
            patch.setattr(
                "app.services.radar_scan._scan_papers",
                Mock(side_effect=RuntimeError("source down")),
            )
            patch.setattr(
                "app.services.radar_scan._scan_news",
                Mock(return_value={"status": "completed", "published": 1}),
            )
            app = main.create_app()

            def db_dependency():
                with aihot_db() as session:
                    yield session

            app.dependency_overrides[get_db] = db_dependency
            with TestClient(app) as client:
                first = client.post("/api/member/radar/run-now")
                assert first.status_code == 202, first.text
                scan_id = first.json()["id"]
                with aihot_db.begin() as session:
                    job = session.get(JobRun, scan_id)
                    assert job is not None
                    job.created_at = datetime.now(UTC) - timedelta(seconds=60)
                second = client.post("/api/member/radar/run-now").json()
                assert second["id"] == scan_id
                assert second["status"] == "waiting_for_worker"
                queued.assert_called_once()
                with aihot_db() as session:
                    execute_scan(session, get_settings(), scan_id)
                result = client.get(f"/api/member/radar/scans/{scan_id}").json()
                assert result["status"] == "partial"
                assert result["phases"]["papers"]["status"] == "failed"
                assert result["phases"]["news"]["published"] == 1
        finally:
            get_settings.cache_clear()


@pytest.mark.integration
def test_local_workspace_delivers_and_learns_without_feishu(
    aihot_db: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aihot_db.configure(autoflush=False)
    with monkeypatch.context() as patch:
        patch.setenv("SINGLE_USER_MODE", "true")
        patch.setenv("FEISHU_APP_ID", "")
        patch.setenv("FEISHU_APP_SECRET", "")
        get_settings.cache_clear()
        try:
            _exercise_workspace(aihot_db, patch)
        finally:
            get_settings.cache_clear()


def _exercise_workspace(
    db: sessionmaker[Session],
    patch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    patch.setattr(main, "SessionLocal", db)
    patch.setattr("app.services.feedback.SessionLocal", db)
    patch.setattr(tasks, "SessionLocal", db)
    patch.setattr(tasks, "enqueue_process_feedback", tasks.process_feedback)
    patch.setattr("app.api.routes.research_updates.dispatch_research_job", Mock())
    feishu = Mock(side_effect=AssertionError("scoped delivery attempted to use Feishu"))
    patch.setattr("app.services.news_pipeline.FeishuService", feishu)
    patch.setattr("app.services.pipeline.FeishuService", feishu)

    app = main.create_app()

    def db_dependency():
        with db() as session:
            yield session

    app.dependency_overrides[get_db] = db_dependency
    with TestClient(app) as client:
        assert client.get("/api/workspace").json()["single_user_mode"] is True
        identity = client.get("/api/member/auth/me").json()
        assert identity["open_id"] == LOCAL_SCHOLAR
        assert client.get("/api/admin/auth/me").status_code == 404
        paths = client.get("/openapi.json").json()["paths"]
        assert "/api/member/radar/run-now" in paths
        assert not any(path.startswith(("/api/admin/", "/api/agent/")) for path in paths)
        assert not any("lab-direction" in path or "/support" in path for path in paths)
        assert "/api/member/auth/login" not in paths
        assert "/api/member/topics/{report_id}/send" not in paths
        with db() as session:
            profile = session.scalars(select(MemberProfile)).one()
            member_id = profile.id
            assert set(profile.profile_data) == {"explicit", "inferred", "temporary"}
            assert "Multimodal Reasoning" in profile.keywords
            session.add(FeishuChat(chat_id="other_group"))
            session.commit()
            assert [chat.chat_id for chat in delivery_chats(session, settings)] == [LOCAL_CHAT]
            assert [
                chat.chat_id
                for chat in delivery_chats(
                    session, settings.model_copy(update={"single_user_mode": False})
                )
            ] == ["other_group"]

            llm = Mock(wraps=FakeLlmService())
            llm.analyze_news = Mock(
                return_value=NewsAnalysis(
                    summary_zh="一项支持工具调用的新模型。",
                    matches=[
                        MatchAssessment(member_profile_id=member_id, score=95, reason="智能体")
                    ],
                )
            )
            paper_service = PipelineService(
                session,
                settings=settings,
                arxiv_service=Mock(wraps=FakeArxivService()),
                arxiv_rss_service=Mock(wraps=FakeArxivRssService()),
                llm_service=llm,
            )
            paper_service._sources = {}
            job = create_job(session, "daily_digest", LOCAL_CHAT)
            session.commit()
            paper_ids = paper_service.discover_personalized(job)
            assert len(paper_ids) == 1
            paper_id = paper_ids[0]
            paper_service.analyze_personalized_paper(job, paper_id)
            paper_service.finalize_personalized(job)
            paper_service.push(job)
            paper_service.push(job)
            recommendation = session.scalars(select(MemberRecommendation)).one()
            assert recommendation.status == "pushed"
            assert session.scalars(select(PushLog)).one().message_id is None

            zone = ZoneInfo(settings.schedule_timezone)
            yesterday = news_content_date(datetime.now(zone).date())
            feed = NewsFeed(name="测试资讯", url="https://example.org/feed")
            session.add(feed)
            session.flush()
            session.add(
                NewsItem(
                    feed_id=feed.id,
                    external_id="local-news",
                    title="LLM Agents release",
                    summary="New model tool-calling capabilities.",
                    url="https://example.org/news",
                    published_at=datetime.combine(yesterday, time(12), tzinfo=zone).astimezone(UTC),
                )
            )
            news_job = create_job(session, "news_digest", LOCAL_CHAT, digest_date=yesterday)
            session.commit()
            news_service = NewsPipelineService(session, settings=settings, llm=llm)
            news_service.run(news_job)
            assert session.scalars(select(NewsPushLog)).one().pushed_to_open_ids == [LOCAL_SCHOLAR]

        assert client.get("/api/member/recommendations").json()["total"] == 1
        assert client.get("/api/member/news").json()["total"] == 1
        for action in ("interested", "not_relevant"):
            feedback = client.post(
                "/api/member/feedback", json={"paper_id": paper_id, "action": action}
            )
            assert feedback.status_code == 200, feedback.text
        history = client.get("/api/member/radar/profile-events").json()
        assert {event["type"] for event in history["events"]} == {
            "feedback_interested",
            "feedback_not_relevant",
        }
        search = {"keywords": ["Tool Use"], "request_key": "search-test-key"}
        assert client.post("/api/member/paper-searches", json=search).status_code == 202
        assert client.post("/api/member/paper-searches", json=search).status_code == 202

    with TestClient(app), db() as session:
        assert session.scalars(select(MemberAccount)).one().open_id == LOCAL_SCHOLAR
        updated = session.scalars(select(MemberProfile)).one()
        assert updated.id == member_id
        assert "Tool Use" in str(updated.profile_data["temporary"])
        assert {event.event_type for event in session.scalars(select(ProfileEvent))} == {
            "search",
            "feedback_interested",
            "feedback_not_relevant",
        }
        assert list(session.scalars(select(ProfileEvent.event_type))).count("search") == 1
    feishu.assert_not_called()
