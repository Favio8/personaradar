"""Durable status for scans started from the personal workspace."""

import hashlib
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redis import get_redis
from app.db.models import JobRun, JobStatus, MemberRecommendation, Paper, ProfileEvent
from app.schemas.llm import GoalPlan
from app.services.jobs import create_job, mark_job_completed, mark_job_failed, mark_job_running
from app.services.llm_service import LlmService
from app.services.member_chats import profile_for_open_id
from app.services.paper_budgets import fingerprint as cache_fingerprint
from app.services.profile_learning import empty_profile_data
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
SCAN_KIND = "radar_scan"
QUEUE_TIMEOUT = 600
SCAN_TIMEOUT = 1500
PHASES = ("papers", "news")
ACTIVE_SCAN_STATES = {"queued", "waiting_for_worker", "running", "prepared"}


def scan_deadline_reached(scan: JobRun) -> bool:
    return bool(
        scan.started_at and datetime.now(UTC) - scan.started_at >= timedelta(seconds=SCAN_TIMEOUT)
    )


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


def scan_status(job: JobRun) -> str:
    now = datetime.now(UTC)
    if job.status == JobStatus.PENDING:
        wait = now - job.created_at
        if wait >= timedelta(seconds=QUEUE_TIMEOUT):
            return "expired"
        return "waiting_for_worker" if wait >= timedelta(seconds=45) else "queued"
    papers = (job.result or {}).get("papers")
    if (
        job.status == JobStatus.RUNNING and isinstance(papers, dict)
        and papers.get("status") == "prepared"
    ):
        zone = ZoneInfo(job.parameters.get("schedule_timezone", "Asia/Shanghai"))
        if (
            job.scheduled_for
            and job.scheduled_for.astimezone(zone).date() < now.astimezone(zone).date()
        ):
            return "expired"
        return "prepared"
    if (
        job.status == JobStatus.RUNNING
        and job.started_at
        and now - job.started_at >= timedelta(seconds=SCAN_TIMEOUT + 60)
    ):
        return "expired"
    if job.status == JobStatus.COMPLETED and (job.result or {}).get("partial"):
        return "partial"
    return job.status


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
    for phase in PHASES:
        saved = job.result.get(phase)
        default = (
            "skipped"
            if phase == "news" and not job.parameters.get("include_news", True)
            else "queued"
        )
        phases[phase] = dict(saved) if isinstance(saved, dict) else {"status": default}
        if phase in live_progress:
            phases[phase]["progress"] = live_progress[phase]
    return {
        "id": job.id,
        "goal": job.parameters.get("goal", ""),
        "input_version": cast(dict[str, Any], job.parameters.get("profile_snapshot", {})).get(
            "input_version"
        ),
        "plan": job.result.get("plan"),
        "status": status,
        "created_at": job.created_at,
        "scheduled_for": job.scheduled_for,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "phases": phases,
        "error": error,
    }


def find_scan(session: Session, account_id: int, scan_id: str | None = None) -> JobRun | None:
    query = select(JobRun).where(
        JobRun.kind == SCAN_KIND,
        JobRun.chat_id == LOCAL_CHAT,
        JobRun.parameters["owner_account_id"].as_integer() == account_id,
    )
    if scan_id is not None:
        query = query.where(JobRun.id == scan_id)
    return session.scalar(query.order_by(JobRun.created_at.desc(), JobRun.id.desc()).limit(1))


def request_scan(
    session: Session,
    account_id: int,
    *,
    goal: str | None = None,
    include_news: bool = True,
    profile_snapshot: dict[str, Any] | None = None,
    scheduled_for: datetime | None = None,
    dedupe_key: str | None = None,
) -> tuple[JobRun, bool]:
    norm_goal = normalize_goal(goal)
    lock_workspace_scans(session)
    latest = find_scan(session, account_id)
    if latest and scan_status(latest) in ACTIVE_SCAN_STATES:
        active_goal = normalize_goal(str(latest.parameters.get("goal") or ""))
        if active_goal == norm_goal and include_news == latest.parameters.get("include_news", True):
            return latest, False
        raise ScanGoalConflictError(active_scan_id=latest.id, active_goal=active_goal)
    job = create_job(
        session,
        SCAN_KIND,
        LOCAL_CHAT,
        parameters={
            "owner_account_id": account_id,
            "goal": norm_goal,
            "include_news": include_news,
            "profile_snapshot": profile_snapshot or {},
        },
        scheduled_for=scheduled_for,
        dedupe_key=dedupe_key,
    )
    job.celery_task_id = job.id
    return job, True


def _scan_papers(
    session: Session, settings: Settings, job: JobRun, *, scan: JobRun | None = None,
    prepared_before: bool = False,
) -> dict[str, object]:
    from app.services.desktop_delivery import read_delivery
    from app.services.pipeline import PipelineService
    from app.services.single_user_feishu import notify_single_user_scan_results
    from app.services.zotero_export import enqueue_auto_must_read_exports, mark_export_queue_failed
    from app.workers.radar_tasks import run_zotero_export
    from app.workers.tasks import personalized_lock_key

    lock = get_redis().lock(
        personalized_lock_key(LOCAL_CHAT), timeout=SCAN_TIMEOUT, blocking_timeout=25
    )
    if not lock.acquire():
        raise RuntimeError("Another paper job owns the workspace")
    try:
        goal = str(scan.parameters.get("goal") or "") if scan else ""
        pipeline_settings = settings.model_copy(update={"personalized_digest_mode": "enabled"})
        executed_sources: list[str] = []
        snapshot = cast(dict[str, Any], scan.parameters.get("profile_snapshot", {})) if scan else {}
        profile_version = str(snapshot.get("input_version") or "")
        constraints_version = str(snapshot.get("constraints_version") or "")
        direction_ids = (
            set(read_delivery(settings).paper_directions) if scan and scan.scheduled_for else set()
        )
        if prepared_before:
            if set(job.parameters.get("delivery_direction_ids", [])) != direction_ids:
                raise RuntimeError("Scheduled paper directions changed after preparation")
            service = PipelineService(session, pipeline_settings)
            prepared = dict(job.result)
            plan = scan.result.get("plan") if scan else None
            if isinstance(plan, dict):
                executed_sources = plan.get("executed_sources", [])
        elif scan is not None:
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
            llm = LlmService(settings)
            planning = time.monotonic()
            key = (
                cache_fingerprint(
                    [
                        "personal-search-plan-v1",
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
            cached = None
            if key:
                cached = session.scalar(
                    select(JobRun.result["plan"])
                    .where(
                        JobRun.kind == SCAN_KIND,
                        JobRun.chat_id == LOCAL_CHAT,
                        JobRun.id != scan.id,
                        JobRun.created_at >= datetime.now(UTC) - timedelta(hours=8),
                        JobRun.result["plan"]["cache_key"].as_string() == key,
                    )
                    .order_by(JobRun.created_at.desc())
                    .limit(1)
                )
            if isinstance(cached, dict):
                try:
                    cached = GoalPlan.model_validate(
                        {name: cached[name] for name in GoalPlan.model_fields if name in cached}
                    )
                except ValueError:
                    cached = None
            plan = cached if isinstance(cached, GoalPlan) else llm.plan_goal_search(goal, snapshot)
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
            scan.result = {**scan.result, "plan": plan_record}
            session.commit()
            service = PipelineService(
                session,
                pipeline_settings,
                llm_service=llm,
                cancel_check=lambda: scan_deadline_reached(scan),
            )

            def show_progress(details: dict[str, Any]) -> None:
                previous_papers = scan.result.get("papers") or {}
                stage = {**previous_papers, **details, "status": "running"}
                if details.get("previews") and "first_candidate_seconds" not in previous_papers:
                    stage["first_candidate_seconds"] = round(time.monotonic() - planning, 2)
                scan.result = {**scan.result, "papers": stage}
                session.commit()

            prepared = service.prepare(
                job,
                goal_plan=plan,
                evaluate_decisions=True,
                profile_version=profile_version,
                constraints_version=constraints_version,
                **({"delivery_direction_ids": direction_ids} if direction_ids else {}),
                **({"workspace_progress": show_progress} if settings.desktop_managed else {}),
            )
            source = str(prepared.get("candidate_source", ""))
            if source.startswith("goal_plan:"):
                executed_sources = source.removeprefix("goal_plan:").split(",")
            scan.result = {
                **scan.result,
                "plan": {**plan_record, "executed_sources": executed_sources},
            }
            session.commit()
        else:
            service = PipelineService(session, pipeline_settings)
            prepared = service.prepare(
                job, evaluate_decisions=True, profile_version=profile_version
            )
        if scan and scan.scheduled_for:
            from app.services.daily_scan import local_occurrence, read_preferences

            now = datetime.now(UTC)
            prefs = read_preferences(settings)
            slot = local_occurrence(now, settings, prefs)
            if (
                not prefs.enabled
                or scan.scheduled_for.astimezone(slot.tzinfo).date() != slot.date()
            ):
                return {"status": "skipped", "retrieval_note": "定时论文计划已关闭或已跨日。"}
            scan.scheduled_for = slot
            if now < slot:
                paper_progress = scan.result.get("papers") or {}
                return {
                    "status": "prepared", "prepared_job_id": job.id,
                    "candidates": prepared.get("candidates", 0),
                    "first_candidate_seconds": paper_progress.get("first_candidate_seconds"),
                    "performance": prepared.get("performance"),
                    "retrieval_note": "论文已准备，等待设定时间推送。",
                }
        result = service.push(job, prepared)
        notification = (
            notify_single_user_scan_results(session, settings, job_id=job.id)
            if settings.feishu_notification_mode != "off"
            else None
        )
    finally:
        lock.release()
    auto_export_ids = enqueue_auto_must_read_exports(session, settings, job_id=job.id)
    if auto_export_ids:
        session.commit()
        for export_id in auto_export_ids:
            try:
                run_zotero_export.apply_async(args=[export_id], task_id=export_id, retry=False)
            except (OperationalError, OSError):
                logger.warning("Zotero queue unavailable for export %s", export_id)
                mark_export_queue_failed(session, export_id)
    push = result.get("push")
    scoped_push = push.get(LOCAL_CHAT) if isinstance(push, dict) else None
    published = scoped_push.get("count", 0) if isinstance(scoped_push, dict) else 0
    candidates = prepared.get("candidates", 0)
    if scan is not None and scan.scheduled_for is not None:
        _record_paper_delivery(session, settings, job, scan)
    notes = []
    if prepared.get("fallback_reason"):
        notes.append(str(prepared["fallback_reason"]))
    if prepared.get("analysis_failures"):
        notes.append(f"{prepared['analysis_failures']} 篇候选未能完成分析，可再次扫描")
    if prepared.get("vision_unavailable"):
        notes.append("部分精读候选的视觉核查服务暂不可用")
    if not published:
        if not candidates and prepared.get("errors"):
            notes.append("部分文献源或筛选步骤未成功，未得到可用候选")
        elif not candidates and prepared.get("screened_count"):
            notes.append("已找到论文，初筛后没有匹配当前画像的候选")
        elif not candidates:
            notes.append("回溯窗口内没有检索到候选论文")
        elif not prepared.get("prepared"):
            notes.append("已分析候选论文，暂无达到画像相关性门槛的论文")
        else:
            notes.append("已筛出相关论文，去重和推送资格复核后暂无新增")
    performance = {}
    if scan is not None and "performance" in prepared:
        paper_progress = scan.result.get("papers") or {}
        performance = {
            "performance": prepared["performance"],
            "first_candidate_seconds": paper_progress.get("first_candidate_seconds"),
        }
    return {
        **({"executed_sources": executed_sources} if scan is not None else {}),
        **({"feishu": notification} if notification is not None else {}),
        "published": published,
        "candidates": candidates,
        "analysis_failures": prepared.get("analysis_failures", 0),
        "paper_errors": prepared.get("paper_errors", []),
        **performance,
        "retrieval_note": "。".join(notes) or None,
        "status": "partial"
        if result.get("errors") or prepared.get("vision_unavailable")
        or (notification and (notification["failed"] or notification["unknown"]))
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


def _scan_news(session: Session, settings: Settings, job: JobRun) -> dict[str, object]:
    from app.services.news_pipeline import NewsPipelineService

    service = NewsPipelineService(session, settings=settings)
    ingest = service.ingest(open_id=LOCAL_SCHOLAR)
    result = service.run(job, include_previous_day=True)
    push = result.get("push")
    failed = ingest.get("failed")
    source_failures = len(failed) if isinstance(failed, list) else 0
    return {
        "published": push.get("count", 0) if isinstance(push, dict) else 0,
        "fetched": ingest.get("fetched", 0),
        "source_failures": source_failures,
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
        scan.result = {**previous, "papers": {**previous["papers"], "status": "running"}}
    mark_job_running(scan)
    session.commit()

    today = datetime.now(ZoneInfo(settings.schedule_timezone)).date()
    if settings.desktop_managed and scan.parameters.get("include_news", False):
        from app.workers.radar_tasks import run_desktop_news

        try:
            run_desktop_news.apply_async(kwargs={"force": True}, expires=180, retry=False)
        except (OperationalError, OSError):
            logger.warning("Independent subscription refresh was not queued for scan %s", scan_id)
    results: dict[str, Any] = (
        {"plan": previous["plan"]} if prepared_before and "plan" in previous else {}
    )
    for phase, kind in (
        ("papers", "manual_digest"),
        ("news", "manual_news_digest"),
    ):
        if phase == "news" and (
            settings.desktop_managed or not scan.parameters.get("include_news", True)
        ):
            results[phase] = {"status": "skipped"}
            continue
        if scan_deadline_reached(scan):
            results[phase] = {"status": "failed", "error": "已达到扫描时间上限，可重新扫描。"}
            continue
        resume = prepared_before and phase == "papers"
        if resume:
            job = session.get(JobRun, previous["papers"]["prepared_job_id"])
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
        scan.result = dict(results)
        session.commit()
        try:
            if phase == "papers":
                results[phase] = (
                    _scan_papers(session, settings, job, scan=scan, prepared_before=True)
                    if resume else _scan_papers(session, settings, job, scan=scan)
                )
            else:
                results[phase] = _scan_news(session, settings, job)
        except Exception:
            logger.exception("Radar scan failed id=%s phase=%s", scan_id, phase)
            session.rollback()
            child = session.get(JobRun, job_id)
            if child is not None:
                mark_job_failed(child, "Radar scan stage failed")
            results[phase] = {
                "status": "failed",
                "error": "论文扫描失败，请检查模型、文献源和任务日志。"
                if phase == "papers"
                else "资讯扫描失败，请检查模型、订阅源和任务日志。",
            }
            if scan_deadline_reached(scan):
                results[phase]["error"] = "已达到扫描时间上限，可重新扫描。"
        if "plan" in scan.result:
            results["plan"] = scan.result["plan"]
        scan.result = dict(results)
        session.commit()
        if results[phase]["status"] == "prepared":
            return

    states = {results[phase]["status"] for phase in PHASES} - {"skipped"}
    if states == {"failed"}:
        mark_job_failed(scan, "扫描失败，请查看各阶段的错误。")
    else:
        mark_job_completed(scan, {**results, "partial": states != {"completed"}})
    session.commit()
