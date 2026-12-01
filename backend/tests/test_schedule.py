from datetime import UTC, date, datetime, time, timedelta

from app.db.models import FeishuChat, JobStatus
from app.schemas.admin import ChatCreate
from app.workers.celery_app import celery_app
from app.workers.tasks import (
    candidate_paper_ids_from_job,
    daily_dedupe_key,
    should_catchup_failed_daily,
    uses_daily_dedupe,
)


def test_schedule_dispatcher_and_default_push_time() -> None:
    dispatcher = celery_app.conf.beat_schedule["dispatch-chat-schedules"]["schedule"]

    assert "* * * * *" in str(dispatcher)
    assert celery_app.conf.timezone == "Asia/Shanghai"
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert FeishuChat.__table__.c.push_time.default.arg == time(hour=14)
    assert ChatCreate(chat_id="oc_test").push_time == time(hour=14)
    assert daily_dedupe_key("oc_test", date(2026, 7, 18)) == "daily:oc_test:2026-07-18"
    assert ChatCreate(chat_id="oc_test").news_push_time == time(hour=10)
    assert celery_app.conf.task_routes["research_radar.analyze_personalized_paper"] == {
        "queue": "llm"
    }
    assert "dispatch-continuous-ingest" in celery_app.conf.beat_schedule
    assert (
        celery_app.conf.beat_schedule["dispatch-continuous-ingest"]["task"]
        == "research_radar.dispatch_continuous_ingest"
    )


def test_only_feishu_daily_command_reuses_the_daily_job() -> None:
    assert uses_daily_dedupe("feishu_digest", None, "oc_test") is True
    assert uses_daily_dedupe("manual_digest", None, "oc_test") is False
    assert uses_daily_dedupe("feishu_digest", "vision", "oc_test") is False


def test_failed_daily_is_retried_once_after_push_time() -> None:
    now = datetime(2026, 9, 3, 1, 10, tzinfo=UTC)
    push_at = datetime(2026, 9, 3, 1, 0, tzinfo=UTC)
    assert (
        should_catchup_failed_daily(JobStatus.FAILED.value, {}, now=now, push_at=push_at) is True
    )
    assert (
        should_catchup_failed_daily(
            JobStatus.FAILED.value,
            {"catchup_retry_at": now.isoformat()},
            now=now,
            push_at=push_at,
        )
        is False
    )
    assert (
        should_catchup_failed_daily(
            JobStatus.COMPLETED.value, {}, now=now, push_at=push_at
        )
        is False
    )
    assert (
        should_catchup_failed_daily(
            JobStatus.FAILED.value, {}, now=now - timedelta(hours=1), push_at=push_at
        )
        is False
    )


def test_candidate_paper_ids_from_partial_job_result() -> None:
    class _Job:
        chat_id = "oc_x"
        result = {"chats": {"oc_x": {"candidate_paper_ids": [11, 12]}}}

    assert candidate_paper_ids_from_job(_Job()) == [11, 12]  # type: ignore[arg-type]
    assert candidate_paper_ids_from_job(None) == []
