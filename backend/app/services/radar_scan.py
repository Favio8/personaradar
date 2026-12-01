"""Durable status for scans started from the personal workspace."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redis import get_redis
from app.db.models import JobRun, JobStatus
from app.services.jobs import create_job, mark_job_completed, mark_job_failed, mark_job_running
from app.services.news_pipeline import NewsPipelineService
from app.services.pipeline import PipelineService
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
SCAN_KIND = "radar_scan"
QUEUE_TIMEOUT = 600
SCAN_TIMEOUT = 1500
PHASES = ("papers", "news")


def scan_status(job: JobRun) -> str:
    now = datetime.now(UTC)
    if job.status == JobStatus.PENDING:
        wait = now - job.created_at
        if wait >= timedelta(seconds=QUEUE_TIMEOUT):
            return "expired"
        return "waiting_for_worker" if wait >= timedelta(seconds=45) else "queued"
    if (
        job.status == JobStatus.RUNNING
        and job.started_at
        and now - job.started_at >= timedelta(seconds=SCAN_TIMEOUT + 60)
    ):
        return "expired"
    if job.status == JobStatus.COMPLETED and job.result.get("partial"):
        return "partial"
    return job.status


def scan_payload(job: JobRun) -> dict[str, object]:
    status = scan_status(job)
    error = job.error
    if status == "expired":
        error = "扫描超时，请确认任务 Worker 正在运行后重试。"
    return {
        "id": job.id,
        "status": status,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "phases": {phase: job.result.get(phase, {"status": "queued"}) for phase in PHASES},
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


def request_scan(session: Session, account_id: int) -> tuple[JobRun, bool]:
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(SCAN_KIND, 0))))
    latest = find_scan(session, account_id)
    if latest and scan_status(latest) in {"queued", "waiting_for_worker", "running"}:
        return latest, False
    job = create_job(session, SCAN_KIND, LOCAL_CHAT, parameters={"owner_account_id": account_id})
    job.celery_task_id = job.id
    return job, True


def _scan_papers(session: Session, settings: Settings, job: JobRun) -> dict[str, object]:
    from app.workers.tasks import personalized_lock_key

    lock = get_redis().lock(
        personalized_lock_key(LOCAL_CHAT), timeout=SCAN_TIMEOUT, blocking_timeout=25
    )
    if not lock.acquire():
        raise RuntimeError("Another paper job owns the workspace")
    try:
        service = PipelineService(
            session, settings.model_copy(update={"personalized_digest_mode": "enabled"})
        )
        result = service.push(job, service.prepare(job))
    finally:
        lock.release()
    push = result.get("push")
    scoped_push = push.get(LOCAL_CHAT) if isinstance(push, dict) else None
    return {
        "published": scoped_push.get("count", 0) if isinstance(scoped_push, dict) else 0,
        "candidates": result.get("candidates", 0),
        "status": "partial" if result.get("errors") else "completed",
    }


def _scan_news(session: Session, settings: Settings, job: JobRun) -> dict[str, object]:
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
    if (
        not settings.single_user_mode
        or scan is None
        or scan.kind != SCAN_KIND
        or scan.chat_id != LOCAL_CHAT
        or scan_status(scan) not in {"queued", "waiting_for_worker"}
    ):
        return
    mark_job_running(scan)
    session.commit()

    today = datetime.now(ZoneInfo(settings.schedule_timezone)).date()
    results: dict[str, Any] = {}
    for phase, kind, runner in (
        ("papers", "manual_digest", _scan_papers),
        ("news", "manual_news_digest", _scan_news),
    ):
        job = create_job(
            session, kind, LOCAL_CHAT, digest_date=today, parameters={"scan_id": scan.id}
        )
        mark_job_running(job)
        job_id = job.id
        results[phase] = {"status": "running"}
        scan.result = dict(results)
        session.commit()
        try:
            results[phase] = runner(session, settings, job)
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
        scan.result = dict(results)
        session.commit()

    states = {results[phase]["status"] for phase in PHASES}
    if states == {"failed"}:
        mark_job_failed(scan, "论文和资讯扫描均失败。")
    else:
        mark_job_completed(scan, {**results, "partial": states != {"completed"}})
    session.commit()
