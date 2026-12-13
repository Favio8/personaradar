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


def test_celery_visibility_timeout_and_desktop_fallback_recovery_schedule() -> None:
    from pydantic import SecretStr

    from app.core.config import Settings
    from app.workers.celery_app import _build_beat_schedule

    assert celery_app.conf.broker_transport_options["visibility_timeout"] == 7200

    desktop_no_fb = Settings(_env_file=None, desktop_managed=True, single_user_mode=True)
    sched_no_fb = _build_beat_schedule(desktop_no_fb)
    assert "recover-primary-model" not in sched_no_fb

    desktop_with_fb = Settings(
        _env_file=None,
        desktop_managed=True,
        single_user_mode=True,
        fallback_openai_api_key=SecretStr("sk-fb"),
        fallback_openai_base_url="https://fallback.example/v1",
        fallback_openai_model="gpt-4o-mini",
    )
    sched_with_fb = _build_beat_schedule(desktop_with_fb)
    assert "recover-primary-model" in sched_with_fb


def test_tasks_reads_settings_dynamically_and_has_no_module_snapshot() -> None:
    from app.workers import tasks

    assert not hasattr(tasks, "settings")


def test_midnight_lead_wraparound_prepares_tomorrows_slot(monkeypatch) -> None:
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from app.workers import tasks

    paper_dates: list[date] = []
    news_dates: list[date] = []

    def fake_daily_job(_session, _chat, digest_date: date, _push_at: datetime):
        paper_dates.append(digest_date)
        if digest_date == date(2026, 9, 8):
            return SimpleNamespace(id="today-done", result={"push": {"sent": True}}), False
        return SimpleNamespace(id="tomorrow-paper", result={}, celery_task_id=None), True

    def fake_news_job(_session, _chat, content_date: date, _push_at: datetime):
        news_dates.append(content_date)
        if content_date == date(2026, 9, 7):
            return SimpleNamespace(id="today-news-done", result={"push": {"sent": True}}), False
        return SimpleNamespace(id="tomorrow-news", result={}, celery_task_id=None), True

    monkeypatch.setattr(tasks, "_daily_job", fake_daily_job)
    monkeypatch.setattr(tasks, "_news_job", fake_news_job)
    monkeypatch.setattr(
        tasks,
        "start_personalized_digest",
        SimpleNamespace(delay=lambda *_a, **_kw: SimpleNamespace(id="t1")),
    )
    monkeypatch.setattr(
        tasks,
        "prepare_news_digest",
        SimpleNamespace(delay=lambda *_a, **_kw: SimpleNamespace(id="t2")),
    )

    chat = FeishuChat(
        chat_id="oc_midnight",
        timezone="Asia/Shanghai",
        push_time=time(0, 10),
        news_enabled=True,
        news_push_time=time(0, 15),
    )
    zone = ZoneInfo("Asia/Shanghai")
    local_now = datetime(2026, 9, 8, 23, 50, tzinfo=zone)
    prepared_papers: list[str] = []
    prepared_news: list[str] = []

    tasks._dispatch_paper_chat(
        SimpleNamespace(commit=lambda: None),  # type: ignore[arg-type]
        chat,
        now=local_now.astimezone(UTC),
        local_now=local_now,
        prepared=prepared_papers,
        pushed=[],
        recovered=[],
    )
    tasks._dispatch_news_chat(
        SimpleNamespace(commit=lambda: None),  # type: ignore[arg-type]
        chat,
        now=local_now.astimezone(UTC),
        local_now=local_now,
        prepared=prepared_news,
        pushed=[],
        recovered=[],
    )
    assert paper_dates == [date(2026, 9, 8), date(2026, 9, 9)]
    assert prepared_papers == ["tomorrow-paper"]
    assert news_dates == [date(2026, 9, 7), date(2026, 9, 8)]
    assert prepared_news == ["tomorrow-news"]


def test_dispatch_schedules_isolates_per_chat_failures(monkeypatch) -> None:
    from app.workers import tasks

    seen: list[str] = []

    class _FakeRedis:
        def set(self, *_a: object, **_kw: object) -> bool:
            return True

    class _FakeSession:
        def __enter__(self) -> "_FakeSession":
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def rollback(self) -> None:
            return None

    chats = [
        FeishuChat(chat_id="oc_bad", timezone="Asia/Shanghai"),
        FeishuChat(chat_id="oc_good", timezone="Asia/Shanghai"),
    ]

    def fake_paper(_session, chat, **kwargs):
        seen.append(f"paper:{chat.chat_id}")
        if chat.chat_id == "oc_bad":
            raise RuntimeError("broken chat")
        kwargs["prepared"].append("job-good")

    def fake_news(_session, chat, **kwargs):
        seen.append(f"news:{chat.chat_id}")

    monkeypatch.setattr(tasks, "_redis", lambda decode_responses=False: _FakeRedis())
    monkeypatch.setattr(tasks, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(tasks, "delivery_chats", lambda _s, _cfg: chats)
    monkeypatch.setattr(tasks, "_dispatch_paper_chat", fake_paper)
    monkeypatch.setattr(tasks, "_dispatch_news_chat", fake_news)

    result = tasks.dispatch_schedules()
    assert result["prepared"] == ["job-good"]
    assert "paper:oc_good" in seen
    assert "news:oc_good" in seen


def test_push_weekly_reports_skips_already_pushed_and_sets_request_id(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.core.config import Settings
    from app.workers import tasks

    sent_calls: list[tuple[str, str | None]] = []

    class _FakeFeishu:
        def send_card(
            self, chat_id: str, card: dict[str, object], *, request_id: str | None = None
        ) -> str:
            sent_calls.append((chat_id, request_id))
            return "om_weekly"

    already_pushed = SimpleNamespace(pushed_at=datetime.now(UTC))
    not_pushed = SimpleNamespace(pushed_at=None)
    records = {"oc_done": already_pushed, "oc_new": not_pushed}
    chats = [FeishuChat(chat_id="oc_done"), FeishuChat(chat_id="oc_new")]
    idx = {"i": 0}

    class _Session:
        def __enter__(self) -> "_Session":
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def scalar(self, _stmt: object) -> object:
            key = chats[idx["i"]].chat_id
            idx["i"] += 1
            return records[key]

        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    class _FakeSupervisor:
        def __init__(self, _session: object) -> None:
            pass

        def generate_weekly_report(self, _chat_id: str) -> dict[str, object]:
            return {
                "week_start": "2026-09-07",
                "week_end": "2026-09-13",
                "report_data": {},
            }

    monkeypatch.setattr(
        tasks, "get_settings", lambda: Settings(_env_file=None, single_user_mode=False)
    )
    monkeypatch.setattr(tasks, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(tasks, "delivery_chats", lambda _s, _cfg: chats)
    monkeypatch.setattr(tasks, "FeishuService", _FakeFeishu)
    monkeypatch.setattr("app.services.supervisor.SupervisorService", _FakeSupervisor)
    monkeypatch.setattr(
        "app.services.weekly_report_card.WeeklyReportCardBuilder.build", Mock(return_value={})
    )

    out = tasks.push_weekly_reports()
    assert out == {"pushed": 1, "failed": 0}
    assert len(sent_calls) == 1
    assert sent_calls[0][0] == "oc_new"
    assert sent_calls[0][1] is not None and len(sent_calls[0][1]) == 36
    assert not_pushed.pushed_at is not None


def test_post_push_reply_text_failure_does_not_fail_already_pushed_digest(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.workers import tasks

    job = SimpleNamespace(id="job-1", chat_id="oc_1", result={})

    class _Session:
        def __enter__(self) -> "_Session":
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def get(self, _model: object, _ident: object) -> object:
            return job

        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    class _Pipe:
        def __init__(self, *_a: object, **_kw: object) -> None:
            pass

        def push(self, _job: object) -> dict[str, object]:
            return {"push": {"oc_1": {"count": 0, "summary_sent": False}}}

    class _BoomFeishu:
        def reply_text(self, *_a: object, **_kw: object) -> None:
            raise RuntimeError("reply network glitch")

    monkeypatch.setattr(tasks, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(tasks, "PipelineService", _Pipe)
    monkeypatch.setattr(tasks, "FeishuService", _BoomFeishu)

    result = tasks.push_prepared.run("job-1", source_message_id="om_src")
    assert result == {"push": {"oc_1": {"count": 0, "summary_sent": False}}}


def test_paper_tasks_use_configured_schedule_timezone(monkeypatch) -> None:
    from unittest.mock import Mock

    from app.core.config import Settings
    from app.workers import paper_tasks

    captured_dates: list[date] = []

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            # 2026-09-08 02:00 UTC == 2026-09-07 22:00 America/New_York
            base = datetime(2026, 9, 8, 2, 0, tzinfo=UTC)
            return base.astimezone(tz) if tz is not None else base

    class _Session:
        def __enter__(self) -> "_Session":
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def scalar(self, stmt: object) -> int:
            params = stmt.compile().params  # type: ignore[attr-defined]
            for val in params.values():
                if isinstance(val, date):
                    captured_dates.append(val)
            return 0

        def scalars(self, _stmt: object) -> list[object]:
            return []

    monkeypatch.setattr(paper_tasks, "datetime", _FixedDatetime)
    monkeypatch.setattr(
        paper_tasks,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            paper_review_enabled=True,
            schedule_timezone="America/New_York",
        ),
    )
    monkeypatch.setattr(paper_tasks, "SessionLocal", lambda: _Session())
    monkeypatch.setattr("app.services.paper_reviews.model_configuration", Mock(return_value="m"))

    paper_tasks.reconcile_paper_reviews()
    assert captured_dates == [date(2026, 9, 7)]
