from app.db.models import JobRun, JobStatus
from app.services.jobs import mark_job_cancel_requested, mark_job_cancelled


def test_job_can_transition_from_running_to_cancelled() -> None:
    job = JobRun(kind="test", status=JobStatus.RUNNING.value, progress=40, result={})

    mark_job_cancel_requested(job)
    assert job.status == JobStatus.CANCEL_REQUESTED.value

    mark_job_cancelled(job)
    assert job.status == JobStatus.CANCELLED.value
    assert job.progress == 40
    assert job.finished_at is not None
    assert job.result["cancelled"] is True


def test_forced_cancellation_is_recorded() -> None:
    job = JobRun(kind="test", status=JobStatus.RUNNING.value, result={})

    mark_job_cancelled(job, forced=True)

    assert job.status == JobStatus.CANCELLED.value
    assert job.result["forced"] is True


def _sqlite_session_factory(*models: object):
    from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from sqlalchemy.orm import sessionmaker

    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    present: set[str] = set()
    for model in models:
        table = model.__table__.to_metadata(meta)  # type: ignore[attr-defined]
        present.add(table.name)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for stub, pk in (
        ("feishu_chats", "chat_id"),
        ("member_profiles", "id"),
        ("papers", "id"),
        ("job_runs", "id"),
        ("paper_reviews", "id"),
    ):
        if stub not in present:
            Table(stub, meta, Column(pk, Integer, primary_key=True))
    meta.create_all(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def test_reconcile_stuck_jobs_respects_per_kind_timeout_and_heartbeat(monkeypatch) -> None:
    from datetime import UTC, datetime, timedelta

    from app.core.config import Settings
    from app.workers import tasks

    engine, factory = _sqlite_session_factory(JobRun)
    try:
        now = datetime.now(UTC)
        with factory() as session:
            session.add_all(
                [
                    # 16-minute daily_digest (< 35m floor) must NOT be killed mid-flight!
                    JobRun(
                        id="digest-16m",
                        kind="daily_digest",
                        chat_id="oc_1",
                        status=JobStatus.RUNNING.value,
                        created_at=now - timedelta(minutes=16),
                        started_at=now - timedelta(minutes=16),
                        parameters={},
                        result={},
                    ),
                    # 40-minute daily_digest with fresh heartbeat must NOT be killed!
                    JobRun(
                        id="digest-40m-alive",
                        kind="daily_digest",
                        chat_id="oc_2",
                        status=JobStatus.RUNNING.value,
                        created_at=now - timedelta(minutes=40),
                        started_at=now - timedelta(minutes=40),
                        parameters={},
                        result={"heartbeat_at": (now - timedelta(minutes=2)).isoformat()},
                    ),
                    # 40-minute daily_digest with no heartbeat MUST be reconciled.
                    JobRun(
                        id="digest-40m-dead",
                        kind="daily_digest",
                        chat_id="oc_3",
                        status=JobStatus.RUNNING.value,
                        created_at=now - timedelta(minutes=40),
                        started_at=now - timedelta(minutes=40),
                        parameters={},
                        result={},
                    ),
                ]
            )
            session.commit()

        released: list[tuple[str | None, str]] = []
        monkeypatch.setattr(tasks, "SessionLocal", factory)
        monkeypatch.setattr(
            tasks, "_release_personalized_slot", lambda cid, jid: released.append((cid, jid))
        )
        monkeypatch.setattr(
            "app.core.config.get_settings",
            lambda: Settings(_env_file=None, stuck_job_timeout_minutes=15),
        )

        outcome = tasks.reconcile_stuck_jobs()
        assert outcome["reconciled"] == ["digest-40m-dead"]
        assert ("oc_3", "digest-40m-dead") in released

        with factory() as session:
            assert session.get(JobRun, "digest-16m").status == JobStatus.RUNNING.value
            assert session.get(JobRun, "digest-40m-alive").status == JobStatus.RUNNING.value
            assert session.get(JobRun, "digest-40m-dead").status == JobStatus.FAILED.value
    finally:
        engine.dispose()


def test_chord_error_handlers_release_lock_and_fail_job_and_member_runs(monkeypatch) -> None:
    from datetime import date

    from app.db.models import MemberDigestRun
    from app.workers import tasks

    engine, factory = _sqlite_session_factory(JobRun, MemberDigestRun)
    try:
        with factory() as session:
            session.add_all(
                [
                    JobRun(
                        id="pers-1",
                        kind="daily_digest",
                        chat_id="oc_pers",
                        status=JobStatus.RUNNING.value,
                        parameters={},
                        result={},
                    ),
                    MemberDigestRun(
                        job_id="pers-1",
                        member_profile_id=1,
                        digest_date=date(2026, 9, 8),
                        status="running",
                    ),
                    JobRun(
                        id="cont-1",
                        kind="continuous_ingest",
                        chat_id="oc_cont",
                        status=JobStatus.RUNNING.value,
                        parameters={},
                        result={},
                    ),
                ]
            )
            session.commit()

        released: list[tuple[str | None, str]] = []
        monkeypatch.setattr(tasks, "SessionLocal", factory)
        monkeypatch.setattr(
            tasks, "_release_personalized_slot", lambda cid, jid: released.append((cid, jid))
        )

        tasks.fail_personalized_chord("task-sigkill", job_id="pers-1")
        tasks.fail_continuous_chord("task-sigkill-2", job_id="cont-1")

        assert ("oc_pers", "pers-1") in released
        assert ("oc_cont", "cont-1") in released
        with factory() as session:
            assert session.get(JobRun, "pers-1").status == JobStatus.FAILED.value
            assert session.get(JobRun, "cont-1").status == JobStatus.FAILED.value
            runs = list(session.query(MemberDigestRun).all())
            assert len(runs) == 1 and runs[0].status == "failed"

        # Verify chord callbacks wire link_error to our failure handlers.
        captured_callbacks: list[object] = []

        class _FakeChord:
            def __init__(self, _header: object) -> None:
                pass

            def __call__(self, callback: object) -> object:
                captured_callbacks.append(callback)
                return type("_Res", (), {"id": f"cb-{len(captured_callbacks)}"})()

        class _FakeLockRedis:
            def set(self, *_a: object, **_kw: object) -> bool:
                return True

        class _FakePipe:
            def __init__(self, *_a: object, **_kw: object) -> None:
                pass

            def discover_personalized(self, _job: object) -> list[int]:
                return [1, 2]

            def discover_continuous_ingest(self, _job: object) -> list[int]:
                return [3]

        with factory() as session:
            session.add_all(
                [
                    JobRun(
                        id="p-chord", kind="daily_digest", chat_id="oc_1", parameters={}, result={}
                    ),
                    JobRun(
                        id="c-chord",
                        kind="continuous_ingest",
                        chat_id="oc_2",
                        parameters={},
                        result={},
                    ),
                ]
            )
            session.commit()

        monkeypatch.setattr(tasks, "chord", _FakeChord)
        monkeypatch.setattr(tasks, "_redis", lambda decode_responses=False: _FakeLockRedis())
        monkeypatch.setattr(tasks, "PipelineService", _FakePipe)

        tasks.start_personalized_digest.run("p-chord", True, "om_msg")
        tasks.start_continuous_ingest.run("c-chord")

        assert len(captured_callbacks) == 2
        pers_errbacks = captured_callbacks[0].options.get("link_error")  # type: ignore[attr-defined]
        cont_errbacks = captured_callbacks[1].options.get("link_error")  # type: ignore[attr-defined]
        assert pers_errbacks and pers_errbacks[0].task == "research_radar.fail_personalized_chord"
        assert cont_errbacks and cont_errbacks[0].task == "research_radar.fail_continuous_chord"
    finally:
        engine.dispose()


def test_feedback_corrections_survive_worker_reordering_and_redelivery(monkeypatch) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from app.db.models import MemberFeedback, MemberProfile, Paper, ProfileEvent
    from app.workers import tasks

    engine, factory = _sqlite_session_factory(MemberProfile, Paper, MemberFeedback, ProfileEvent)
    monkeypatch.setattr(tasks, "SessionLocal", factory)
    monkeypatch.setattr("app.services.feedback.topics_for_paper", lambda _s, _p: ["KV Cache"])
    now = datetime.now(UTC)
    try:
        with factory() as db:
            db.add(MemberProfile(id=1, open_id="reader", enabled=True))
            db.add(Paper(id=10, source="arxiv", external_id="10", title="T", abstract="A",
                         url="https://example.org", published_at=now, raw={}))
            positive = MemberFeedback(member_profile_id=1, paper_id=10, action="interested",
                                      created_at=now - timedelta(seconds=2))
            db.add(positive)
            db.commit()
            tasks.process_feedback(1, 10, "interested")
            db.add(MemberFeedback(member_profile_id=1, paper_id=10, action="not_relevant",
                                  created_at=now - timedelta(seconds=1)))
            db.commit()
            tasks.process_feedback(1, 10, "not_relevant")
            positive.created_at = now
            db.commit()
            tasks.process_feedback(1, 10, "interested")
            tasks.process_feedback(1, 10, "not_relevant")
            tasks.process_feedback(1, 10, "interested")
            assert list(db.scalars(select(ProfileEvent.event_type).order_by(ProfileEvent.id))) == [
                "feedback_interested", "feedback_not_relevant", "feedback_interested",
            ]
            learned = db.get(MemberProfile, 1).profile_data["inferred"]
            assert learned["negative_topics"] == []
            assert learned["directions"] == [{"name": "KV Cache", "weight": 0.3}]
    finally:
        engine.dispose()


def test_process_feedback_and_process_comment_are_idempotent(monkeypatch) -> None:
    from datetime import UTC, datetime
    from unittest.mock import patch

    from sqlalchemy import select

    from app.db.models import MemberFeedback, MemberProfile, Paper, PaperComment, ProfileEvent
    from app.schemas.llm import CommentAnalysis
    from app.workers import tasks

    engine, factory = _sqlite_session_factory(
        MemberProfile, Paper, PaperComment, ProfileEvent, MemberFeedback
    )
    try:
        with factory() as session:
            profile = MemberProfile(
                id=1,
                primary_chat_id="oc_1",
                open_id="ou_1",
                keywords=["llm"],
                negative_keywords=[],
                profile_data={},
                enabled=True,
            )
            paper = Paper(
                id=10,
                source="arxiv",
                external_id="2601.00010",
                title="Memory Paper",
                abstract="Abstract",
                authors=["Alice"],
                url="https://arxiv.org/abs/2601.00010",
                categories=["cs.AI"],
                published_at=datetime(2026, 1, 10, tzinfo=UTC),
                raw={},
            )
            comment = PaperComment(
                id=5,
                member_profile_id=1,
                chat_id="oc_1",
                paper_id=10,
                content="Great memory architecture!",
                analysis_status="pending",
            )
            session.add_all([profile, paper, comment])
            session.add(MemberFeedback(member_profile_id=1, paper_id=10, action="interested"))
            session.commit()

        monkeypatch.setattr(tasks, "SessionLocal", factory)
        monkeypatch.setattr("app.services.feedback.topics_for_paper", lambda _s, _p: ["KV Cache"])

        # Redelivered process_feedback must only create ONE ProfileEvent.
        first_fb = tasks.process_feedback(1, 10, "interested")
        second_fb = tasks.process_feedback(1, 10, "interested")
        assert first_fb.get("skipped") is not True
        assert second_fb["skipped"] is True
        assert second_fb["reason"] == "already_processed"

        # Simulated race in process_comment: another worker marks status="done" during LLM call.
        def mark_done_mid_llm(*_args, **_kwargs) -> CommentAnalysis:
            with factory() as race_session:
                c = race_session.get(PaperComment, 5)
                assert c is not None
                c.analysis_status = "done"
                race_session.commit()
            return CommentAnalysis(topics=["memory"], sentiment="positive")

        with patch("app.services.llm_service.LlmService") as llm_cls:
            llm_cls.return_value.analyze_comment.side_effect = mark_done_mid_llm
            raced = tasks.process_comment(5)
        assert raced == {"ok": True, "skipped": True, "reason": "already_analyzed"}

        with factory() as session:
            events = list(session.scalars(select(ProfileEvent)))
            assert len(events) == 1
            assert events[0].event_type == "feedback_interested"
    finally:
        engine.dispose()
