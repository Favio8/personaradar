from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from app.core.config import Settings
from app.db.models import JobRun, JobStatus, Paper
from app.schemas.llm import DirectionContext
from app.services import abstract_translation, daily_scan, desktop_news
from app.services.desktop_delivery import DeliveryPreferences
from app.services.member_paper_search import SearchProfile, rank_profile_papers

NOW = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)


def desktop_settings(tmp_path):
    return Settings(
        _env_file=None,
        desktop_managed=True,
        single_user_mode=True,
        workspace_settings_dir=tmp_path,
        schedule_timezone="Asia/Shanghai",
    )


def test_schedule_same_day_catchup_and_no_retroactive_first_enable(tmp_path):
    settings = desktop_settings(tmp_path)
    db = Mock()
    db.scalars.return_value = []
    db.scalar.return_value = None
    assert not daily_scan.preferences_payload(db, settings, 1, NOW)["enabled"]

    values = daily_scan.DailyScanInput(enabled=True, time_of_day="09:00")
    daily_scan.save_preferences(db, settings, values, NOW)
    assert not daily_scan.preferences_payload(db, settings, 1, NOW)["due"]
    daily_scan.save_preferences(db, settings, daily_scan.DailyScanInput(), NOW)
    daily_scan.save_preferences(db, settings, values, NOW - timedelta(days=1))
    status = daily_scan.preferences_payload(db, settings, 1, NOW)
    assert status["due"]
    assert status["next_run_at"].astimezone(UTC).hour == 1


def test_early_slot_retry_before_midnight_matches_claim_time(tmp_path):
    settings = desktop_settings(tmp_path)
    db = Mock()
    daily_scan.save_preferences(
        db, settings, daily_scan.DailyScanInput(enabled=True, time_of_day="00:05"), NOW
    )
    failed = NOW.replace(hour=15, minute=37)
    db.scalar.return_value = JobRun(status=JobStatus.FAILED, finished_at=failed, parameters={})
    retry = failed + daily_scan.RETRY_DELAY
    waiting = daily_scan.preferences_payload(db, settings, 2, failed)
    assert waiting["next_run_at"] == retry and not waiting["due"]
    assert daily_scan.preferences_payload(db, settings, 2, retry)["due"]


def test_invalid_utf8_preferences_do_not_activate_delivery(tmp_path):
    from app.services.desktop_delivery import read_delivery

    settings = desktop_settings(tmp_path)
    for section in ("daily_scan", "desktop_delivery"):
        (tmp_path / f"{section}.json").write_bytes(b"\xff")
    assert not daily_scan.read_preferences(settings).enabled
    assert not read_delivery(settings).news_enabled


def test_scheduled_scan_runs_once_and_waits_for_active_manual(tmp_path, monkeypatch):
    settings = desktop_settings(tmp_path)
    db = Mock()
    db.scalar.return_value = SimpleNamespace(id=2, open_id="local", enabled=True)
    daily_scan.save_preferences(
        db,
        settings,
        daily_scan.DailyScanInput(enabled=True, time_of_day="09:00", include_news=True),
        NOW - timedelta(days=1),
    )
    existing = Mock(return_value=None)
    monkeypatch.setattr(daily_scan, "slot_job", existing)
    current = Mock(return_value=JobRun(id="manual", status=JobStatus.RUNNING))
    monkeypatch.setattr(daily_scan, "find_in_flight_scan", current)
    assert daily_scan.claim_due_scan(db, settings, NOW) is None

    current.return_value = None
    monkeypatch.setattr(daily_scan, "check_llm_config", Mock())
    monkeypatch.setattr(
        daily_scan,
        "build_profile_input_snapshot",
        Mock(return_value={"confirmed_directions": [{"name": "Memory"}]}),
    )
    request = Mock(return_value=(JobRun(id="daily"), True))
    monkeypatch.setattr(daily_scan, "request_scan", request)
    assert daily_scan.claim_due_scan(db, settings, NOW) == "daily"
    assert request.call_args.kwargs["dedupe_key"] == "daily-radar-scan:2:2026-12-02"
    assert not request.call_args.kwargs["include_news"]
    existing.return_value = JobRun(id="daily", status=JobStatus.COMPLETED)
    assert daily_scan.claim_due_scan(db, settings, NOW) is None
    assert request.call_count == 1


def test_prepared_papers_wait_until_delivery_time(tmp_path, monkeypatch):
    settings = desktop_settings(tmp_path)
    db = Mock()
    db.scalar.return_value = SimpleNamespace(id=2, open_id="local", enabled=True)
    values = daily_scan.DailyScanInput(enabled=True, time_of_day="09:00")
    daily_scan.save_preferences(db, settings, values, NOW - timedelta(days=1))
    target = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    prepared = JobRun(
        id="prepared", status=JobStatus.RUNNING, scheduled_for=target,
        result={"papers": {"status": "prepared"}}, parameters={},
    )
    monkeypatch.setattr(daily_scan, "slot_job", Mock(return_value=prepared))
    monkeypatch.setattr(daily_scan, "scan_status", Mock(return_value="prepared"))
    in_flight = Mock(return_value=None)
    monkeypatch.setattr(daily_scan, "find_in_flight_scan", in_flight)
    readiness = Mock(side_effect=AssertionError("Delivery can use already prepared work"))
    monkeypatch.setattr(daily_scan, "probe_ollama_readiness", readiness)
    assert daily_scan.claim_due_scan(db, settings, target - timedelta(minutes=15)) is None
    in_flight.return_value = JobRun(id="manual-running", status=JobStatus.RUNNING)
    assert daily_scan.claim_due_scan(db, settings, target) is None
    in_flight.return_value = None
    assert daily_scan.claim_due_scan(db, settings, target) == "prepared"


def test_early_morning_slot_is_prepared_before_local_midnight(tmp_path, monkeypatch):
    settings = desktop_settings(tmp_path)
    db = Mock()
    db.scalar.return_value = SimpleNamespace(id=2, open_id="local", enabled=True)
    values = daily_scan.DailyScanInput(enabled=True, time_of_day="00:10")
    daily_scan.save_preferences(db, settings, values, NOW - timedelta(days=2))
    # 23:50 in Shanghai on Dec 2, twenty minutes before the 00:10 slot on Dec 3.
    late = datetime(2026, 12, 2, 15, 50, tzinfo=UTC)
    tomorrow = datetime(2026, 12, 2, 16, 10, tzinfo=UTC)
    assert daily_scan.preparation_slot(late, settings, values) == tomorrow
    assert daily_scan.preparation_slot(late - timedelta(hours=1), settings, values) == (
        tomorrow - timedelta(days=1)
    )
    monkeypatch.setattr(daily_scan, "slot_job", Mock(return_value=None))
    monkeypatch.setattr(daily_scan, "find_in_flight_scan", Mock(return_value=None))
    monkeypatch.setattr(daily_scan, "check_llm_config", Mock())
    monkeypatch.setattr(
        daily_scan, "build_profile_input_snapshot",
        Mock(return_value={"confirmed_directions": [{"name": "Memory"}]}),
    )
    request = Mock(return_value=(JobRun(id="early", parameters={}), True))
    monkeypatch.setattr(daily_scan, "request_scan", request)
    assert daily_scan.claim_due_scan(db, settings, late) == "early"
    assert request.call_args.kwargs["scheduled_for"] == tomorrow
    assert request.call_args.kwargs["dedupe_key"] == "daily-radar-scan:2:2026-12-03"


def test_news_digest_uses_subscriptions_at_its_slot_and_delivers_only_once(tmp_path, monkeypatch):
    settings = desktop_settings(tmp_path)
    db = Mock()
    db.scalars.return_value = []
    db.execute.return_value = []
    target = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)
    prefs = DeliveryPreferences(news_enabled=True, news_desktop=True)
    job = JobRun(status=JobStatus.PENDING, parameters={}, result={})
    create = Mock(return_value=job)
    notice = Mock()
    article = {"id": 11, "title": "New research update", "already_alerted": False, "read": False}
    monkeypatch.setattr(desktop_news, "_job", lambda *_: job if create.called else None)
    monkeypatch.setattr(desktop_news, "create_job", create)
    monkeypatch.setattr(desktop_news, "read_delivery", lambda _: prefs)
    monkeypatch.setattr(desktop_news, "_eligible", lambda *_: (row for row in [article]))
    monkeypatch.setattr(desktop_news, "record_notice", notice)

    desktop_news._daily(db, settings, prefs, target - timedelta(minutes=1), True)
    create.assert_not_called()
    notice.assert_not_called()
    desktop_news._daily(db, settings, prefs, target + timedelta(minutes=2), True)
    desktop_news._daily(db, settings, prefs, target + timedelta(minutes=3), True)
    notice.assert_called_once_with(
        db, "desktop-news:2026-12-02", "news", "研究资讯", "今日汇总 1 条资讯", [article], desktop=True,
    )
    assert job.result["desktop_stage"] == "delivered"
    assert job.result["model_calls"] == 0


def test_translation_is_source_specific_and_readable_before_worker_starts():
    paper = Paper(id=2, abstract="The complete original abstract.")
    cache = abstract_translation.cache_key(paper)
    original = abstract_translation.translation_payload(paper, None, NOW)
    assert original["status"] == "not_requested"
    assert original["original"] == paper.abstract
    completed = JobRun(status=JobStatus.COMPLETED, result={"translation": "完整的摘要译文。"})
    assert abstract_translation.translation_payload(paper, completed, NOW)["translation"]
    paper.abstract = "A corrected abstract."
    assert abstract_translation.cache_key(paper) != cache


def test_translation_passes_every_chunk_and_ignores_old_attempt(tmp_path, monkeypatch):
    text = ("Memory retrieval improves with new contexts. " * 110) + "Tail segment."
    paper = Paper(id=5, abstract=text)
    job = JobRun(
        id="translation",
        status=JobStatus.PENDING,
        parameters={
            "paper_id": 5,
            "source_hash": abstract_translation.source_hash(text),
            "attempt": "current",
        },
    )
    db = Mock()
    db.scalar.return_value = job
    db.get.return_value = paper
    model = Mock()
    model.translate_abstract_part.return_value = "模型译文"
    monkeypatch.setattr(abstract_translation, "LlmService", Mock(return_value=model))

    abstract_translation.run_translation(db, desktop_settings(tmp_path), job.id, "old")
    model.translate_abstract_part.assert_not_called()
    abstract_translation.run_translation(db, desktop_settings(tmp_path), job.id, "current")
    pieces = [call.args[0] for call in model.translate_abstract_part.call_args_list]
    assert len(pieces) > 1
    assert " ".join(pieces) == text
    assert all(len(piece) <= abstract_translation.TEXT_LIMIT for piece in pieces)
    assert job.status == JobStatus.COMPLETED
    assert job.result["translation"].count("模型译文") == len(pieces)


def test_profile_ranking_prioritizes_confirmed_method_and_respects_exclusions():
    db = Mock()
    db.scalars.return_value = [
        Paper(id=1, title="Long-term memory", abstract="Latest experiments."),
        Paper(id=2, title="Memory systems", abstract="Retrieval-augmented generation was used."),
        Paper(id=3, title="Clinical memory systems", abstract="Retrieval-augmented generation."),
        Paper(id=4, title="Automotive memory systems", abstract="Retrieval-augmented generation."),
    ]
    profile = SearchProfile(
        directions=[
            DirectionContext(
                direction_id=3,
                version_id=4,
                version_no=1,
                name="个人知识库",
                methods=["retrieval-augmented generation"],
                excluded_topics=["automotive"],
            )
        ],
        exclusions=["临床"],
    )
    ids, reasons = rank_profile_papers(db, [1, 2, 3, 4], profile, {"临床": ["clinical"]})
    assert ids == [2, 1]
    assert "个人知识库" in reasons["2"]
    assert "retrieval-augmented generation" in reasons["2"]


def test_translation_preserves_trailing_url_sentence_and_guards_refusal():
    from app.services.llm_service import LlmService

    mimpa_abstract = (
        "Recent Multi-Agent Systems (MAS) increasingly use shared memory to store and reuse "
        "successful collaboration records, enabling teams to improve across tasks. "
        + ("This memory mechanism introduces subtle security risks for multi-agent teams. " * 16)
        + "Our code is available at https://github.com/ahnji0520/MIMPA-code."
    )
    assert len(mimpa_abstract) > abstract_translation.TEXT_LIMIT
    parts = abstract_translation.translation_parts(mimpa_abstract)
    assert len(parts) == 2
    assert "Our code is available at https://github.com/ahnji0520/MIMPA-code." in parts[-1]

    svc = object.__new__(LlmService)
    # 1. Pure URL fragment must NOT invoke the model at all.
    svc._create_completion = Mock(side_effect=AssertionError("Must not call model on bare URL"))
    assert svc.translate_abstract_part("https://github.com/ahnji0520/MIMPA-code.") == (
        "https://github.com/ahnji0520/MIMPA-code."
    )

    # 2. Sentence with URL masks placeholder, restores exact URL, and strips refusal paragraphs.
    svc._create_completion = Mock(
        return_value=(
            "我们的代码已开源，地址为 __URL_1__。\n\n"
            "抱歉，我无法直接访问该链接或确定该代码仓库的具体内容，因此无法提供准确的翻译。"
        )
    )
    translated = svc.translate_abstract_part(
        "Our code is available at https://github.com/ahnji0520/MIMPA-code."
    )
    assert "https://github.com/ahnji0520/MIMPA-code" in translated
    assert "抱歉" not in translated
    assert "__URL_1__" not in translated
    # Ensure the prompt sent to the model never exposed the raw GitHub URL.
    sent_prompt = svc._create_completion.call_args.args[1]
    assert "https://github.com" not in sent_prompt
    assert "__URL_1__" in sent_prompt


def test_sync_paper_notices_read_marks_notice_once_all_linked_papers_read():
    from app.api.routes.desktop_delivery import _sync_paper_notices_read
    from app.db.models import DesktopNotice

    notice_single = DesktopNotice(
        id=1, kind="papers", items=[{"id": 16, "title": "MIMPA"}], read_at=None
    )
    notice_multi = DesktopNotice(
        id=2,
        kind="papers",
        items=[{"id": 15, "title": "Weaponized Forgetting"}, {"id": 16, "title": "MIMPA"}],
        read_at=None,
    )
    db = Mock()
    db.scalars.side_effect = [
        [notice_single, notice_multi],  # unread paper notices
        [],  # paper 15 not read yet
    ]
    _sync_paper_notices_read(db, {16}, NOW)
    assert notice_single.read_at == NOW
    assert notice_multi.read_at is None

    db.scalars.side_effect = [[notice_multi], ["16"]]
    _sync_paper_notices_read(db, {15}, NOW)
    assert notice_multi.read_at == NOW


def test_save_preferences_clears_dedupe_key_on_cancelled_prepared_job(tmp_path):
    from sqlalchemy import JSON, BigInteger, Integer, MetaData, create_engine
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    meta = MetaData()
    table = JobRun.__table__.to_metadata(meta)
    for col in table.columns:
        if isinstance(col.type, (ARRAY, JSONB)):
            col.type = JSON()
        elif isinstance(col.type, BigInteger):
            col.type = Integer()
    try:
        meta.create_all(engine)
        settings = desktop_settings(tmp_path)
        now = datetime(2026, 12, 2, 0, 45, tzinfo=UTC)  # 08:45 Shanghai
        slot = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)  # 09:00 Shanghai
        with Session(engine) as session:
            # Skip PG advisory lock on SQLite.
            original_lock = daily_scan.lock_workspace_scans
            daily_scan.lock_workspace_scans = lambda _s: None  # type: ignore[assignment]
            try:
                daily_scan.save_preferences(
                    session,
                    settings,
                    daily_scan.DailyScanInput(enabled=True, time_of_day="09:00"),
                    now - timedelta(days=1),
                )
                prepared = JobRun(
                    id="prepared-1",
                    kind="radar_scan",
                    chat_id="local_workspace",
                    status=JobStatus.RUNNING.value,
                    scheduled_for=slot,
                    dedupe_key=daily_scan.slot_key(2, slot),
                    parameters={"owner_account_id": 2},
                    result={"papers": {"status": "prepared"}},
                )
                session.add(prepared)
                session.commit()

                # Disable (or move time earlier <= now) cancels prepared job AND clears dedupe_key.
                daily_scan.save_preferences(
                    session,
                    settings,
                    daily_scan.DailyScanInput(enabled=False, time_of_day="09:00"),
                    now,
                )
                session.refresh(prepared)
                assert prepared.status == JobStatus.CANCELLED.value
                assert prepared.dedupe_key is None
                # Same-day slot_job is now None so rescheduling forward later today won't deadlock!
                assert daily_scan.slot_job(session, 2, slot) is None
            finally:
                daily_scan.lock_workspace_scans = original_lock  # type: ignore[assignment]
    finally:
        engine.dispose()


def test_preferences_payload_reports_prepared_during_pre_midnight_lead(tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo

    settings = desktop_settings(tmp_path)
    db = Mock()
    zone = ZoneInfo("Asia/Shanghai")
    # Pick a future local date so scan_status() sees the scheduled slot as current (not expired).
    future_local_day = datetime.now(zone).date() + timedelta(days=2)
    late_local = datetime(
        future_local_day.year, future_local_day.month, future_local_day.day, 23, 50, tzinfo=zone
    )
    late = late_local.astimezone(UTC)
    tomorrow_slot = (late_local + timedelta(minutes=20)).astimezone(UTC)
    values = daily_scan.DailyScanInput(enabled=True, time_of_day="00:10")
    daily_scan.save_preferences(db, settings, values, late - timedelta(days=2))
    prepared_job = JobRun(
        id="pre-midnight-prepared",
        status=JobStatus.RUNNING,
        scheduled_for=tomorrow_slot,
        parameters={"schedule_timezone": "Asia/Shanghai"},
        result={"papers": {"status": "prepared"}},
    )
    seen_slots: list[datetime] = []

    def fake_slot_job(_session, _account_id, slot):
        seen_slots.append(slot)
        return prepared_job if slot == tomorrow_slot else None

    monkeypatch.setattr(daily_scan, "slot_job", fake_slot_job)
    payload = daily_scan.preferences_payload(db, settings, 2, late)
    assert seen_slots == [tomorrow_slot]
    assert payload["prepared"] is True
    assert payload["next_run_at"] == tomorrow_slot
    assert payload["due"] is False


