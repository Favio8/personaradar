"""Durable portal searches and explicitly submitted material work."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.core.config import get_settings
from app.db.models import JobRun
from app.db.models_research_updates import MaterialRecommendationCandidate
from app.db.session import SessionLocal
from app.services.jobs import JobCancelledError, mark_job_completed, mark_job_failed
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)
JOB_TASKS = {
    "member_paper_search": "research_radar.run_member_paper_search",
    "material_candidate": "research_radar.run_material_candidate",
    "material_paper_analysis": "research_radar.run_material_analysis",
}


def dispatch_research_job(job_id: str) -> bool:
    with SessionLocal() as session:
        job = session.scalar(select(JobRun).where(JobRun.id == job_id).with_for_update())
        if job is None or job.status != "pending" or job.celery_task_id:
            return False
        task_name = JOB_TASKS.get(job.kind)
        if task_name is None:
            return False
        try:
            result = celery_app.signature(task_name, args=[job.id]).apply_async()
        except Exception as exc:
            logger.warning("Research dispatch deferred job=%s error=%s", job.id, type(exc).__name__)
            return False
        job.celery_task_id = str(result.id)
        session.commit()
        return True


def _run(job_id: str, kind: str) -> dict[str, object]:
    settings = get_settings()
    enabled = (
        settings.member_search_available
        if kind == "member_paper_search"
        else settings.material_candidates_enabled
    )
    if not enabled:
        return {"status": "disabled"}
    with SessionLocal() as session:
        claimed = session.scalar(
            update(JobRun)
            .where(JobRun.id == job_id, JobRun.kind == kind, JobRun.status == "pending")
            .values(status="running", started_at=datetime.now(UTC), error=None, progress=1)
            .returning(JobRun.id)
        )
        session.commit()
        if claimed is None:
            return {"status": "already_claimed"}
        job = session.get(JobRun, job_id, populate_existing=True)
        assert job is not None
        try:
            if kind == "member_paper_search":
                from app.services.member_paper_search import run_search

                result = run_search(session, settings, job)
            elif kind == "material_candidate":
                from app.services.material_candidates import process_candidate

                result = process_candidate(session, settings, job)
            else:
                from app.db.models import MemberProfile, Paper
                from app.services.material_candidates import (
                    analysis_job_allowed,
                    paper_candidate_allowed,
                )
                from app.services.pipeline import PipelineService

                profile = session.get(MemberProfile, int(str(job.parameters["member_profile_id"])))
                paper = session.get(Paper, int(str(job.parameters["paper_id"])))
                if (
                    profile is None
                    or paper is None
                    or not paper_candidate_allowed(session, paper, profile, settings)
                    or not analysis_job_allowed(session, job)
                ):
                    result = {"status": "scope_changed"}
                else:
                    analysis_job = job
                    result = PipelineService(
                        session,
                        settings=settings,
                        cancel_check=lambda: not analysis_job_allowed(session, analysis_job),
                    ).analyze_personalized_paper(job, paper.id)
            mark_job_completed(job, {**job.result, **result})
            session.commit()
            return result
        except JobCancelledError:
            session.rollback()
            job = session.get(JobRun, job_id, populate_existing=True)
            assert job is not None
            result = {"status": "scope_changed"}
            mark_job_completed(job, {**job.result, **result})
            session.commit()
            return result
        except Exception as exc:
            session.rollback()
            job = session.get(JobRun, job_id, populate_existing=True)
            assert job is not None
            message = (
                str(exc)
                if isinstance(exc, ValueError)
                else f"任务处理暂未完成（{type(exc).__name__}）"
            )
            mark_job_failed(job, message)
            if kind == "material_candidate":
                origin = session.get(
                    MaterialRecommendationCandidate, str(job.parameters["candidate_id"])
                )
                if (
                    origin
                    and origin.generation == job.parameters["generation"]
                    and origin.status != "withdrawn"
                ):
                    origin.status, origin.error = (
                        "needs_info" if isinstance(exc, ValueError) else "failed",
                        message,
                    )
            session.commit()
            logger.warning("Research job failed id=%s error=%s", job_id, type(exc).__name__)
            return {"status": "failed", "error": message}


@celery_app.task(name="research_radar.run_member_paper_search", soft_time_limit=900, time_limit=960)
def run_member_paper_search(job_id: str) -> dict[str, object]:
    return _run(job_id, "member_paper_search")


@celery_app.task(name="research_radar.run_material_candidate", soft_time_limit=900, time_limit=960)
def run_material_candidate(job_id: str) -> dict[str, object]:
    return _run(job_id, "material_candidate")


@celery_app.task(name="research_radar.run_material_analysis", soft_time_limit=900, time_limit=960)
def run_material_analysis(job_id: str) -> dict[str, object]:
    return _run(job_id, "material_paper_analysis")


@celery_app.task(name="research_radar.reconcile_research_updates")
def reconcile_research_updates() -> dict[str, object]:
    from app.services.material_candidates import create_analysis_jobs

    settings = get_settings()
    now = datetime.now(UTC)
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(JobRun).where(
                    JobRun.kind.in_(JOB_TASKS), JobRun.status.in_(["pending", "running"])
                )
            )
        )
        ids = []
        for job in rows:
            if job.status == "running":
                if not job.started_at or job.started_at > now - timedelta(minutes=20):
                    continue
                job.status, job.celery_task_id, job.started_at = "pending", None, None
            elif job.created_at < now - timedelta(minutes=5):
                job.celery_task_id = None
            ids.append(job.id)
        session.commit()
        if settings.material_candidates_enabled:
            for origin in session.scalars(
                select(MaterialRecommendationCandidate).where(
                    MaterialRecommendationCandidate.status == "ready",
                    MaterialRecommendationCandidate.paper_id.is_not(None),
                )
            ):
                create_analysis_jobs(session, settings, origin)
    dispatched = sum(dispatch_research_job(job_id) for job_id in ids)
    return {"dispatched": dispatched}
