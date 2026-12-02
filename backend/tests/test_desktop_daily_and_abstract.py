from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from app.core.config import Settings
from app.db.models import JobRun, JobStatus, Paper
from app.schemas.llm import DirectionContext
from app.services import abstract_translation, daily_scan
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
    monkeypatch.setattr(daily_scan, "find_scan", current)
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
    assert request.call_args.kwargs["include_news"]
    existing.return_value = JobRun(id="daily", status=JobStatus.COMPLETED)
    assert daily_scan.claim_due_scan(db, settings, NOW) is None
    assert request.call_count == 1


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
        exclusions=["clinical"],
    )
    ids, reasons = rank_profile_papers(db, [1, 2, 3, 4], profile)
    assert ids == [2, 1]
    assert "个人知识库" in reasons["2"]
    assert "retrieval-augmented generation" in reasons["2"]
