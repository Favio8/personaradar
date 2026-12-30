"""Durable status for scans started from the personal workspace."""

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from redis.exceptions import LockError
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redis import get_redis
from app.db.models import JobRun, JobStatus, MemberRecommendation, Paper, ProfileEvent
from app.schemas.llm import ALLOWED_PLAN_SOURCES, GoalPlan
from app.services.goal_search import respect_goal_source
from app.services.jobs import (
    JobCancelledError,
    ScanTimeoutError,
    create_job,
    mark_job_cancelled,
    mark_job_completed,
    mark_job_failed,
    mark_job_running,
)
from app.services.llm_service import LlmService
from app.services.member_chats import profile_for_open_id
from app.services.paper_budgets import fingerprint as cache_fingerprint
from app.services.paper_decision import uses_visual_followup
from app.services.profile_learning import empty_profile_data
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
SCAN_KIND = "radar_scan"
SCAN_CANCEL_REDIS_PREFIX = "research-radar:scan-cancel:"
QUEUE_TIMEOUT = 600
SCAN_TIMEOUT = 1500
PHASES = ("papers", "news")
IN_FLIGHT_SCAN_STATES = {"queued", "waiting_for_worker", "running", "cancel_requested"}
ACTIVE_SCAN_STATES = IN_FLIGHT_SCAN_STATES | {"prepared"}


def signal_scan_cancel(scan_id: str) -> None:
    """Publish a thread-safe Redis cancellation flag for worker-thread LLM guards."""
    with suppress(Exception):
        get_redis().set(f"{SCAN_CANCEL_REDIS_PREFIX}{scan_id}", "1", ex=SCAN_TIMEOUT + 300)


def _scan_cancel_signalled(scan_id: str) -> bool:
    try:
        return bool(get_redis().exists(f"{SCAN_CANCEL_REDIS_PREFIX}{scan_id}"))
    except Exception:  # noqa: BLE001
        return False


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def scan_deadline_reached(scan: JobRun) -> bool:
    return bool(
        scan.started_at
        and datetime.now(UTC) - _as_utc(scan.started_at) >= timedelta(seconds=SCAN_TIMEOUT)
    )


def scan_deadline_monotonic(scan: JobRun | None) -> float | None:
    """Wall-clock monotonic deadline matching ``SCAN_TIMEOUT`` for in-flight HTTP/LLM calls."""
    if scan is None or scan.started_at is None:
        return None
    elapsed = (datetime.now(UTC) - _as_utc(scan.started_at)).total_seconds()
    return time.monotonic() + max(0.0, SCAN_TIMEOUT - elapsed)


class ScanGoalConflictError(ValueError):
    def __init__(self, active_scan_id: str, active_goal: str) -> None:
        self.active_scan_id = active_scan_id
        self.active_goal = active_goal
        super().__init__(f"Scan {active_scan_id} is active with a different goal")


def normalize_goal(goal: str | None) -> str:
    return " ".join((goal or "").split())


def scan_profile_ready(snapshot: dict[str, Any]) -> bool:
    return bool(snapshot.get("confirmed_directions")) or any(
        snapshot.get(layer, {}).get("directions") for layer in ("explicit", "inferred", "temporary")
    )


def lock_workspace_scans(session: Session) -> None:
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(SCAN_KIND, 0))))


def build_profile_input_snapshot(session: Session, open_id: str) -> dict[str, Any]:
    profile = profile_for_open_id(session, open_id)
    layers = empty_profile_data()
    snapshot: dict[str, Any] = {**layers, "negative_keywords": [], "recent_events": []}
    if profile is not None:
        layers.update(profile.profile_data or {})
        snapshot.update({key: layers[key] for key in ("explicit", "inferred", "temporary")})
        snapshot["negative_keywords"] = list(profile.negative_keywords or [])
        from app.services.research_directions import direction_contexts_for_open_id

        snapshot["confirmed_directions"] = direction_contexts_for_open_id(session, open_id)
        events = session.scalars(
            select(ProfileEvent)
            .where(ProfileEvent.member_profile_id == profile.id)
            .order_by(ProfileEvent.created_at.desc(), ProfileEvent.id.desc())
            .limit(10)
        )
        snapshot["recent_events"] = [
            {
                "id": event.id,
                "type": event.event_type,
                "topics": (event.payload or {}).get("topics", []),
                "created_at": event.created_at.isoformat(),
            }
            for event in events
        ]
    def version(value: dict[str, Any]) -> str:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode()).hexdigest()[:16]

    constraints = {
        "negative_keywords": snapshot["negative_keywords"],
        "confirmed_directions": snapshot.get("confirmed_directions", []),
    }
    return {
        **snapshot, "input_version": version(snapshot), "constraints_version": version(constraints),
    }


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_str_list(value: object, default: tuple[str, ...] = ()) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value]
    return list(default)


def scan_status(job: JobRun) -> str:
    now = datetime.now(UTC)
    if job.status == JobStatus.PENDING:
        wait = now - _as_utc(job.created_at)
        if wait >= timedelta(seconds=QUEUE_TIMEOUT):
            return "expired"
        return "waiting_for_worker" if wait >= timedelta(seconds=45) else "queued"
    papers = (job.result or {}).get("papers")
    if (
        job.status == JobStatus.RUNNING and isinstance(papers, dict)
        and papers.get("status") == "prepared"
    ):
        tz_name = str(job.parameters.get("schedule_timezone") or "Asia/Shanghai")
        zone = ZoneInfo(tz_name)
        if (
            job.scheduled_for
            and _as_utc(job.scheduled_for).astimezone(zone).date() < now.astimezone(zone).date()
        ):
            return "expired"
        return "prepared"
    if (
        job.status in {JobStatus.RUNNING, JobStatus.CANCEL_REQUESTED}
        and job.started_at
        and now - _as_utc(job.started_at) >= timedelta(seconds=SCAN_TIMEOUT + 60)
    ):
        return "expired"
    if job.status == JobStatus.COMPLETED and (job.result or {}).get("partial"):
        return "partial"
    return job.status


def retry_phases(job: JobRun) -> list[str]:
    status = scan_status(job)
    if status not in {"failed", "partial", "expired", "cancelled"}:
        return []
    allowed = _as_str_list(job.parameters.get("retry_phases"), PHASES)
    return [
        phase for phase in PHASES
        if phase in allowed
        and (phase != "news" or job.parameters.get("include_news", True))
        and _as_dict(job.result.get(phase)).get("status") not in {"completed", "skipped"}
    ]


def failed_paper_sources(session: Session, job: JobRun) -> list[str]:
    papers = _as_dict(job.result.get("papers"))
    if "failed_sources" in papers:
        return list(papers["failed_sources"])
    if "papers" not in retry_phases(job) or not isinstance(job.result.get("plan"), dict):
        return []
    # Older desktop receipts recorded the provider name in the child job errors.
    errors = session.scalar(
        select(JobRun.result["errors"])
        .where(
            JobRun.kind == "manual_digest",
            JobRun.parameters["scan_id"].as_string() == job.id,
        )
        .order_by(JobRun.created_at.desc(), JobRun.id.desc()).limit(1)
    )
    allowed = {*ALLOWED_PLAN_SOURCES, "arxiv_rss"}
    return sorted({
        name for error in errors or [] if isinstance(error, str)
        if (name := error.partition(":")[0]) in allowed
    })


def scan_payload(job: JobRun, session: Session | None = None) -> dict[str, object]:
    status = scan_status(job)
    error = job.error
    if status == "expired":
        error = "扫描超时，请确认任务 Worker 正在运行后重试。"
    live_progress: dict[str, int] = {}
    if session is not None and status == "running":
        for kind, progress in session.execute(
            select(JobRun.kind, JobRun.progress).where(
                JobRun.chat_id == LOCAL_CHAT,
                JobRun.parameters["scan_id"].as_string() == job.id,
                JobRun.status == JobStatus.RUNNING,
            )
        ):
            live_progress["papers" if kind == "manual_digest" else "news"] = progress
    phases: dict[str, dict[str, Any]] = {}
    allowed_phases = _as_str_list(job.parameters.get("retry_phases"), PHASES)
    for phase in PHASES:
        saved = job.result.get(phase)
        default = (
            "skipped"
            if phase not in allowed_phases
            or (phase == "news" and not job.parameters.get("include_news", True))
            else "queued"
        )
        phases[phase] = dict(saved) if isinstance(saved, dict) else {"status": default}
        if phase in live_progress:
            phases[phase]["progress"] = live_progress[phase]
    if session is not None and "failed_sources" not in phases["papers"]:
        failures = failed_paper_sources(session, job)
        if failures:
            phases["papers"]["failed_sources"] = failures
    return {
        "id": job.id,
        "goal": job.parameters.get("goal", ""),
        "input_version": cast(dict[str, Any], job.parameters.get("profile_snapshot", {})).get(
            "input_version"
        ),
        "plan": job.result.get("plan"),
        "status": status,
        "created_at": job.created_at,
        "scheduled_for": job.scheduled_for or job.result.get("cancelled_slot"),
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "retry_of": job.parameters.get("retry_of"),
        "retryable": bool(retry_phases(job)),
        "cancellable": status in ACTIVE_SCAN_STATES - {"cancel_requested"}
        and all(_as_dict(job.result.get(phase)).get("stage") != "publishing" for phase in PHASES),
        "phases": phases,
        "error": error,
    }


def _scan_query(account_id: int) -> Select[tuple[JobRun]]:
    return select(JobRun).where(
        JobRun.kind == SCAN_KIND,
        JobRun.chat_id == LOCAL_CHAT,
        JobRun.parameters["owner_account_id"].as_integer() == account_id,
    )


def scan_history(session: Session, account_id: int, limit: int, offset: int) -> list[JobRun]:
    return list(session.scalars(
        _scan_query(account_id).order_by(JobRun.created_at.desc(), JobRun.id.desc())
        .offset(offset).limit(limit),
    ))


def find_scan(
    session: Session, account_id: int, scan_id: str | None = None, *, lock: bool = False,
) -> JobRun | None:
    query = _scan_query(account_id)
    if scan_id is not None:
        query = query.where(JobRun.id == scan_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query.order_by(JobRun.created_at.desc(), JobRun.id.desc()).limit(1))


def find_in_flight_scan(
    session: Session, account_id: int, *, exclude_id: str | None = None
) -> JobRun | None:
    """Return the latest scan that is actually queued, running or cancelling.

    A ``prepared`` scheduled scan is dormant until its delivery slot and must
    not block manual scans or retries during the pre-delivery lead window.
    """
    query = _scan_query(account_id).where(
        JobRun.status.in_([JobStatus.PENDING, JobStatus.RUNNING, JobStatus.CANCEL_REQUESTED])
    )
    if exclude_id is not None:
        query = query.where(JobRun.id != exclude_id)
    for row in session.scalars(query.order_by(JobRun.created_at.desc(), JobRun.id.desc())):
        if scan_status(row) in IN_FLIGHT_SCAN_STATES:
            return row
    return None


def request_scan(
    session: Session,
    account_id: int,
    *,
    goal: str | None = None,
    include_news: bool = True,
    profile_snapshot: dict[str, Any] | None = None,
    scheduled_for: datetime | None = None,
    dedupe_key: str | None = None,
    retry_of: JobRun | None = None,
) -> tuple[JobRun, bool]:
    norm_goal = normalize_goal(goal)
    lock_workspace_scans(session)
    in_flight = find_in_flight_scan(session, account_id)
    if in_flight is not None:
        active_goal = normalize_goal(str(in_flight.parameters.get("goal") or ""))
        if (
            in_flight.status != JobStatus.CANCEL_REQUESTED
            and scan_status(in_flight) != "cancel_requested"
            and active_goal == norm_goal
            and include_news == in_flight.parameters.get("include_news", True)
            and in_flight.parameters.get("retry_of") == (retry_of.id if retry_of else None)
            and bool(in_flight.scheduled_for) == bool(scheduled_for)
        ):
            return in_flight, False
        raise ScanGoalConflictError(active_scan_id=in_flight.id, active_goal=active_goal)
    job = create_job(
        session,
        SCAN_KIND,
        LOCAL_CHAT,
        parameters={
            "owner_account_id": account_id,
            "goal": norm_goal,
            "include_news": include_news,
            "profile_snapshot": profile_snapshot or {},
            **({
                "retry_of": retry_of.id,
                "retry_phases": retry_phases(retry_of),
                "retry_plan": retry_of.result.get("plan"),
                "retry_sources": failed_paper_sources(session, retry_of),
                "retry_feeds": _as_dict(retry_of.result.get("news")).get("failed_feeds", []),
                "scheduled_directions": bool(
                    retry_of.scheduled_for or retry_of.parameters.get("scheduled_directions")
                ),
            } if retry_of else {}),
        },
        scheduled_for=scheduled_for,
        dedupe_key=dedupe_key,
    )
    job.celery_task_id = job.id
    return job, True


def _cancel_requested(session: Session, scan: JobRun, *, lock: bool = False) -> bool:
    statement = select(JobRun.status).where(JobRun.id == scan.id)
    if lock:
        statement = statement.with_for_update()
    return session.scalar(statement) in {JobStatus.CANCEL_REQUESTED, JobStatus.CANCELLED}


def _heartbeat_iso() -> str:
    return datetime.now(UTC).isoformat()


def _begin_publication(session: Session, scan: JobRun, phase: str) -> None:
    if _cancel_requested(session, scan, lock=True):
        raise JobCancelledError("Scan cancellation requested")
    scan.result = {
        **scan.result,
        phase: {**_as_dict(scan.result.get(phase)), "stage": "publishing"},
        "heartbeat_at": _heartbeat_iso(),
    }
    session.commit()


def finish_cancelled_scan(session: Session, scan: JobRun) -> None:
    for child in session.scalars(select(JobRun).where(
        JobRun.parameters["scan_id"].as_string() == scan.id,
        JobRun.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
    )):
        mark_job_cancelled(child)
    results = dict(scan.result)
    allowed_phases = _as_str_list(scan.parameters.get("retry_phases"), PHASES)
    for phase in PHASES:
        saved = _as_dict(results.get(phase))
        if saved.get("status") in {"completed", "partial", "failed", "skipped"}:
            continue
        skipped = phase not in allowed_phases or (
            phase == "news" and not scan.parameters.get("include_news", True)
        )
        results[phase] = {**saved, "status": "skipped" if skipped else "cancelled"}
    scan.result = results
    mark_job_cancelled(scan)


def _scan_papers(
    session: Session, settings: Settings, job: JobRun, *, scan: JobRun | None = None,
    prepared_before: bool = False,
) -> dict[str, object]:
    from app.services.desktop_delivery import read_delivery
    from app.services.feishu_service import feishu_error_hint
    from app.services.pipeline import PipelineService
    from app.services.single_user_feishu import notify_single_user_scan_results
    from app.services.zotero_export import enqueue_auto_must_read_exports, mark_export_queue_failed
    from app.workers.radar_tasks import run_zotero_export
    from app.workers.tasks import personalized_lock_key

    lock_token = scan.id if scan is not None else job.id
    lock = get_redis().lock(
        personalized_lock_key(LOCAL_CHAT), timeout=SCAN_TIMEOUT, blocking_timeout=25
    )
    if not lock.acquire(token=lock_token):
        raise RuntimeError("Another paper job owns the workspace")
    try:
        goal = str(scan.parameters.get("goal") or "") if scan else ""
        pipeline_settings = settings.model_copy(update={"personalized_digest_mode": "enabled"})
        executed_sources: list[str] = []
        snapshot = cast(dict[str, Any], scan.parameters.get("profile_snapshot", {})) if scan else {}
        profile_version = str(snapshot.get("input_version") or "")
        constraints_version = str(snapshot.get("constraints_version") or "")
        direction_ids = set(read_delivery(settings).paper_directions) if scan and (
            scan.scheduled_for or scan.parameters.get("scheduled_directions")
        ) else set()
        if prepared_before:
            raw_saved_dirs = (job.parameters or {}).get("delivery_direction_ids")
            saved_direction_ids = (
                set(raw_saved_dirs) if isinstance(raw_saved_dirs, (list, set, tuple)) else set()
            )
            if saved_direction_ids != direction_ids:
                # The user changed the scheduled directions during the preparation lead.
                # Prepare again with a fresh child job so metrics/recommendations do not collide.
                logger.info("Scheduled directions changed after preparation; preparing again")
                prepared_before = False
                if scan is not None:
                    zone = ZoneInfo(settings.schedule_timezone)
                    fallback_date = (
                        _as_utc(scan.scheduled_for).astimezone(zone).date()
                        if scan.scheduled_for is not None
                        else datetime.now(zone).date()
                    )
                    fresh_job = create_job(
                        session,
                        job.kind or "manual_digest",
                        job.chat_id or LOCAL_CHAT,
                        digest_date=job.digest_date or fallback_date,
                        parameters={"scan_id": scan.id, "reprepared_from": job.id},
                    )
                    if not fresh_job.id:
                        fresh_job.id = str(uuid4())
                    mark_job_running(fresh_job)
                    job = fresh_job
                    scan.result = {
                        **scan.result,
                        "papers": {
                            **_as_dict(scan.result.get("papers")),
                            "status": "running",
                            "prepared_job_id": job.id,
                        },
                        "heartbeat_at": _heartbeat_iso(),
                    }
                    session.commit()
        if prepared_before:
            service = PipelineService(session, pipeline_settings)
            prepared = dict(job.result)
            plan = scan.result.get("plan") if scan else None
            if isinstance(plan, dict):
                executed_sources = plan.get("executed_sources", [])
        elif scan is not None:
            if _cancel_requested(session, scan):
                raise JobCancelledError("Scan cancellation requested")
            if direction_ids:
                snapshot = {
                    **snapshot,
                    "confirmed_directions": [
                        d
                        for d in snapshot.get("confirmed_directions", [])
                        if d.get("direction_id") in direction_ids
                    ],
                }
                job.parameters = {**job.parameters, "delivery_direction_ids": sorted(direction_ids)}
            deadline = scan_deadline_monotonic(scan)
            cancel_event = threading.Event()
            scan_id_value = str(scan.id)
            scan_started_at = _as_utc(scan.started_at) if scan.started_at else None

            def _guard_scan_active() -> None:
                # Worker-thread-safe guard: never touch the main thread's SQLAlchemy Session.
                if cancel_event.is_set():
                    raise JobCancelledError("Scan cancellation requested")
                if (
                    scan_started_at is not None
                    and datetime.now(UTC) - scan_started_at >= timedelta(seconds=SCAN_TIMEOUT)
                ):
                    cancel_event.set()
                    raise ScanTimeoutError("已达到扫描时间上限")
                if _scan_cancel_signalled(scan_id_value):
                    cancel_event.set()
                    raise JobCancelledError("Scan cancellation requested")

            llm = (
                LlmService(
                    settings,
                    deadline_monotonic=deadline,
                    cancel_event=cancel_event,
                    request_guard=_guard_scan_active,
                )
                if deadline is not None
                else LlmService(
                    settings,
                    cancel_event=cancel_event,
                    request_guard=_guard_scan_active,
                )
            )
            planning = time.monotonic()
            key = (
                cache_fingerprint(
                    [
                        "personal-search-plan-v2",
                        goal,
                        snapshot.get("input_version", ""),
                        sorted(direction_ids),
                        settings.llm_provider,
                        llm.model_in_use(),
                    ]
                )
                if settings.desktop_managed
                else None
            )
            cached: GoalPlan | None = None
            retry_plan = scan.parameters.get("retry_plan")
            if isinstance(retry_plan, dict):
                with suppress(ValueError):
                    cached = GoalPlan.model_validate({
                        name: retry_plan[name]
                        for name in GoalPlan.model_fields if name in retry_plan
                    })
            if key and cached is None:
                raw_cached = session.scalar(
                    select(JobRun.result["plan"])
                    .where(
                        JobRun.kind == SCAN_KIND,
                        JobRun.chat_id == LOCAL_CHAT,
                        JobRun.id != scan.id,
                        JobRun.status == JobStatus.COMPLETED,
                        JobRun.result["partial"].as_boolean().is_not(True),
                        JobRun.created_at >= datetime.now(UTC) - timedelta(hours=8),
                        JobRun.result["plan"]["cache_key"].as_string() == key,
                        JobRun.result["papers"]["candidates"].as_integer() > 0,
                    )
                    .order_by(JobRun.created_at.desc())
                    .limit(1)
                )
                if isinstance(raw_cached, dict):
                    try:
                        cached = GoalPlan.model_validate(
                            {
                                name: raw_cached[name]
                                for name in GoalPlan.model_fields
                                if name in raw_cached
                            }
                        )
                    except ValueError:
                        cached = None
            adaptive = (bool(goal) or uses_visual_followup(settings)) and not scan.parameters.get(
                "retry_sources"
            )
            plan = cached if cached is not None else llm.plan_goal_search(
                goal, snapshot, **({"single_source": True} if adaptive else {}),
            )
            if goal and not scan.parameters.get("retry_sources"):
                plan = respect_goal_source(plan, goal, single_source=adaptive)
            plan_record = {
                **plan.model_dump(),
                "goal": goal,
                "input_version": snapshot.get("input_version"),
                "model": str(llm.last_call_metadata.get("model") or llm.model_in_use()),
                **(
                    {
                        "cache_key": key,
                        "cache_hit": bool(cached),
                        "seconds": round(time.monotonic() - planning, 2),
                    }
                    if key
                    else {}
                ),
            }
            scan.result = {**scan.result, "plan": plan_record, "heartbeat_at": _heartbeat_iso()}
            session.commit()
            def _is_scan_cancelled() -> bool:
                if cancel_event.is_set():
                    return True
                if (
                    scan_deadline_reached(scan)
                    or _scan_cancel_signalled(scan_id_value)
                    or _cancel_requested(session, scan)
                ):
                    cancel_event.set()
                    return True
                return False

            service = PipelineService(
                session,
                pipeline_settings,
                llm_service=llm,
                cancel_check=_is_scan_cancelled,
            )

            def show_progress(details: dict[str, Any]) -> None:
                previous_papers = _as_dict(scan.result.get("papers"))
                stage = {**previous_papers, **details, "status": "running"}
                if details.get("previews") and "first_candidate_seconds" not in previous_papers:
                    stage["first_candidate_seconds"] = round(time.monotonic() - planning, 2)
                scan.result = {**scan.result, "papers": stage, "heartbeat_at": _heartbeat_iso()}
                session.commit()

            prepare_kwargs: dict[str, Any] = {}
            if direction_ids:
                prepare_kwargs["delivery_direction_ids"] = direction_ids
            if settings.desktop_managed:
                prepare_kwargs["workspace_progress"] = show_progress
            if scan.parameters.get("retry_sources"):
                prepare_kwargs["retry_sources"] = scan.parameters["retry_sources"]
            if goal:
                prepare_kwargs["goal"] = goal
            prepared = service.prepare(
                job,
                goal_plan=plan,
                evaluate_decisions=True,
                profile_version=profile_version,
                constraints_version=constraints_version,
                **prepare_kwargs,
            )
            source = str(prepared.get("candidate_source", ""))
            if source.startswith("goal_plan:"):
                executed_sources = source.removeprefix("goal_plan:").split(",")
            scan.result = {
                **scan.result,
                "plan": {
                    **plan_record, "executed_sources": executed_sources,
                    **({"search_steps": prepared["search_steps"]} if prepared.get("search_steps")
                       else {}),
                },
                "heartbeat_at": _heartbeat_iso(),
            }
            session.commit()
        else:
            service = PipelineService(session, pipeline_settings)
            prepared = service.prepare(
                job, evaluate_decisions=True, profile_version=profile_version
            )
        if scan and scan.scheduled_for:
            from app.services.daily_scan import preparation_slot, read_preferences

            now = datetime.now(UTC)
            prefs = read_preferences(settings)
            slot = preparation_slot(now, settings, prefs)
            if (
                not prefs.enabled
                or scan.scheduled_for.astimezone(slot.tzinfo).date() != slot.date()
                or (prefs.enabled_since is not None and slot < prefs.enabled_since)
            ):
                return {
                    "status": "skipped", "retrieval_note": "定时论文计划已关闭、已调整或已跨日。",
                }
            scan.scheduled_for = slot
            if now < slot:
                paper_progress = _as_dict(scan.result.get("papers"))
                return {
                    "status": "prepared", "prepared_job_id": job.id,
                    "candidates": prepared.get("candidates", 0),
                    "first_candidate_seconds": paper_progress.get("first_candidate_seconds"),
                    "performance": prepared.get("performance"),
                    "retrieval_note": "论文已准备，等待设定时间推送。",
                }
        if scan is not None:
            _begin_publication(session, scan, "papers")
        result = service.push(job, prepared)
    finally:
        # Release the workspace paper lock right after local publishing so external
        # Feishu/Zotero follow-up HTTP I/O never blocks the next scan.
        with suppress(LockError):
            lock.release()

    # The papers are delivered once push returns. A later notification, export or
    # notice failure must not mark the phase failed, which would schedule a re-run
    # of the same slot and deliver a second batch.
    followup_failures: list[str] = []

    def follow_up(label: str, action: Callable[[], Any]) -> Any:
        try:
            return action()
        except Exception:
            session.rollback()
            logger.exception("Paper follow-up step failed after publishing: %s", label)
            followup_failures.append(label)
            return None

    is_scheduled = bool(scan and scan.scheduled_for is not None)
    should_notify_feishu = settings.feishu_notification_mode != "off"
    if should_notify_feishu and settings.desktop_managed:
        delivery_prefs = read_delivery(settings)
        should_notify_feishu = bool(
            getattr(delivery_prefs, "paper_feishu", True)
            if is_scheduled
            else getattr(delivery_prefs, "manual_scan_feishu", False)
        )
    notification: dict[str, Any] | None = None
    feishu_failed = False
    if should_notify_feishu:
        try:
            notification = notify_single_user_scan_results(session, settings, job_id=job.id)
            if notification and (notification.get("failed") or notification.get("unknown")):
                feishu_failed = True
                if "hint" not in notification:
                    notification = {
                        **notification,
                        "hint": feishu_error_hint(
                            notification.get("error_code"),
                            fallback="部分论文未能推送到飞书，请检查飞书连接状态或稍后重试。",
                        ),
                    }
        except Exception:
            session.rollback()
            logger.exception("Paper follow-up step failed after publishing: 飞书通知")
            feishu_failed = True
            notification = {
                "mode": settings.feishu_notification_mode,
                "sent": 0,
                "skipped": 0,
                "failed": 1,
                "unknown": 0,
                "error": "FeishuNotificationError",
                "hint": feishu_error_hint(
                    None,
                    fallback="飞书推送失败，但论文已同步到工作台，请检查飞书连接状态。",
                ),
            }

    def queue_auto_exports() -> None:
        auto_export_ids = enqueue_auto_must_read_exports(session, settings, job_id=job.id)
        if auto_export_ids:
            session.commit()
            for export_id in auto_export_ids:
                try:
                    run_zotero_export.apply_async(args=[export_id], task_id=export_id, retry=False)
                except (OperationalError, OSError):
                    logger.warning("Zotero queue unavailable for export %s", export_id)
                    mark_export_queue_failed(session, export_id)

    follow_up("Zotero 自动归档", queue_auto_exports)
    push = result.get("push")
    scoped_push = push.get(LOCAL_CHAT) if isinstance(push, dict) else None
    published = scoped_push.get("count", 0) if isinstance(scoped_push, dict) else 0
    candidates = prepared.get("candidates", 0)
    if scan is not None and scan.scheduled_for is not None:
        scheduled_scan = scan
        follow_up(
            "桌面通知",
            lambda: _record_paper_delivery(session, settings, job, scheduled_scan),
        )
    notes = []
    if followup_failures:
        notes.append(f"论文已推送，{'、'.join(followup_failures)}未完成")
    if feishu_failed:
        notes.append("论文已推送，飞书通知未全部送达，可在「推送设置」检查飞书连接")
    if prepared.get("fallback_reason"):
        notes.append(str(prepared["fallback_reason"]))
    if prepared.get("analysis_failures"):
        notes.append(f"{prepared['analysis_failures']} 篇候选未能完成分析，可再次扫描")
    if prepared.get("vision_unavailable"):
        notes.append("部分精读候选的视觉核查服务暂不可用，已自动按摘要速览处理")
    if prepared.get("model_degraded"):
        notes.append("部分论文分析时本地模型波动，已按摘要降级处理")
    if prepared.get("table_target_unconfirmed"):
        notes.append("未能核验研究目标指定的图表读数")
    already_pushed = _as_dict(prepared.get("performance")).get("previously_pushed", 0)
    if not published:
        if not candidates and prepared.get("errors"):
            notes.append("部分文献源或筛选步骤未成功，未得到可用候选")
        elif not candidates and prepared.get("screened_count"):
            notes.append("已找到论文，初筛后没有匹配当前画像的候选")
        elif not candidates and goal:
            notes.append("本次检索和补查未找到符合研究目标的论文")
        elif not candidates:
            notes.append("回溯窗口内没有检索到候选论文")
        elif not prepared.get("prepared"):
            if already_pushed and already_pushed >= candidates:
                notes.append("候选论文已在历史扫描中推送，暂无新增")
            else:
                notes.append("已分析候选论文，暂无达到画像相关性门槛的论文")
        else:
            notes.append("已筛出相关论文，去重和推送资格复核后暂无新增")
    performance = {}
    if scan is not None and "performance" in prepared:
        paper_progress = _as_dict(scan.result.get("papers"))
        performance = {
            "performance": prepared["performance"],
            "first_candidate_seconds": paper_progress.get("first_candidate_seconds"),
        }
    goal_unmet = goal and not published and not prepared.get("prepared") and not already_pushed
    vision_blocked = bool(prepared.get("vision_unavailable")) and (
        bool(prepared.get("table_target_unconfirmed")) or not published
    )
    raw_failed_sources = prepared.get("failed_sources")
    failed_sources_list = (
        [str(src) for src in raw_failed_sources]
        if isinstance(raw_failed_sources, (list, tuple))
        else []
    )
    raw_recovered_sources = prepared.get("recovered_sources")
    recovered_sources_set = (
        {str(src) for src in raw_recovered_sources}
        if isinstance(raw_recovered_sources, (list, tuple, set))
        else set()
    )
    unrecovered_failed_sources = [
        src for src in failed_sources_list if src not in recovered_sources_set
    ]
    sources_incomplete = bool(unrecovered_failed_sources) or (
        bool(failed_sources_list) and not published
    )
    raw_result_errors = result.get("errors")
    unrecovered_errors = [
        err
        for err in (raw_result_errors if isinstance(raw_result_errors, (list, tuple)) else [])
        if not (
            not sources_incomplete
            and isinstance(err, str)
            and err.partition(":")[0].strip() in recovered_sources_set
        )
    ]
    return {
        **({"executed_sources": executed_sources} if scan is not None else {}),
        **({"feishu": notification} if notification is not None else {}),
        "published": published,
        "candidates": candidates,
        "analysis_failures": prepared.get("analysis_failures", 0),
        "paper_errors": prepared.get("paper_errors", []),
        "failed_sources": failed_sources_list,
        **(
            {"source_failure_details": prepared["source_failure_details"]}
            if prepared.get("source_failure_details")
            else {}
        ),
        **performance,
        "retrieval_note": "。".join(notes) or None,
        "status": "partial"
        if goal_unmet or prepared.get("table_target_unconfirmed")
        or unrecovered_errors or vision_blocked
        or prepared.get("model_degraded")
        or sources_incomplete or prepared.get("analysis_failures")
        or followup_failures
        else "completed",
    }


def _record_paper_delivery(session: Session, settings: Settings, job: JobRun, scan: JobRun) -> None:
    from app.services.desktop_delivery import read_delivery, record_notice

    items: list[dict[str, object]] = []
    for rec, paper in session.execute(
        select(MemberRecommendation, Paper).join(Paper, Paper.id == MemberRecommendation.paper_id)
        .where(MemberRecommendation.job_id == job.id, MemberRecommendation.status == "pushed")
        .order_by(MemberRecommendation.score.desc()).limit(20)
    ):
        decision = (rec.combined_evidence or {}).get("decision_snapshot", {}).get("decision", {})
        items.append({
            "id": rec.id, "title": paper.title[:260], "reason": (rec.reason or "")[:280],
            "tier": decision.get("tier"),
        })
    if items:
        deep_reads = sum(item["tier"] == "must_read" for item in items)
        note = f"有 {len(items)} 篇新推荐"
        if deep_reads:
            note += f"，其中 {deep_reads} 篇值得精读"
        record_notice(session, f"papers:{scan.id}", "papers", "论文推送", note,
                      items, desktop=read_delivery(settings).paper_desktop)
        session.commit()


def _scan_news(
    session: Session, settings: Settings, job: JobRun, *, scan: JobRun | None = None,
) -> dict[str, object]:
    from app.services.news_pipeline import NewsPipelineService

    service = NewsPipelineService(session, settings=settings)
    retry_feeds = scan.parameters.get("retry_feeds") if scan else None
    ingest_kwargs: dict[str, Any] = {}
    if isinstance(retry_feeds, (list, set, tuple)) and retry_feeds:
        ingest_kwargs["only_feeds"] = set(retry_feeds)
    ingest = service.ingest(open_id=LOCAL_SCHOLAR, **ingest_kwargs)
    if scan is not None:
        _begin_publication(session, scan, "news")
    result = service.run(job, include_previous_day=True)
    push = result.get("push")
    failed = ingest.get("failed")
    source_failures = len(failed) if isinstance(failed, list) else 0
    return {
        "published": push.get("count", 0) if isinstance(push, dict) else 0,
        "fetched": ingest.get("fetched", 0),
        "source_failures": source_failures,
        "failed_feeds": [
            row["feed_id"] for row in cast(list[dict[str, Any]], ingest.get("feed_results", []))
            if row.get("status") == "failed"
        ],
        "status": "partial" if source_failures or result.get("analysis_failures") else "completed",
    }


def execute_scan(session: Session, settings: Settings, scan_id: str) -> None:
    scan = session.scalar(select(JobRun).where(JobRun.id == scan_id).with_for_update())
    status = scan_status(scan) if scan is not None else ""
    prepared_before = bool(
        scan and status == "prepared" and scan.scheduled_for
        and scan.scheduled_for <= datetime.now(UTC)
    )
    if (
        not settings.single_user_mode
        or scan is None
        or scan.kind != SCAN_KIND
        or scan.chat_id != LOCAL_CHAT
        or (status not in {"queued", "waiting_for_worker"} and not prepared_before)
    ):
        return
    previous = dict(scan.result)
    if prepared_before:
        from app.services.daily_scan import read_preferences

        if not read_preferences(settings).enabled:
            return
        scan.result = {
            **previous,
            "papers": {**_as_dict(previous.get("papers")), "status": "running"},
            "heartbeat_at": _heartbeat_iso(),
        }
    else:
        scan.result = {**previous, "heartbeat_at": _heartbeat_iso()}
    mark_job_running(scan)
    session.commit()

    zone = ZoneInfo(settings.schedule_timezone)
    today = (
        _as_utc(scan.scheduled_for).astimezone(zone).date()
        if scan.scheduled_for is not None
        else datetime.now(zone).date()
    )
    if settings.desktop_managed and scan.parameters.get("include_news", False):
        from app.workers.radar_tasks import run_desktop_news

        try:
            run_desktop_news.apply_async(kwargs={"force": True}, expires=180, retry=False)
        except (OperationalError, OSError):
            logger.warning("Independent subscription refresh was not queued for scan %s", scan_id)
    results: dict[str, Any] = (
        {"plan": previous["plan"]} if prepared_before and "plan" in previous else {}
    )
    selected_phases = _as_str_list(scan.parameters.get("retry_phases"), PHASES)
    for phase, kind in (
        ("papers", "manual_digest"),
        ("news", "manual_news_digest"),
    ):
        if phase not in selected_phases or (phase == "news" and (
            settings.desktop_managed or not scan.parameters.get("include_news", True)
        )):
            results[phase] = {"status": "skipped"}
            continue
        if scan_deadline_reached(scan):
            results[phase] = {"status": "failed", "error": "已达到扫描时间上限，可重新扫描。"}
            continue
        if _cancel_requested(session, scan, lock=True):
            finish_cancelled_scan(session, scan)
            session.commit()
            return
        resume = prepared_before and phase == "papers"
        if resume:
            prepared_job_id = _as_dict(previous.get("papers")).get("prepared_job_id")
            job = (
                session.get(JobRun, prepared_job_id)
                if isinstance(prepared_job_id, str)
                else None
            )
            if job is None:
                mark_job_failed(scan, "找不到已准备的论文批次，请重新扫描。")
                session.commit()
                return
        else:
            job = create_job(
                session, kind, LOCAL_CHAT, digest_date=today, parameters={"scan_id": scan.id}
            )
            mark_job_running(job)
        job_id = job.id
        results[phase] = {"status": "running"}
        results["heartbeat_at"] = _heartbeat_iso()
        scan.result = dict(results)
        session.commit()
        try:
            if phase == "papers":
                results[phase] = (
                    _scan_papers(session, settings, job, scan=scan, prepared_before=True)
                    if resume else _scan_papers(session, settings, job, scan=scan)
                )
            else:
                results[phase] = _scan_news(session, settings, job, scan=scan)
        except Exception as exc:
            session.rollback()
            if _cancel_requested(session, scan, lock=True):
                finish_cancelled_scan(session, scan)
                session.commit()
                return
            logger.exception("Radar scan failed id=%s phase=%s", scan_id, phase)
            active_job_id = _as_dict(scan.result.get(phase)).get("prepared_job_id") or job_id
            child = session.get(JobRun, active_job_id) if isinstance(active_job_id, str) else None
            if child is not None:
                mark_job_failed(child, "Radar scan stage failed")
            results[phase] = {
                "status": "failed",
                "error": "论文扫描失败，请检查模型、文献源和任务日志。"
                if phase == "papers"
                else "资讯扫描失败，请检查模型、订阅源和任务日志。",
            }
            if isinstance(exc, ScanTimeoutError) or scan_deadline_reached(scan):
                results[phase]["error"] = "已达到扫描时间上限，可重新扫描。"
            if failed_sources := _as_dict(scan.result.get(phase)).get("failed_sources"):
                results[phase]["failed_sources"] = failed_sources
            if failure_details := _as_dict(scan.result.get(phase)).get("source_failure_details"):
                results[phase]["source_failure_details"] = failure_details
        if _cancel_requested(session, scan, lock=True):
            finish_cancelled_scan(session, scan)
            session.commit()
            return
        if "plan" in scan.result:
            results["plan"] = scan.result["plan"]
        results["heartbeat_at"] = _heartbeat_iso()
        scan.result = dict(results)
        session.commit()
        if results[phase]["status"] == "prepared":
            return

    if _cancel_requested(session, scan, lock=True):
        finish_cancelled_scan(session, scan)
        session.commit()
        return
    states = {results[phase]["status"] for phase in PHASES} - {"skipped"}
    if states == {"failed"}:
        scan.result = {**(scan.result or {}), **results}
        mark_job_failed(scan, "扫描失败，请查看各阶段的错误。")
    else:
        partial = bool(states) and states != {"completed"}
        mark_job_completed(scan, {**results, "partial": partial})
    session.commit()
