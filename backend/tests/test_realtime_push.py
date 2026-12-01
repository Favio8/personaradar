"""Unit tests for continuous ingest + daytime realtime push (phase 4)."""

from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from app.core.config import Settings
from app.db.models import FeishuChat, JobRun, JobStatus, MemberProfile, PaperMatch
from app.services.cards import DigestItem, RecommendedMember, build_realtime_card
from app.services.night_queue import is_night, realtime_enabled_for_chat
from app.services.pipeline import PipelineService
from app.services.recommendations import (
    CHANNEL_DIGEST,
    CHANNEL_REALTIME,
    local_day_bounds,
    select_member_matches,
)
from app.workers.celery_app import celery_app


def test_settings_phase4_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.ingest_enabled is True
    assert settings.ingest_interval_minutes == 60
    assert settings.ingest_max_candidates == 40
    assert settings.ingest_max_analyze == 8
    assert settings.realtime_push_enabled is True
    assert settings.realtime_push_threshold == 80
    assert settings.realtime_max_per_member_per_day == 2


def test_beat_registers_continuous_ingest() -> None:
    assert "dispatch-continuous-ingest" in celery_app.conf.beat_schedule
    entry = celery_app.conf.beat_schedule["dispatch-continuous-ingest"]
    assert entry["task"] == "research_radar.dispatch_continuous_ingest"


def test_local_day_bounds_shanghai() -> None:
    start, end = local_day_bounds(date(2026, 7, 21), "Asia/Shanghai")
    assert start.astimezone(ZoneInfo("Asia/Shanghai")).hour == 0
    assert (end - start).total_seconds() == 24 * 3600


def test_realtime_card_is_short_alert() -> None:
    card = build_realtime_card(
        DigestItem(
            paper_id=42,
            title="Event Camera 4D Reconstruction",
            url="https://arxiv.org/abs/2601.00001",
            summary_zh="事件相机四维重建方法。",
            members=[
                RecommendedMember(
                    open_id="ou_alpha",
                    score=92,
                    reason="与 Event Camera 3D/4D Reconstruction 高度相关",
                )
            ],
        )
    )
    serialized = str(card)
    assert "高相关即时" in serialized
    assert '<at id="ou_alpha"></at>' in serialized
    assert "92%" in serialized
    assert "感兴趣" in serialized
    assert card["header"]["template"] == "orange"


def test_night_blocks_daytime_window() -> None:
    chat = FeishuChat(
        chat_id="oc_rt",
        timezone="Asia/Shanghai",
        push_config={
            "night_silence": {"enabled": True, "start": "22:00", "end": "08:00"},
            "min_interval_minutes": 5,
        },
    )
    night = datetime(2026, 7, 21, 23, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    day = datetime(2026, 7, 21, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert is_night(chat, now=night) is True
    assert is_night(chat, now=day) is False


def test_digest_selection_skips_already_pushed_including_realtime() -> None:
    """R4.2: papers already pushed (realtime channel) do not re-enter member slots."""
    matches = [
        PaperMatch(
            paper_id=1,
            member_profile_id=1,
            score=95,
            reason="high",
            matched_keywords=[],
            match_type="precise",
        ),
        PaperMatch(
            paper_id=2,
            member_profile_id=1,
            score=88,
            reason="ok",
            matched_keywords=[],
            match_type="precise",
        ),
    ]
    selected = select_member_matches(matches, pushed_paper_ids={1}, limit=3)
    assert [m.paper_id for m in selected] == [2]


def test_channel_constants() -> None:
    assert CHANNEL_DIGEST == "digest"
    assert CHANNEL_REALTIME == "realtime"


def test_continuous_ingest_job_kind_is_distinct() -> None:
    job = JobRun(kind="continuous_ingest", status=JobStatus.PENDING.value, result={})
    assert job.kind == "continuous_ingest"
    assert job.kind != "daily_digest"


def test_member_profile_enabled_flag_exists() -> None:
    profile = MemberProfile(
        primary_chat_id="oc",
        open_id="ou_x",
        research_direction="event camera",
        enabled=True,
    )
    assert profile.enabled is True


def _pipeline_with_mocks(settings: Settings, session: MagicMock) -> PipelineService:
    with patch("app.core.redis.get_redis", side_effect=RuntimeError("no redis")):
        return PipelineService(
            session,
            settings=settings,
            arxiv_service=MagicMock(),
            arxiv_rss_service=MagicMock(),
            llm_service=MagicMock(),
            feishu_service=MagicMock(),
        )


def test_route_realtime_disabled() -> None:
    settings = Settings(_env_file=None, realtime_push_enabled=False)
    session = MagicMock()
    service = _pipeline_with_mocks(settings, session)
    job = JobRun(kind="continuous_ingest", chat_id="oc_rt", result={})
    result = service.route_realtime(job, paper_ids=[1])
    assert result["status"] == "disabled"
    assert result["pushed"] == 0


def test_route_realtime_night_skip() -> None:
    settings = Settings(_env_file=None, realtime_push_enabled=True)
    session = MagicMock()
    chat = FeishuChat(
        chat_id="oc_rt",
        timezone="Asia/Shanghai",
        push_config={
            "night_silence": {"enabled": True, "start": "00:00", "end": "23:59"},
        },
    )
    session.scalar.return_value = chat
    service = _pipeline_with_mocks(settings, session)
    job = JobRun(kind="continuous_ingest", chat_id="oc_rt", result={})
    result = service.route_realtime(job, paper_ids=[1, 2])
    assert result["status"] == "night_skip"
    assert result["pushed"] == 0


def test_realtime_enabled_for_chat_defaults_true() -> None:
    chat = FeishuChat(
        chat_id="oc_rt",
        timezone="Asia/Shanghai",
        push_config={"night_silence": {"enabled": True, "start": "22:00", "end": "08:00"}},
    )
    assert realtime_enabled_for_chat(chat) is True
    chat.push_config = {"realtime_enabled": True}
    assert realtime_enabled_for_chat(chat) is True
    chat.push_config = {"realtime_enabled": False}
    assert realtime_enabled_for_chat(chat) is False
    chat.push_config = None
    assert realtime_enabled_for_chat(chat) is True


def test_route_realtime_chat_disabled() -> None:
    settings = Settings(_env_file=None, realtime_push_enabled=True)
    session = MagicMock()
    chat = FeishuChat(
        chat_id="oc_rt",
        timezone="Asia/Shanghai",
        push_config={"realtime_enabled": False},
    )
    session.scalar.return_value = chat
    service = _pipeline_with_mocks(settings, session)
    job = JobRun(kind="continuous_ingest", chat_id="oc_rt", result={})
    result = service.route_realtime(job, paper_ids=[1])
    assert result["status"] == "chat_disabled"
    assert result["pushed"] == 0
