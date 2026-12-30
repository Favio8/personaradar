"""Paper catalog preparation and isolated, resumable full-text review work."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update

from app.core.config import get_settings
from app.db.models import (
    JobPaper,
    JobRun,
    Paper,
    PaperSummary,
)
from app.db.models_paper_insights import PaperDailyUsage, PaperReview, PaperReviewTask
from app.db.session import SessionLocal
from app.services.jobs import create_job, mark_job_completed, mark_job_failed, mark_job_running
from app.services.llm_concurrency import SemaphoreAcquireTimeout
from app.services.single_user import delivery_chats
from app.workers.celery_app import celery_app


@celery_app.task(
    name="research_radar.run_paper_review",
    soft_time_limit=get_settings().paper_review_timeout_seconds + 20,
    time_limit=get_settings().paper_review_timeout_seconds + 60,
    autoretry_for=(SemaphoreAcquireTimeout,),
    retry_kwargs={"max_retries": 40},
    retry_backoff=15,
    retry_backoff_max=60,
)
def run_paper_review(task_id: str, generation: int) -> dict[str, object]:
    from app.services.llm_concurrency import RedisSemaphore
    from app.services.paper_reviews import perform_review

    settings = get_settings()
    if not settings.paper_review_enabled:
        return {"status": "disabled"}
    semaphore = RedisSemaphore(
        redis_url=settings.redis_url,
        key="paper-review:semaphore",
        limit=settings.paper_review_concurrency,
        acquire_timeout=5,
        holder_ttl=settings.paper_review_timeout_seconds + 60,
    )
    with semaphore.slot(), SessionLocal() as session:
        result = perform_review(session, settings, task_id, generation)
        task = session.get(PaperReviewTask, task_id)
        if result.get("status") == "ready" and task is not None and settings.realtime_push_enabled:
            route_reviewed_paper.delay(task.paper_id)
        return result


@celery_app.task(name="research_radar.route_reviewed_paper")
def route_reviewed_paper(paper_id: int) -> dict[str, object]:
    from app.services.paper_discovery import recent_cutoff
    from app.services.pipeline import PipelineService

    settings = get_settings()
    if not settings.paper_review_enabled or not settings.realtime_push_enabled:
        return {"status": "disabled"}
    with SessionLocal() as session:
        paper = session.get(Paper, paper_id)
        if paper is None or paper.published_at < recent_cutoff():
            return {"status": "catalog_only"}
        results = []
        for chat in delivery_chats(session, settings):
            job = create_job(
                session, "paper_review_ready", chat.chat_id, parameters={"paper_id": paper_id}
            )
            session.commit()
            try:
                result = PipelineService(session).route_realtime(job, paper_ids=[paper_id])
                mark_job_completed(job, result)
                session.commit()
                results.append(result)
            except Exception:
                session.rollback()
                current = session.get(JobRun, job.id)
                if current is not None:
                    mark_job_failed(current, "Reviewed-paper routing failed")
                    session.commit()
                raise
        return {"chats": results}


def enqueue_catalog(
    chat_id: str, *, force: bool = False, session: Any | None = None
) -> str:
    settings = get_settings()
    day = datetime.now(ZoneInfo(settings.schedule_timezone)).date()
    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        key = "paper-catalog:" + chat_id + ":" + day.isoformat()
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
        existing = db.scalar(select(JobRun).where(JobRun.dedupe_key == key))
        if existing is not None and not force:
            return existing.id
        job = create_job(db, "paper_discovery", chat_id, dedupe_key=None if force else key)
        db.commit()
        try:
            task = run_paper_discovery.delay(job.id)
        except Exception:
            mark_job_failed(job, "Catalog queue unavailable, retry from the job center")
            db.commit()
            raise
        job.celery_task_id = str(task.id)
        db.commit()
        return job.id


@celery_app.task(name="research_radar.dispatch_paper_catalog")
def dispatch_paper_catalog(*, force: bool = False) -> dict[str, object]:
    settings = get_settings()
    if not settings.paper_discovery_enabled:
        return {"status": "disabled"}
    with SessionLocal() as session:
        chats = [chat.chat_id for chat in delivery_chats(session, settings)]
    job_ids, failed_chats = [], []
    for chat_id in chats:
        try:
            job_ids.append(enqueue_catalog(chat_id, force=force))
        except Exception:
            failed_chats.append(chat_id)
    return {"job_ids": job_ids, "failed_chats": failed_chats}


@celery_app.task(name="research_radar.run_paper_discovery", soft_time_limit=900, time_limit=960)
def run_paper_discovery(job_id: str) -> dict[str, object]:
    from app.db.models_follows import FollowedEntity, FollowGroupBinding, MemberFollow
    from app.services.member_chats import profiles_for_chat
    from app.services.paper_budgets import fingerprint
    from app.services.paper_discovery import catalog_analysis_key, collect_catalog
    from app.services.paper_ingestion import persist_candidate
    from app.services.pipeline import to_member_context
    from app.services.recommendations import initialize_digest_runs
    from app.workers.tasks import analyze_personalized_paper

    settings = get_settings()
    if not settings.paper_discovery_enabled:
        return {"status": "disabled"}
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError("Paper catalog job does not exist")
        if job.status == "completed":
            return job.result
        claimed = session.scalar(
            update(JobRun)
            .where(JobRun.id == job_id, JobRun.status == "pending")
            .values(status="running")
            .returning(JobRun.id)
        )
        if claimed is None:
            session.rollback()
            return {"status": "already_claimed"}
        mark_job_running(job)
        session.commit()
        try:
            candidates, diagnostics = collect_catalog(session, settings, job)
            profiles = profiles_for_chat(session, job.chat_id) if job.chat_id else []
            contexts = [to_member_context(profile, session, settings) for profile in profiles]
            follow_versions = list(
                session.execute(
                    select(
                        MemberFollow.id,
                        MemberFollow.enabled,
                        MemberFollow.updated_at,
                        FollowedEntity.updated_at,
                    )
                    .join(
                        FollowedEntity,
                        FollowedEntity.id == MemberFollow.entity_id,
                    )
                    .where(MemberFollow.open_id.in_([profile.open_id for profile in profiles]))
                    .order_by(MemberFollow.id)
                ).tuples()
            )
            bindings = list(
                session.execute(
                    select(FollowGroupBinding.entity_id, FollowGroupBinding.approved_at)
                    .where(FollowGroupBinding.chat_id == job.chat_id)
                    .order_by(FollowGroupBinding.entity_id)
                ).tuples()
            )
            profile_signature = fingerprint(
                [[context.model_dump() for context in contexts], follow_versions, bindings]
            )
            initialize_digest_runs(
                session,
                job,
                profiles,
                datetime.now(ZoneInfo(settings.schedule_timezone)).date(),
                settings,
            )
            ids = []
            analyze_ids: list[int] = []
            for candidate in candidates:
                try:
                    with session.begin_nested():
                        paper = persist_candidate(session, candidate)
                        if paper.id not in ids:
                            ids.append(paper.id)
                            existing = session.scalar(
                                select(JobPaper).where(
                                    JobPaper.job_id == job_id, JobPaper.paper_id == paper.id
                                )
                            )
                            signatures = (paper.raw or {}).get("catalog_analyses")
                            cached = (
                                signatures.get(job.chat_id)
                                if isinstance(signatures, dict)
                                else None
                            )
                            signature = catalog_analysis_key(paper, profile_signature, settings)
                            summary_exists = (
                                session.scalar(
                                    select(PaperSummary.id).where(PaperSummary.paper_id == paper.id)
                                )
                                is not None
                            )
                            needs_analysis = not summary_exists or cached != signature
                            if (
                                needs_analysis
                                and len(analyze_ids) < settings.discovery_llm_shortlist_limit
                            ):
                                if existing is None:
                                    session.add(JobPaper(job_id=job_id, paper_id=paper.id))
                                analyze_ids.append(paper.id)
                except ValueError as exc:
                    diagnostics.append({"provider": candidate.source, "reason": str(exc)})
            job.result = {
                "paper_ids": ids,
                "analyze_ids": analyze_ids,
                "profile_signature": profile_signature,
                "analysis_cached_or_catalog_only": len(ids) - len(analyze_ids),
                "diagnostics": diagnostics,
                "heartbeat_at": datetime.now(UTC).isoformat(),
            }
            session.commit()
            for paper_id in analyze_ids:
                analyze_personalized_paper.delay(job.id, paper_id)
            if analyze_ids:
                finish_paper_discovery.apply_async(args=[job.id], countdown=30)
            else:
                mark_job_completed(job, job.result)
                session.commit()
            return {"paper_ids": ids, "diagnostics": diagnostics}
        except Exception:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if current.status in {"cancel_requested", "cancelled"}:
                    from app.workers.tasks import _cancel_job

                    return _cancel_job(session, job_id)
                mark_job_failed(current, "Paper catalog discovery failed")
                session.commit()
            raise


@celery_app.task(name="research_radar.finish_paper_discovery")
def finish_paper_discovery(job_id: str) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None or job.status != "running":
            return {"status": "finished"}
        states = list(session.scalars(select(JobPaper.status).where(JobPaper.job_id == job_id)))
        result = {
            **job.result,
            "completed": states.count("completed"),
            "failed": states.count("failed"),
            "heartbeat_at": datetime.now(UTC).isoformat(),
        }
        if all(state in {"completed", "failed"} for state in states):
            mark_job_completed(job, result)
        elif job.started_at and job.started_at < datetime.now(UTC) - timedelta(hours=1):
            mark_job_failed(job, "Catalog analysis exceeded its execution window")
        else:
            job.result = result
            finish_paper_discovery.apply_async(args=[job_id], countdown=30)
        session.commit()
        return result


@celery_app.task(name="research_radar.reconcile_paper_reviews")
def reconcile_paper_reviews() -> dict[str, object]:
    from app.services.direction_evidence import has_relevant_member
    from app.services.paper_reviews import enqueue_review, model_configuration

    settings = get_settings()
    if not settings.paper_review_enabled:
        return {"status": "disabled"}
    now = datetime.now(UTC)
    today = now.astimezone(ZoneInfo(settings.schedule_timezone)).date()
    dispatched = 0
    with SessionLocal() as session:
        used_today = (
            session.scalar(
                select(PaperDailyUsage.count).where(
                    PaperDailyUsage.purpose == "paper_review", PaperDailyUsage.usage_date == today
                )
            )
            or 0
        )
        daily_available = (
            settings.paper_review_daily_attempts == 0
            or used_today < settings.paper_review_daily_attempts
        )
        tasks = list(
            session.scalars(
                select(PaperReviewTask)
                .outerjoin(PaperReview, PaperReview.id == PaperReviewTask.review_id)
                .where(
                    or_(
                        PaperReviewTask.status.in_(
                            [
                                "queued",
                                "fetching",
                                "reviewing",
                                "budget_paused",
                                "waiting_relevance",
                                "stale",
                            ]
                        ),
                        and_(
                            PaperReviewTask.status == "ready",
                            or_(
                                PaperReviewTask.review_id.is_(None),
                                PaperReview.model.not_in(
                                    [settings.openai_model, settings.fallback_openai_model]
                                ),
                                PaperReview.rule_version != settings.paper_review_rule_version,
                                PaperReview.usage["model_configuration"].astext.is_(None),
                                PaperReview.usage["model_configuration"].astext
                                != model_configuration(settings),
                            ),
                        ),
                    )
                )
                .order_by(PaperReviewTask.updated_at)
                .limit(100)
            )
        )
        for task in tasks:
            paper = session.get(Paper, task.paper_id)
            if paper is None:
                continue
            expired = task.updated_at < now - timedelta(
                seconds=settings.paper_review_timeout_seconds
            )
            retry = task.status in {"stale", "ready", "waiting_relevance"} or (
                task.status == "budget_paused"
                and (
                    (task.error_code == "budget_paused" and daily_available)
                    or (
                        task.error_code == "review_call_limit"
                        and settings.paper_review_max_calls == 0
                    )
                )
            )
            if task.status in {"fetching", "reviewing"} and expired:
                task.status = "failed"
                task.error_code = "worker_timeout"
                task.error = "评审任务中断或超时，可重试"
                session.commit()
            elif retry or task.status == "queued":
                if task.requested_by is None and not has_relevant_member(session, paper, settings):
                    task.status = "waiting_relevance"
                    task.error_code = "relevance_not_qualified"
                    task.error = "原始相关性未达到推荐门槛，等待匹配更新后继续评审"
                    task.celery_task_id = None
                    session.commit()
                    continue
                if task.status == "queued" and expired:
                    task.celery_task_id = None
                enqueue_review(session, paper, settings, retry=retry)
                dispatched += 1
    return {"dispatched": dispatched}
