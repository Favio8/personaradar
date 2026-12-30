import logging
from datetime import UTC, date, datetime, timedelta
from typing import NoReturn
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from celery import Task, chord, group
from celery.exceptions import SoftTimeLimitExceeded
from redis import Redis
from redis.exceptions import LockError
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import (
    FeishuChat,
    JobPaper,
    JobRun,
    JobStatus,
    MemberDigestRun,
    MemberProfile,
    NightQueue,
    ProfileEvent,
    PushLog,
    SupervisorWeeklyReport,
)
from app.db.session import SessionLocal
from app.services.feishu_service import FeishuService
from app.services.jobs import (
    JobCancelledError,
    create_job,
    mark_job_cancelled,
    mark_job_completed,
    mark_job_failed,
)
from app.services.news_pipeline import (
    NEWS_JOB_KINDS,
    news_content_date,
    news_dedupe_key,
)
from app.services.pipeline import PipelineService
from app.services.single_user import delivery_chats, is_local_delivery
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

# Per-kind floor timeouts strictly above Celery task time_limit (with buffer)
# so healthy long-running jobs without frequent heartbeats are never killed mid-flight.
_KIND_MIN_TIMEOUT_MINUTES: dict[str, int] = {
    "daily_digest": 35,
    "feishu_digest": 35,
    "feishu_search": 35,
    "feishu_test_digest": 35,
    "manual_digest": 35,
    "retry_daily_digest": 35,
    "scheduled_prepare": 35,
    "manual_member_digest": 35,
    "continuous_ingest": 25,
    "news_digest": 25,
    "manual_news_digest": 25,
    "manual_reanalyze": 25,
    "paper_discovery": 25,
    "member_paper_search": 25,
    "material_candidate": 25,
    "material_paper_analysis": 25,
}
_TERMINAL_JOB_STATUSES = frozenset(
    {JobStatus.COMPLETED.value, JobStatus.FAILED.value, JobStatus.CANCELLED.value}
)
_RESEARCH_RECONCILED_KINDS = frozenset(
    {"member_paper_search", "material_candidate", "material_paper_analysis"}
)


def _redis(decode_responses: bool = False) -> Redis:
    return get_redis(decode_responses=decode_responses)


def cancellation_key(job_id: str) -> str:
    return f"research-radar:job-cancel:{job_id}"


def cancellation_requested(job_id: str) -> bool:
    return bool(_redis().exists(cancellation_key(job_id)))


def personalized_lock_key(chat_id: str) -> str:
    return f"research-radar:personalized:{chat_id}"


# Atomically delete the lock only if its value still matches our job id,
# so a slow worker never releases a lock that has since been reacquired by another job.
_RELEASE_LOCK_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
else
    return 0
end
"""


def _release_personalized_slot(chat_id: str | None, job_id: str) -> None:
    if not chat_id:
        return
    redis = _redis(decode_responses=True)
    key = personalized_lock_key(chat_id)
    redis.eval(_RELEASE_LOCK_SCRIPT, 1, key, job_id)


def _cancel_job(session: Session, job_id: str) -> dict[str, object]:
    session.rollback()
    current = session.get(JobRun, job_id)
    if current is not None:
        mark_job_cancelled(current)
        session.commit()
    return {"cancelled": True}


def daily_dedupe_key(chat_id: str, digest_date: date) -> str:
    return f"daily:{chat_id}:{digest_date.isoformat()}"


def uses_daily_dedupe(kind: str, query: str | None, chat_id: str | None) -> bool:
    return query is None and kind == "feishu_digest" and bool(chat_id)


def should_catchup_failed_daily(
    status: str,
    result: dict[str, object],
    *,
    now: datetime,
    push_at: datetime,
) -> bool:
    if now < push_at:
        return False
    if result.get("push") or result.get("catchup_retry_at"):
        return False
    return status == JobStatus.FAILED.value


def candidate_paper_ids_from_job(job: JobRun | None) -> list[int]:
    if job is None or not isinstance(job.result, dict):
        return []
    chats = job.result.get("chats")
    if not isinstance(chats, dict):
        return []
    payload = chats.get(job.chat_id or "")
    if not isinstance(payload, dict) and chats:
        first: object = next(iter(chats.values()), {})
        payload = first if isinstance(first, dict) else {}
    if not isinstance(payload, dict):
        return []
    raw = payload.get("candidate_paper_ids") or payload.get("paper_ids") or []
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for item in raw:
        if isinstance(item, int) and not isinstance(item, bool):
            ids.append(item)
    return ids


def _string_list(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _integer(value: object) -> int:
    return value if isinstance(value, int) else 0


def empty_result_message(result: dict[str, object]) -> str:
    retry_errors = _string_list(result.get("retry_errors", []))
    candidates = _integer(result.get("candidates", 0))
    prepared = _integer(result.get("prepared", 0))
    errors = _string_list(result.get("errors", []))
    candidate_source = str(result.get("candidate_source", ""))
    fallback_reason = str(result.get("fallback_reason") or "")
    if any("HTTP 429" in error for error in retry_errors):
        return "arXiv 接口刚刚触发限流，重试后仍未返回论文。任务已记录，请稍后再试。"
    if any("HTTP 503" in error for error in retry_errors):
        return "arXiv 接口当前不可用，重试后仍未返回论文。任务已记录，请稍后再试。"
    if candidates == 0:
        if candidate_source == "arxiv_rss":
            return "arXiv RSS 当前没有新的公告论文。系统已尝试补充搜索，请稍后再试。"
        if candidate_source == "arxiv_search_fallback" and fallback_reason:
            return (
                "arXiv RSS 未能提供候选，系统已回退关键词搜索，但仍没有结果。"
                f"回退原因：{fallback_reason[:200]}"
            )
        return "arXiv 在最近 7 天没有返回候选论文。请检查检索词，或换用更宽泛的英文主题。"
    if prepared == 0 and errors:
        return "找到了候选论文，但摘要或匹配分析全部失败。任务已记录，请稍后重试。"
    return "候选论文均未达到推送阈值，或此前已经推送过。可以补充研究方向或换一个搜索词。"


def terminal_failure_message(error: Exception) -> str:
    message = str(error)
    if "timed out" in message.casefold() or "timeout" in message.casefold():
        return "模型服务响应超时，本次任务在自动重试后仍未完成。请稍后再次发送“立即测试”。"
    return f"任务在自动重试后仍然失败：{message[:200]}"


def _is_final_retry(task: Task, *, max_retries: int = 3) -> bool:
    return int(task.request.retries) >= max_retries


def _mark_retry_pending(job: JobRun, exc: Exception) -> None:
    job.status = JobStatus.PENDING.value
    job.error = str(exc)[:4000]
    job.result = {**(job.result or {}), "last_retry_error": str(exc)[:1000]}


def _with_retry(task: Task, exc: Exception) -> NoReturn:
    retries = int(task.request.retries)
    if retries >= 3:
        raise exc
    raise task.retry(exc=exc, countdown=30 * (2**retries), max_retries=3)


def _fail_job_paper(job_id: str, paper_id: int, error: Exception) -> None:
    with SessionLocal() as session:
        job_paper = session.scalar(
            select(JobPaper).where(
                JobPaper.job_id == job_id,
                JobPaper.paper_id == paper_id,
            )
        )
        if job_paper is not None:
            job_paper.status = "failed"
            job_paper.error = str(error)[:4000]
            job_paper.finished_at = datetime.now(UTC)
            session.commit()


def _fail_member_runs(session: Session, job_id: str, error: Exception) -> None:
    now = datetime.now(UTC)
    for run in session.scalars(select(MemberDigestRun).where(MemberDigestRun.job_id == job_id)):
        run.status = "failed"
        run.error = str(error)[:4000]
        run.finished_at = now


@celery_app.task(
    bind=True,
    name="research_radar.start_personalized_digest",
    soft_time_limit=900,
    time_limit=1200,
)
def start_personalized_digest(
    self: Task,
    job_id: str,
    push_when_ready: bool = True,
    source_message_id: str | None = None,
) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        if job.chat_id:
            redis = _redis(decode_responses=True)
            key = personalized_lock_key(job.chat_id)
            # Atomic acquire: SET NX wins only when no one holds the lock.
            # If a prior run of this same job left a stale lock (worker crash),
            # owner == job.id and we reclaim it instead of queueing behind ourselves.
            acquired = redis.set(key, job.id, nx=True, ex=3600)
            if not acquired:
                owner = redis.get(key)
                if owner != job.id:
                    followup = self.apply_async(
                        args=[job_id],
                        kwargs={
                            "push_when_ready": push_when_ready,
                            "source_message_id": source_message_id,
                        },
                        countdown=30,
                    )
                    job.status = JobStatus.PENDING.value
                    job.celery_task_id = followup.id
                    session.commit()
                    return {"queued": True, "reason": "another_personalized_job_is_running"}
                # Stale lock from our own prior run; reclaim it with a fresh TTL.
                redis.set(key, job.id, ex=3600)
        try:
            try:
                paper_ids = PipelineService(
                    session,
                    cancel_check=lambda: cancellation_requested(job_id),
                ).discover_personalized(job)
            except SoftTimeLimitExceeded:
                session.rollback()
                current = session.get(JobRun, job_id)
                paper_ids = candidate_paper_ids_from_job(current)
                if not paper_ids:
                    _release_personalized_slot(job.chat_id, job.id)
                    if current is not None:
                        mark_job_failed(
                            current, "Soft time limit during discovery with no candidates"
                        )
                        _fail_member_runs(session, job_id, RuntimeError("soft time limit"))
                        session.commit()
                    raise
                logger.warning(
                    "Personalized discovery job %s hit soft time limit; continuing with %d papers",
                    job_id,
                    len(paper_ids),
                )
                job = current or job

            if not paper_ids:
                task = finalize_personalized_digest.delay(
                    [], job_id, push_when_ready, source_message_id
                )
                job.celery_task_id = task.id
                session.commit()
                return {"queued": True, "papers": 0, "callback_task_id": task.id}

            header = group(
                analyze_personalized_paper.s(job_id, paper_id).set(queue="llm")
                for paper_id in paper_ids
            )
            callback = finalize_personalized_digest.s(
                job_id, push_when_ready, source_message_id
            ).set(
                queue="core",
                link_error=[
                    fail_personalized_chord.s(
                        job_id=job_id, source_message_id=source_message_id
                    ).set(queue="core")
                ],
            )
            async_result = chord(header)(callback)
            job.celery_task_id = async_result.id
            session.commit()
            return {
                "queued": True,
                "papers": len(paper_ids),
                "callback_task_id": async_result.id,
            }
        except JobCancelledError:
            _release_personalized_slot(job.chat_id, job.id)
            return _cancel_job(session, job_id)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            _release_personalized_slot(job.chat_id, job.id)
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                    _fail_member_runs(session, job_id, exc)
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("Personalized discovery job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(
    bind=True, name="research_radar.analyze_personalized_paper", soft_time_limit=120, time_limit=180
)
def analyze_personalized_paper(
    self: Task,
    job_id: str,
    paper_id: int,
) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        job_paper = session.scalar(
            select(JobPaper).where(
                JobPaper.job_id == job_id,
                JobPaper.paper_id == paper_id,
            )
        )
        if job is None or job_paper is None:
            return {"paper_id": paper_id, "status": "failed", "error": "missing job"}
        job_paper.celery_task_id = self.request.id
        session.commit()
        try:
            return PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).analyze_personalized_paper(job, paper_id)
        except JobCancelledError:
            job_paper.status = "cancelled"
            job_paper.finished_at = datetime.now(UTC)
            session.commit()
            return {"paper_id": paper_id, "status": "cancelled"}
        except Exception as exc:
            session.rollback()
            if int(self.request.retries) < 2:
                raise self.retry(
                    exc=exc,
                    countdown=30 * (2 ** int(self.request.retries)),
                ) from exc
            _fail_job_paper(job_id, paper_id, exc)
            logger.exception("Personalized paper %s failed for job %s", paper_id, job_id)
            return {"paper_id": paper_id, "status": "failed", "error": str(exc)[:1000]}


@celery_app.task(bind=True, name="research_radar.finalize_personalized_digest")
def finalize_personalized_digest(
    self: Task,
    _results: list[dict[str, object]],
    job_id: str,
    push_when_ready: bool,
    source_message_id: str | None,
) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            result = PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).finalize_personalized(job)
            if push_when_ready:
                task = push_prepared.delay(job_id, source_message_id=source_message_id)
                job.celery_task_id = task.id
                session.commit()
                return {**result, "push_queued": True, "push_task_id": task.id}
            return result
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                mark_job_failed(current, str(exc))
                _fail_member_runs(session, job_id, exc)
                session.commit()
            if source_message_id:
                try:
                    FeishuService().reply_text(source_message_id, terminal_failure_message(exc))
                except Exception:
                    logger.exception("Failed to send personalized failure reply for job %s", job_id)
            logger.exception("Personalized finalize job %s failed", job_id)
            return {"failed": True, "error": str(exc)[:1000]}
        finally:
            _release_personalized_slot(job.chat_id, job.id)


@celery_app.task(name="research_radar.fail_personalized_chord")
def fail_personalized_chord(
    task_id: str = "",
    *,
    job_id: str,
    source_message_id: str | None = None,
) -> dict[str, object]:
    """Error callback for personalized digest chords (e.g. SIGKILL / WorkerLostError)."""
    chat_id: str | None = None
    err = RuntimeError(f"Personalized digest chord failed (task={task_id})")
    try:
        with SessionLocal() as session:
            job = session.get(JobRun, job_id)
            if job is None:
                return {"failed": True, "missing": True}
            chat_id = job.chat_id
            if job.status not in _TERMINAL_JOB_STATUSES:
                mark_job_failed(job, str(err))
                _fail_member_runs(session, job_id, err)
                session.commit()
    finally:
        _release_personalized_slot(chat_id, job_id)
    if source_message_id:
        try:
            FeishuService().reply_text(source_message_id, terminal_failure_message(err))
        except Exception:
            logger.exception("Failed to send chord failure reply for job %s", job_id)
    logger.error("Personalized digest chord failed job=%s task=%s", job_id, task_id)
    return {"failed": True, "job_id": job_id}


@celery_app.task(
    bind=True,
    name="research_radar.start_continuous_ingest",
    soft_time_limit=900,
    time_limit=1200,
)
def start_continuous_ingest(self: Task, job_id: str) -> dict[str, object]:
    """Discover + score new papers; optionally realtime-push high scores (daytime only)."""
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        if job.chat_id:
            redis = _redis(decode_responses=True)
            key = personalized_lock_key(job.chat_id)
            acquired = redis.set(key, job.id, nx=True, ex=3600)
            if not acquired:
                owner = redis.get(key)
                if owner != job.id:
                    # Digest or another ingest holds the slot; skip this cycle.
                    job.status = JobStatus.SKIPPED.value
                    job.result = {
                        **job.result,
                        "skipped": True,
                        "reason": "another_personalized_job_is_running",
                    }
                    job.finished_at = datetime.now(UTC)
                    session.commit()
                    return {"skipped": True, "reason": "another_personalized_job_is_running"}
                redis.set(key, job.id, ex=3600)
        try:
            paper_ids = PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).discover_continuous_ingest(job)
            if not paper_ids:
                task = finalize_continuous_ingest.delay([], job_id)
                job.celery_task_id = task.id
                session.commit()
                return {"queued": True, "papers": 0, "callback_task_id": task.id}

            header = group(
                analyze_personalized_paper.s(job_id, paper_id).set(queue="llm")
                for paper_id in paper_ids
            )
            callback = finalize_continuous_ingest.s(job_id).set(
                queue="core",
                link_error=[fail_continuous_chord.s(job_id=job_id).set(queue="core")],
            )
            async_result = chord(header)(callback)
            job.celery_task_id = async_result.id
            session.commit()
            return {
                "queued": True,
                "papers": len(paper_ids),
                "callback_task_id": async_result.id,
            }
        except JobCancelledError:
            _release_personalized_slot(job.chat_id, job.id)
            return _cancel_job(session, job_id)
        except Exception as exc:
            _release_personalized_slot(job.chat_id, job.id)
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("Continuous ingest discovery job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(bind=True, name="research_radar.finalize_continuous_ingest")
def finalize_continuous_ingest(
    self: Task,
    _results: list[dict[str, object]],
    job_id: str,
) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            return PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).finalize_continuous_ingest(job)
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                mark_job_failed(current, str(exc))
                session.commit()
            logger.exception("Continuous ingest finalize job %s failed", job_id)
            return {"failed": True, "error": str(exc)[:1000]}
        finally:
            _release_personalized_slot(job.chat_id, job.id)


@celery_app.task(name="research_radar.fail_continuous_chord")
def fail_continuous_chord(task_id: str = "", *, job_id: str) -> dict[str, object]:
    """Error callback for continuous ingest chords (e.g. SIGKILL / WorkerLostError)."""
    chat_id: str | None = None
    err = RuntimeError(f"Continuous ingest chord failed (task={task_id})")
    try:
        with SessionLocal() as session:
            job = session.get(JobRun, job_id)
            if job is None:
                return {"failed": True, "missing": True}
            chat_id = job.chat_id
            if job.status not in _TERMINAL_JOB_STATUSES:
                mark_job_failed(job, str(err))
                session.commit()
    finally:
        _release_personalized_slot(chat_id, job_id)
    logger.error("Continuous ingest chord failed job=%s task=%s", job_id, task_id)
    return {"failed": True, "job_id": job_id}


@celery_app.task(name="research_radar.dispatch_continuous_ingest")
def dispatch_continuous_ingest() -> dict[str, object]:
    """Enqueue one continuous_ingest job per enabled chat (if not already running)."""
    settings = get_settings()
    if not settings.ingest_enabled:
        return {"dispatched": [], "skipped": [], "reason": "ingest_disabled"}

    dispatched: list[str] = []
    skipped: list[str] = []
    now = datetime.now(UTC)
    with SessionLocal() as session:
        chats = delivery_chats(session, settings)
        for chat in chats:
            active = session.scalar(
                select(JobRun.id).where(
                    JobRun.chat_id == chat.chat_id,
                    JobRun.kind.in_(("continuous_ingest", "daily_digest", "feishu_digest")),
                    JobRun.status.in_(
                        (
                            JobStatus.PENDING.value,
                            JobStatus.RUNNING.value,
                            JobStatus.CANCEL_REQUESTED.value,
                        )
                    ),
                )
            )
            if active is not None:
                skipped.append(chat.chat_id)
                continue
            # Floor UTC time to the ingest interval so the same window reuses one job.
            interval = max(settings.ingest_interval_minutes, 15)
            epoch_minutes = int(now.timestamp() // 60)
            slot_minutes = (epoch_minutes // interval) * interval
            slot = datetime.fromtimestamp(slot_minutes * 60, tz=UTC)
            dedupe = f"continuous_ingest:{chat.chat_id}:{slot.isoformat()}"
            existing = session.scalar(select(JobRun).where(JobRun.dedupe_key == dedupe))
            if existing is not None:
                skipped.append(chat.chat_id)
                continue
            job = create_job(
                session,
                "continuous_ingest",
                chat.chat_id,
                scheduled_for=slot,
                dedupe_key=dedupe,
                parameters={
                    "trigger": "continuous_ingest",
                    "max_candidates": settings.ingest_max_candidates,
                },
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                skipped.append(chat.chat_id)
                continue
            try:
                task = start_continuous_ingest.delay(job.id)
            except Exception as exc:
                mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
                session.commit()
                logger.exception("Failed to enqueue continuous_ingest job %s", job.id)
                continue
            job.celery_task_id = task.id
            session.commit()
            dispatched.append(job.id)
    return {"dispatched": dispatched, "skipped": skipped}


@celery_app.task(name="research_radar.dispatch_news_ingest")
def dispatch_news_ingest() -> dict[str, object]:
    settings = get_settings()
    if not settings.news_ingest_enabled:
        return {"status": "disabled"}
    now = datetime.now(UTC)
    interval = max(settings.ingest_interval_minutes, 15)
    epoch_minutes = int(now.timestamp() // 60)
    slot_minutes = (epoch_minutes // interval) * interval
    slot = datetime.fromtimestamp(slot_minutes * 60, tz=UTC)
    dedupe = f"news_ingest:{slot.isoformat()}"
    with SessionLocal() as session:
        existing = session.scalar(select(JobRun).where(JobRun.dedupe_key == dedupe))
        if existing is not None:
            return {"status": "skipped", "job_id": existing.id}
        job = create_job(
            session,
            "news_ingest",
            None,
            scheduled_for=slot,
            dedupe_key=dedupe,
            parameters={"trigger": "news_ingest"},
        )
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return {"status": "skipped"}
        try:
            task = run_news_ingest.delay(job.id)
        except Exception as exc:
            mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
            session.commit()
            logger.exception("Failed to enqueue news_ingest job %s", job.id)
            return {"status": "failed", "job_id": job.id}
        job.celery_task_id = task.id
        session.commit()
        return {"status": "dispatched", "job_id": job.id}


@celery_app.task(name="research_radar.check_web_sources")
def check_web_sources() -> dict[str, object]:
    settings = get_settings()
    if not settings.member_follows_enabled:
        return {"status": "disabled"}
    from app.services.web_source_monitor import check_due_web_sources

    with SessionLocal() as session:
        stats = check_due_web_sources(session, settings=settings)
        session.commit()
        return {"status": "ok", **stats}


@celery_app.task(bind=True, name="research_radar.run_news_ingest")
def run_news_ingest(self: Task, job_id: str) -> dict[str, object]:
    from app.services.jobs import mark_job_completed
    from app.services.news_pipeline import NewsPipelineService

    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            from app.services.jobs import mark_job_running

            mark_job_running(job)
            session.commit()
            result = NewsPipelineService(session).ingest()
            mark_job_completed(job, result)
            session.commit()
            try:
                from app.workers.hot_tasks import prepare_hot_observations

                prepare_hot_observations.delay()
            except Exception:
                logger.warning("Hot observation enqueue failed")
            return result
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("News ingest job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(
    bind=True,
    name="research_radar.run_news_digest",
    soft_time_limit=900,
    time_limit=1200,
)
def run_news_digest(self: Task, job_id: str, *, force: bool = False) -> dict[str, object]:
    from app.services.news_pipeline import NewsPipelineService

    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            return NewsPipelineService(session).run(job, force=force)
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                current.result = {
                    **current.result,
                    "error_stage": current.result.get("stage", "preparing"),
                }
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("News digest job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(
    bind=True,
    name="research_radar.prepare_news_digest",
    soft_time_limit=900,
    time_limit=1200,
)
def prepare_news_digest(self: Task, job_id: str) -> dict[str, object]:
    from app.services.news_pipeline import NewsPipelineService

    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            result = NewsPipelineService(session).prepare(job)
            mark_job_completed(job, {**job.result, **result})
            session.commit()
            return result
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                current.result = {
                    **current.result,
                    "error_stage": current.result.get("stage", "preparing"),
                }
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("News prepare job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(bind=True, name="research_radar.push_news_prepared")
def push_news_prepared(self: Task, job_id: str) -> dict[str, object]:
    from app.services.news_pipeline import NewsPipelineService

    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            return NewsPipelineService(session).push(job)
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                current.result = {
                    **current.result,
                    "error_stage": current.result.get("stage", "delivering"),
                }
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("News push job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(
    bind=True,
    name="research_radar.run_digest",
    soft_time_limit=1500,
    time_limit=1800,
)
def run_digest(
    self: Task,
    job_id: str,
    query: str | None = None,
    max_results: int | None = None,
    requester_open_id: str | None = None,
    source_message_id: str | None = None,
) -> dict[str, object]:
    lock_client = _redis()
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        lock = lock_client.lock(
            f"research-radar:pipeline:{job.chat_id or 'all'}",
            timeout=1800,
            blocking_timeout=1,
        )
        if not lock.acquire(blocking=True):
            followup = self.apply_async(
                args=[job_id],
                kwargs={
                    "query": query,
                    "max_results": max_results,
                    "requester_open_id": requester_open_id,
                    "source_message_id": source_message_id,
                },
                countdown=30,
            )
            job.status = JobStatus.PENDING.value
            job.progress = 0
            job.celery_task_id = followup.id
            session.commit()
            return {"queued": True, "reason": "another_digest_is_running"}
        try:
            service = PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            )
            prepared = service.prepare(
                job,
                query=query,
                max_results=max_results,
                requester_open_id=requester_open_id,
            )
            result = service.push(job, prepared)
            push_result = result.get("push", {})
            pushed_count = (
                sum(
                    int(value.get("count", 0))
                    for value in push_result.values()
                    if isinstance(value, dict)
                )
                if isinstance(push_result, dict)
                else 0
            )
            if source_message_id and pushed_count == 0:
                try:
                    FeishuService().reply_text(
                        source_message_id,
                        empty_result_message(result),
                    )
                except Exception:
                    logger.exception("Failed to send empty result reply for job %s", job_id)
            return result
        except JobCancelledError:
            logger.info("Digest job %s cancelled", job_id)
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                history = _string_list(current.result.get("retry_errors", []))
                current.result = {
                    **current.result,
                    "retry_errors": [*history, str(exc)[:1000]][-3:],
                }
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("Digest job %s failed", job_id)
            if _is_final_retry(self) and source_message_id:
                try:
                    FeishuService().reply_text(
                        source_message_id,
                        terminal_failure_message(exc),
                    )
                except Exception:
                    logger.exception("Failed to send terminal failure reply for job %s", job_id)
            _with_retry(self, exc)
        finally:
            try:
                if lock.owned():
                    lock.release()
            except LockError:
                logger.warning("Digest lock expired before release for job %s", job_id)


@celery_app.task(
    bind=True,
    name="research_radar.prepare_digest",
    soft_time_limit=1500,
    time_limit=1800,
)
def prepare_digest(self: Task, job_id: str) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            return PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).prepare(job)
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                    _fail_member_runs(session, job_id, exc)
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("Scheduled prepare job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(bind=True, name="research_radar.push_prepared")
def push_prepared(
    self: Task,
    job_id: str,
    source_message_id: str | None = None,
) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            result = PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).push(job)
            push_value = result.get("push", {})
            summary_sent = (
                any(
                    isinstance(value, dict) and bool(value.get("summary_sent"))
                    for value in push_value.values()
                )
                if isinstance(push_value, dict)
                else False
            )
            if source_message_id and not summary_sent:
                try:
                    FeishuService().reply_text(source_message_id, empty_result_message(result))
                except Exception:
                    logger.exception("Failed to send empty result reply for job %s", job_id)
            return result
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                    _fail_member_runs(session, job_id, exc)
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            logger.exception("Scheduled push job %s failed", job_id)
            _with_retry(self, exc)


@celery_app.task(
    bind=True,
    name="research_radar.analyze_existing_paper",
    soft_time_limit=900,
    time_limit=1200,
)
def analyze_existing_paper(self: Task, job_id: str, paper_id: int) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        try:
            return PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).reanalyze_existing(job, paper_id)
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            _with_retry(self, exc)


@celery_app.task(bind=True, name="research_radar.repush_paper")
def repush_paper(self: Task, job_id: str, push_log_id: int) -> dict[str, object]:
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        log = session.get(PushLog, push_log_id)
        if job is None or log is None:
            raise ValueError("Job or push log does not exist")
        try:
            payload: dict[str, object] = {
                "chats": {log.chat_id: {"paper_ids": [log.paper_id]}},
                "forced_repush": True,
            }
            return PipelineService(
                session,
                cancel_check=lambda: cancellation_requested(job_id),
            ).push(job, payload, force=True)
        except JobCancelledError:
            return _cancel_job(session, job_id)
        except Exception as exc:
            session.rollback()
            current = session.get(JobRun, job_id)
            if current is not None:
                if _is_final_retry(self):
                    mark_job_failed(current, str(exc))
                else:
                    _mark_retry_pending(current, exc)
                session.commit()
            _with_retry(self, exc)


@celery_app.task(name="research_radar.retry_push", acks_late=True)
def retry_push(job_id: str) -> dict[str, object]:
    """Delayed re-attempt after rate limiting; uses job.result.chats."""
    try:
        redis_client = _redis()
        for retry_key in (f"push_retry:{job_id}", f"news_push_retry:{job_id}"):
            redis_client.delete(retry_key)
    except Exception:
        logger.warning("Failed to clear push_retry keys before retry for job %s", job_id)
    with SessionLocal() as session:
        job = session.get(JobRun, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} does not exist")
        if job.kind in NEWS_JOB_KINDS:
            from app.services.news_pipeline import NewsPipelineService

            return NewsPipelineService(session).push(job)
        return PipelineService(session).push(job)


@celery_app.task(name="research_radar.process_night_queue")
def process_night_queue() -> dict[str, object]:
    """Send deferred digests once night silence ends."""
    from app.services.news_pipeline import NewsPipelineService
    from app.services.night_queue import NightQueueService

    lock = _redis().lock("research-radar:process-night-queue", timeout=300, blocking_timeout=0)
    if not lock.acquire(blocking=False):
        return {"sent": 0, "failed": 0, "checked": 0, "skipped": True}

    sent = 0
    failed = 0
    checked = 0
    try:
        with SessionLocal() as session:
            nq = NightQueueService(session)
            entries = nq.dequeue_due(limit=20)
            entry_ids = [entry.id for entry in entries]
            checked = len(entry_ids)
            for entry_id in entry_ids:
                session_obj: object = session
                if isinstance(session_obj, Session):
                    entry = session_obj.scalar(
                        select(NightQueue)
                        .where(NightQueue.id == entry_id, NightQueue.sent_at.is_(None))
                        .with_for_update(skip_locked=True)
                    )
                else:
                    entry = next((item for item in entries if item.id == entry_id), None)
                if entry is None or entry.sent_at is not None:
                    continue
                if not entry.job_id:
                    nq.mark_sent(entry.id)
                    session.commit()
                    continue
                job = session.get(JobRun, entry.job_id)
                if job is None:
                    nq.mark_sent(entry.id)
                    session.commit()
                    failed += 1
                    continue
                try:
                    if job.kind in NEWS_JOB_KINDS:
                        result = NewsPipelineService(session).push(job)
                        push_value = result.get("push", {})
                        status = (
                            push_value.get("status") if isinstance(push_value, dict) else None
                        )
                    else:
                        result = PipelineService(session).push(job)
                        push_value = result.get("push", {})
                        chat_result = (
                            push_value.get(entry.chat_id, {})
                            if isinstance(push_value, dict)
                            else {}
                        )
                        status = (
                            chat_result.get("status") if isinstance(chat_result, dict) else None
                        )
                    # Still night or rate-limited: leave for a later tick / retry_push
                    if status in {"night_queued", "rate_limited"}:
                        session.commit()
                        continue
                    nq.mark_sent(entry.id)
                    session.commit()
                    sent += 1
                except Exception:
                    session.rollback()
                    logger.exception(
                        "night queue send failed chat=%s job=%s", entry.chat_id, entry.job_id
                    )
                    failed += 1
    finally:
        try:
            if lock.owned():
                lock.release()
        except LockError:
            logger.warning("process_night_queue lock expired before release")
    return {"sent": sent, "failed": failed, "checked": checked}


@celery_app.task(name="research_radar.schedule_prepare")
def schedule_prepare() -> dict[str, str]:
    task_ids: dict[str, str] = {}
    with SessionLocal() as session:
        chat_ids = list(
            session.scalars(select(FeishuChat.chat_id).where(FeishuChat.enabled.is_(True)))
        )
        for chat_id in chat_ids:
            job = create_job(session, "scheduled_prepare", chat_id)
            session.commit()
            try:
                task = prepare_digest.delay(job.id)
            except Exception as exc:
                mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
                session.commit()
                logger.exception("Failed to enqueue scheduled_prepare job %s", job.id)
                continue
            job.celery_task_id = task.id
            session.commit()
            task_ids[chat_id] = task.id
    return task_ids


@celery_app.task(name="research_radar.schedule_push")
def schedule_push() -> dict[str, str]:
    settings = get_settings()
    task_ids: dict[str, str] = {}
    local_date = datetime.now(ZoneInfo(settings.schedule_timezone)).date()
    with SessionLocal() as session:
        chat_ids = list(
            session.scalars(select(FeishuChat.chat_id).where(FeishuChat.enabled.is_(True)))
        )
        for chat_id in chat_ids:
            jobs = list(
                session.scalars(
                    select(JobRun)
                    .where(
                        JobRun.chat_id == chat_id,
                        JobRun.kind == "scheduled_prepare",
                        JobRun.status == JobStatus.COMPLETED.value,
                    )
                    .order_by(JobRun.created_at.desc())
                    .limit(10)
                )
            )
            job = next(
                (
                    candidate
                    for candidate in jobs
                    if candidate.created_at.astimezone(ZoneInfo(settings.schedule_timezone)).date()
                    == local_date
                ),
                None,
            )
            if job is None:
                continue
            task = push_prepared.delay(job.id)
            task_ids[chat_id] = task.id
    return task_ids


def _daily_job(
    session: Session,
    chat: FeishuChat,
    digest_date: date,
    push_at: datetime,
) -> tuple[JobRun, bool]:
    key = daily_dedupe_key(chat.chat_id, digest_date)
    stmt = select(JobRun).where(JobRun.dedupe_key == key)
    if isinstance(session, Session):
        stmt = stmt.with_for_update()
    existing = session.scalar(stmt)
    if existing is not None:
        return existing, False
    job = create_job(
        session,
        "daily_digest",
        chat.chat_id,
        scheduled_for=push_at,
        dedupe_key=key,
        digest_date=digest_date,
        parameters={"trigger": "schedule"},
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.scalar(stmt)
        if existing is None:
            raise
        return existing, False
    return job, True


def _dispatch_paper_chat(
    session: Session,
    chat: FeishuChat,
    *,
    now: datetime,
    local_now: datetime,
    prepared: list[str],
    pushed: list[str],
    recovered: list[str],
) -> None:
    zone = local_now.tzinfo
    if zone is None:
        return
    settings = get_settings()
    personalized = (
        is_local_delivery(settings, chat.chat_id) or settings.personalized_digest_mode == "enabled"
    )
    for target_date in (local_now.date(), local_now.date() + timedelta(days=1)):
        push_local = datetime.combine(target_date, chat.push_time, tzinfo=zone)
        push_at = push_local.astimezone(UTC)
        prepare_at = push_at - timedelta(minutes=30)
        if now < prepare_at:
            continue

        daily_job, created = _daily_job(session, chat, target_date, push_at)
        if created and now < push_at:
            try:
                task = (
                    start_personalized_digest.delay(daily_job.id, push_when_ready=False)
                    if personalized
                    else prepare_digest.delay(daily_job.id)
                )
            except Exception as exc:
                mark_job_failed(daily_job, f"Task queue unavailable: {type(exc).__name__}")
                session.commit()
                raise
            daily_job.celery_task_id = task.id
            session.commit()
            prepared.append(daily_job.id)
            continue
        if created:
            try:
                task = (
                    start_personalized_digest.delay(daily_job.id, push_when_ready=True)
                    if personalized
                    else run_digest.delay(daily_job.id)
                )
            except Exception as exc:
                mark_job_failed(daily_job, f"Task queue unavailable: {type(exc).__name__}")
                session.commit()
                raise
            daily_job.celery_task_id = task.id
            daily_job.result = {**daily_job.result, "catchup_dispatched_at": now.isoformat()}
            session.commit()
            recovered.append(daily_job.id)
            continue
        if now < push_at or daily_job.result.get("push"):
            continue
        if should_catchup_failed_daily(
            daily_job.status, daily_job.result, now=now, push_at=push_at
        ):
            daily_job.result = {
                **daily_job.result,
                "catchup_retry_at": now.isoformat(),
            }
            session.commit()
            try:
                retry_job_id, _task_id = enqueue_digest("retry_daily_digest", chat.chat_id)
            except Exception:
                reverted = dict(daily_job.result or {})
                reverted.pop("catchup_retry_at", None)
                daily_job.result = reverted
                session.commit()
                raise
            recovered.append(retry_job_id)
            continue
        if daily_job.status == JobStatus.COMPLETED.value and not daily_job.result.get(
            "push_dispatched_at"
        ):
            daily_job.result = {
                **daily_job.result,
                "push_dispatched_at": now.isoformat(),
            }
            session.commit()
            try:
                task = push_prepared.delay(daily_job.id)
            except Exception:
                reverted = dict(daily_job.result or {})
                reverted.pop("push_dispatched_at", None)
                daily_job.result = reverted
                session.commit()
                raise
            daily_job.celery_task_id = task.id
            session.commit()
            pushed.append(daily_job.id)


def _news_job(
    session: Session,
    chat: FeishuChat,
    content_date: date,
    push_at: datetime,
) -> tuple[JobRun, bool]:
    key = news_dedupe_key(chat.chat_id, content_date)
    stmt = select(JobRun).where(JobRun.dedupe_key == key)
    if isinstance(session, Session):
        stmt = stmt.with_for_update()
    existing = session.scalar(stmt)
    if existing is not None:
        return existing, False
    job = create_job(
        session,
        "news_digest",
        chat.chat_id,
        scheduled_for=push_at,
        dedupe_key=key,
        digest_date=content_date,
        parameters={"trigger": "schedule"},
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.scalar(stmt)
        if existing is None:
            raise
        return existing, False
    return job, True


def _dispatch_news_chat(
    session: Session,
    chat: FeishuChat,
    *,
    now: datetime,
    local_now: datetime,
    prepared: list[str],
    pushed: list[str],
    recovered: list[str],
) -> None:
    if not chat.news_enabled:
        return
    zone = local_now.tzinfo
    if zone is None:
        return
    for target_date in (local_now.date(), local_now.date() + timedelta(days=1)):
        push_local = datetime.combine(target_date, chat.news_push_time, tzinfo=zone)
        push_at = push_local.astimezone(UTC)
        prepare_at = push_at - timedelta(minutes=30)
        if now < prepare_at:
            continue

        content_date = news_content_date(target_date)
        news_job, created = _news_job(session, chat, content_date, push_at)
        if created and now < push_at:
            try:
                task = prepare_news_digest.delay(news_job.id)
            except Exception as exc:
                mark_job_failed(news_job, f"Task queue unavailable: {type(exc).__name__}")
                session.commit()
                raise
            news_job.celery_task_id = task.id
            session.commit()
            prepared.append(news_job.id)
            continue
        if created:
            try:
                task = run_news_digest.delay(news_job.id)
            except Exception as exc:
                mark_job_failed(news_job, f"Task queue unavailable: {type(exc).__name__}")
                session.commit()
                raise
            news_job.celery_task_id = task.id
            news_job.result = {**news_job.result, "catchup_dispatched_at": now.isoformat()}
            session.commit()
            recovered.append(news_job.id)
            continue
        if now < push_at or news_job.result.get("push"):
            continue
        if should_catchup_failed_daily(news_job.status, news_job.result, now=now, push_at=push_at):
            news_job.result = {
                **news_job.result,
                "catchup_retry_at": now.isoformat(),
            }
            session.commit()
            try:
                retry_job_id, _task_id = enqueue_news_digest(chat.chat_id, force=True)
            except Exception:
                reverted = dict(news_job.result or {})
                reverted.pop("catchup_retry_at", None)
                news_job.result = reverted
                session.commit()
                raise
            recovered.append(retry_job_id)
            continue
        if news_job.status == JobStatus.COMPLETED.value and not news_job.result.get(
            "push_dispatched_at"
        ):
            prepared_count = news_job.result.get("prepared")
            if not isinstance(prepared_count, int) or prepared_count <= 0:
                news_job.result = {**news_job.result, "push_dispatched_at": now.isoformat()}
                session.commit()
                continue
            news_job.result = {
                **news_job.result,
                "push_dispatched_at": now.isoformat(),
            }
            session.commit()
            try:
                task = push_news_prepared.delay(news_job.id)
            except Exception:
                reverted = dict(news_job.result or {})
                reverted.pop("push_dispatched_at", None)
                news_job.result = reverted
                session.commit()
                raise
            news_job.celery_task_id = task.id
            session.commit()
            pushed.append(news_job.id)


@celery_app.task(name="research_radar.dispatch_schedules")
def dispatch_schedules() -> dict[str, object]:
    settings = get_settings()
    now = datetime.now(UTC)
    redis = _redis()
    redis.set("research-radar:heartbeat:celery", now.isoformat(), ex=300)
    prepared: list[str] = []
    pushed: list[str] = []
    recovered: list[str] = []
    news_prepared: list[str] = []
    news_pushed: list[str] = []
    news_recovered: list[str] = []
    with SessionLocal() as session:
        chats = delivery_chats(session, settings)
        for chat in chats:
            try:
                zone = ZoneInfo(chat.timezone)
            except Exception:
                logger.exception("Invalid timezone for chat %s", chat.chat_id)
                continue
            local_now = now.astimezone(zone)
            try:
                _dispatch_paper_chat(
                    session,
                    chat,
                    now=now,
                    local_now=local_now,
                    prepared=prepared,
                    pushed=pushed,
                    recovered=recovered,
                )
            except Exception:
                session.rollback()
                logger.exception("Failed to dispatch paper schedule for chat %s", chat.chat_id)
            try:
                _dispatch_news_chat(
                    session,
                    chat,
                    now=now,
                    local_now=local_now,
                    prepared=news_prepared,
                    pushed=news_pushed,
                    recovered=news_recovered,
                )
            except Exception:
                session.rollback()
                logger.exception("Failed to dispatch news schedule for chat %s", chat.chat_id)
    return {
        "prepared": prepared,
        "pushed": pushed,
        "recovered": recovered,
        "news_prepared": news_prepared,
        "news_pushed": news_pushed,
        "news_recovered": news_recovered,
    }


def _has_recent_heartbeat(job: JobRun | None, cutoff: datetime, now: datetime) -> bool:
    if job is None:
        return False
    heartbeat = (job.result or {}).get("heartbeat_at")
    if not heartbeat:
        return False
    try:
        recent = datetime.fromisoformat(str(heartbeat))
    except (TypeError, ValueError):
        return False
    if recent.tzinfo is None:
        recent = recent.replace(tzinfo=UTC)
    return cutoff < recent <= now


@celery_app.task(name="research_radar.reconcile_stuck_jobs")
def reconcile_stuck_jobs() -> dict[str, object]:
    from app.core.config import get_settings as _get_settings
    from app.services.radar_scan import SCAN_KIND, finish_cancelled_scan, scan_status

    now = datetime.now(UTC)
    base_timeout = _get_settings().stuck_job_timeout_minutes
    cutoff = now - timedelta(minutes=base_timeout)
    pending_orphan_cutoff = now - timedelta(minutes=10)
    reconciled: list[str] = []
    with SessionLocal() as session:
        stuck_stmt = (
            select(JobRun)
            .where(
                or_(
                    and_(
                        JobRun.status.in_(
                            [
                                JobStatus.RUNNING.value,
                                JobStatus.CANCEL_REQUESTED.value,
                            ]
                        ),
                        or_(
                            and_(JobRun.started_at.is_not(None), JobRun.started_at < cutoff),
                            and_(JobRun.started_at.is_(None), JobRun.created_at < cutoff),
                        ),
                    ),
                    and_(
                        JobRun.status == JobStatus.PENDING.value,
                        JobRun.celery_task_id.is_(None),
                        JobRun.kind.not_in(_RESEARCH_RECONCILED_KINDS),
                        JobRun.created_at < pending_orphan_cutoff,
                    ),
                )
            )
            .with_for_update(skip_locked=True)
        )
        stuck = list(session.scalars(stuck_stmt))
        for job in stuck:
            if job.status == JobStatus.PENDING.value:
                if job.celery_task_id is not None:
                    continue
                mark_job_failed(job, "Reconciled: pending job never enqueued to Celery")
                reconciled.append(job.id)
                continue
            if job.status not in {JobStatus.RUNNING.value, JobStatus.CANCEL_REQUESTED.value}:
                continue
            scan_id = (job.parameters or {}).get("scan_id")
            owner = session.get(JobRun, scan_id) if isinstance(scan_id, str) else None
            scan = job if job.kind == SCAN_KIND else owner
            if job.status == JobStatus.CANCEL_REQUESTED.value:
                if _has_recent_heartbeat(scan or job, cutoff, now) and (
                    scan is None or scan_status(scan) != "expired"
                ):
                    continue
                if job.kind == SCAN_KIND:
                    finish_cancelled_scan(session, job)
                else:
                    mark_job_cancelled(job, forced=True)
                if job.chat_id:
                    _release_personalized_slot(job.chat_id, job.id)
                    if isinstance(scan_id, str):
                        _release_personalized_slot(job.chat_id, scan_id)
                reconciled.append(job.id)
                continue
            if scan is not None and scan.kind == SCAN_KIND:
                status = scan_status(scan)
                if status == "prepared":
                    continue
                if status == "running" and _has_recent_heartbeat(scan, cutoff, now):
                    continue
            if (
                job.kind == "desktop_news_digest" and job.scheduled_for
                and now - job.scheduled_for < timedelta(hours=1)
                and (job.result or {}).get("desktop_stage") == "prepared"
            ):
                continue
            if _has_recent_heartbeat(job, cutoff, now):
                continue
            if scan is None or scan.kind != SCAN_KIND:
                kind_timeout = max(
                    base_timeout, _KIND_MIN_TIMEOUT_MINUTES.get(job.kind, base_timeout)
                )
                kind_cutoff = now - timedelta(minutes=kind_timeout)
                ref_time = job.started_at or job.created_at
                if ref_time is not None:
                    if ref_time.tzinfo is None:
                        ref_time = ref_time.replace(tzinfo=UTC)
                    if ref_time >= kind_cutoff:
                        continue
            mark_job_failed(job, f"Reconciled: stuck in running since {job.started_at}")
            if job.kind == "material_candidate":
                from app.db.models_research_updates import MaterialRecommendationCandidate

                candidate_id = (job.parameters or {}).get("candidate_id")
                generation = (job.parameters or {}).get("generation")
                if isinstance(candidate_id, str):
                    origin = session.get(MaterialRecommendationCandidate, candidate_id)
                    if (
                        origin is not None
                        and origin.generation == generation
                        and origin.status == "processing"
                    ):
                        origin.status = "failed"
                        origin.error = "任务执行超时，请重试"
            if job.kind == SCAN_KIND:
                for child in session.scalars(
                    select(JobRun).where(
                        JobRun.parameters["scan_id"].as_string() == job.id,
                        JobRun.status.in_([
                            JobStatus.PENDING.value,
                            JobStatus.RUNNING.value,
                            JobStatus.CANCEL_REQUESTED.value,
                        ]),
                    )
                ):
                    mark_job_failed(child, f"Reconciled: parent scan {job.id} stuck")
                    if child.chat_id:
                        _release_personalized_slot(child.chat_id, child.id)
            if job.chat_id:
                _release_personalized_slot(job.chat_id, job.id)
                if isinstance(scan_id, str):
                    _release_personalized_slot(job.chat_id, scan_id)
            reconciled.append(job.id)
        if reconciled:
            session.commit()
            logger.warning("Reconciled %d stuck jobs: %s", len(reconciled), reconciled)
    return {"reconciled": reconciled}


def enqueue_digest(
    kind: str,
    chat_id: str | None,
    query: str | None = None,
    max_results: int | None = None,
    requester_open_id: str | None = None,
    source_message_id: str | None = None,
    *,
    session: Session | None = None,
) -> tuple[str, str]:
    from contextlib import nullcontext

    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        parameters: dict[str, object] = {}
        if query is not None:
            parameters["query"] = query
        if max_results is not None:
            parameters["max_results"] = max_results
        if requester_open_id is not None:
            parameters["requester_open_id"] = requester_open_id
        if source_message_id is not None:
            parameters["source_message_id"] = source_message_id
        dedupe_key: str | None = None
        digest_date: date | None = None
        scheduled_for: datetime | None = None
        # The Feishu "today's digest" command is idempotent for the local day. Admin
        # manual triggers must always create a visible job, even if today's scheduled
        # digest already completed.
        if uses_daily_dedupe(kind, query, chat_id) and chat_id:
            chat = db.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))
            if chat is not None:
                zone = ZoneInfo(chat.timezone)
                local_now = datetime.now(UTC).astimezone(zone)
                digest_date = local_now.date()
                scheduled_for = datetime.combine(
                    digest_date, chat.push_time, tzinfo=zone
                ).astimezone(UTC)
                dedupe_key = daily_dedupe_key(chat_id, digest_date)
                existing = db.scalar(select(JobRun).where(JobRun.dedupe_key == dedupe_key))
                if existing is not None:
                    return existing.id, existing.celery_task_id or "reused"
                kind = "daily_digest"
                parameters["trigger"] = "manual"
        job = create_job(
            db,
            kind,
            chat_id,
            parameters=parameters,
            scheduled_for=scheduled_for,
            dedupe_key=dedupe_key,
            digest_date=digest_date,
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if dedupe_key:
                existing = db.scalar(select(JobRun).where(JobRun.dedupe_key == dedupe_key))
                if existing is not None:
                    return existing.id, existing.celery_task_id or "reused"
            raise
        settings = get_settings()
        try:
            if query is None and chat_id and (
                is_local_delivery(settings, chat_id)
                or settings.personalized_digest_mode == "enabled"
            ):
                task = start_personalized_digest.delay(
                    job.id,
                    push_when_ready=True,
                    source_message_id=source_message_id,
                )
            else:
                task = run_digest.delay(
                    job.id,
                    query=query,
                    max_results=max_results,
                    requester_open_id=requester_open_id,
                    source_message_id=source_message_id,
                )
        except Exception as exc:
            mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
            db.commit()
            raise
        job.celery_task_id = task.id
        db.commit()
        return job.id, task.id


def enqueue_news_digest(
    chat_id: str, *, force: bool = False, session: Session | None = None
) -> tuple[str, str]:
    from contextlib import nullcontext

    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        chat = db.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))
        if chat is None:
            raise ValueError(f"Chat {chat_id} does not exist")
        zone = ZoneInfo(chat.timezone)
        local_now = datetime.now(UTC).astimezone(zone)
        content_date = news_content_date(local_now.date())
        job = create_job(
            db,
            "manual_news_digest",
            chat_id,
            digest_date=content_date,
            parameters={"trigger": "manual", "force": force},
        )
        db.commit()
        try:
            task = run_news_digest.delay(job.id, force=True)
        except Exception as exc:
            mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
            db.commit()
            raise
        job.celery_task_id = task.id
        db.commit()
        return job.id, task.id


def enqueue_paper_analysis(
    paper_id: int, chat_id: str | None = None, *, session: Session | None = None
) -> tuple[str, str]:
    from contextlib import nullcontext

    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        job = create_job(
            db,
            "manual_reanalyze",
            chat_id,
            parameters={"paper_id": paper_id},
        )
        db.commit()
        try:
            task = analyze_existing_paper.delay(job.id, paper_id)
        except Exception as exc:
            mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
            db.commit()
            raise
        job.celery_task_id = task.id
        db.commit()
        return job.id, task.id


def enqueue_member_digest(
    member_profile_id: int, chat_id: str, *, session: Session | None = None
) -> tuple[str, str]:
    from contextlib import nullcontext

    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        job = create_job(
            db,
            "manual_member_digest",
            chat_id,
            parameters={
                "member_profile_id": member_profile_id,
                "trigger": "admin_member_test",
            },
        )
        db.commit()
        try:
            task = start_personalized_digest.delay(job.id, push_when_ready=True)
        except Exception as exc:
            mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
            db.commit()
            raise
        job.celery_task_id = task.id
        db.commit()
        return job.id, task.id


def enqueue_repush(push_log_id: int, *, session: Session | None = None) -> tuple[str, str]:
    from contextlib import nullcontext

    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        log = db.get(PushLog, push_log_id)
        if log is None:
            raise ValueError("Push log does not exist")
        job = create_job(
            db,
            "manual_repush",
            log.chat_id,
            parameters={"push_log_id": push_log_id, "paper_id": log.paper_id},
        )
        db.commit()
        try:
            task = repush_paper.delay(job.id, push_log_id)
        except Exception as exc:
            mark_job_failed(job, f"Task queue unavailable: {type(exc).__name__}")
            db.commit()
            raise
        job.celery_task_id = task.id
        db.commit()
        return job.id, task.id


@celery_app.task(name="research_radar.record_search")
def record_search(member_profile_id: int, query: str) -> dict[str, object]:
    from app.services.profile_learning import record_search_event, update_inferred_profile

    with SessionLocal() as session:
        record_search_event(session, member_profile_id, query)
        # SessionLocal uses autoflush=False; flush so recompute sees new events.
        session.flush()
        update_inferred_profile(session, member_profile_id)
        session.commit()
        return {"ok": True, "member_profile_id": member_profile_id}


@celery_app.task(name="research_radar.daily_profile_decay")
def daily_profile_decay() -> dict[str, object]:
    from app.services.profile_learning import daily_decay_all

    with SessionLocal() as session:
        result: dict[str, object] = dict(daily_decay_all(session))
        session.commit()
        logger.info(
            "profile decay: profiles=%s purged_events=%s",
            result.get("profiles"),
            result.get("purged_events"),
        )
        return result


@celery_app.task(name="research_radar.push_weekly_reports")
def push_weekly_reports() -> dict[str, object]:
    from app.services.supervisor import SupervisorService
    from app.services.weekly_report_card import WeeklyReportCardBuilder

    settings = get_settings()
    if settings.single_user_mode:
        return {"pushed": 0, "failed": 0}
    pushed = 0
    failed = 0
    with SessionLocal() as session:
        chats = delivery_chats(session, settings)
        for chat in chats:
            try:
                service = SupervisorService(session)
                report = service.generate_weekly_report(chat.chat_id)
                report_data: dict[str, object] = report.get("report_data", {})  # type: ignore[assignment]
                week_start = chat_id_to_date(report, "week_start")
                week_end = chat_id_to_date(report, "week_end")
                existing = session.scalar(
                    select(SupervisorWeeklyReport).where(
                        SupervisorWeeklyReport.chat_id == chat.chat_id,
                        SupervisorWeeklyReport.week_start == week_start,
                    )
                )
                if existing is not None and existing.pushed_at is not None:
                    continue
                card = WeeklyReportCardBuilder.build(
                    chat_name=chat.chat_name or chat.chat_id,
                    week_start=week_start,
                    week_end=week_end,
                    report_data=report_data,
                )
                request_id = str(
                    uuid5(NAMESPACE_URL, f"weekly-report:{chat.chat_id}:{week_start.isoformat()}")
                )
                FeishuService().send_card(chat.chat_id, card, request_id=request_id)

                if existing is not None:
                    existing.pushed_at = datetime.now(UTC)
                session.commit()
                pushed += 1
            except Exception:
                session.rollback()
                logger.exception("weekly report push failed chat=%s", chat.chat_id)
                failed += 1
    return {"pushed": pushed, "failed": failed}


def chat_id_to_date(report: dict[str, object], key: str) -> date:
    val = report.get(key, "")
    if isinstance(val, str) and val:
        return date.fromisoformat(val)
    return datetime.now(ZoneInfo(get_settings().schedule_timezone)).date()


@celery_app.task(name="research_radar.recover_primary_model")
def recover_primary_model() -> dict[str, object]:
    from app.services.alerting import AlertService
    from app.services.llm_fallback import (
        PROVIDER_PRIMARY,
        active_provider,
        model_in_use,
        switch_to_primary,
    )
    from app.services.llm_service import LlmService

    provider = active_provider()
    if provider == PROVIDER_PRIMARY:
        return {"recovered": False, "reason": "already_on_primary"}

    # Emit a model_downgrade alert the first time we notice fallback.
    with SessionLocal() as session:
        current_model = model_in_use()
        AlertService.create_switch_alert(
            session,
            "model_downgrade",
            f"[模型降级] LLM 已切换到备用模型: {current_model}",
            "critical",
        )
        session.commit()

    # Probe primary directly (bypassing active fallback routing).
    try:
        llm = LlmService()
        recovered_model = llm.probe_primary()
        switch_to_primary()
        logger.info("Recovered primary LLM model after fallback")
        with SessionLocal() as session:
            AlertService.create_switch_alert(
                session,
                "model_recovery",
                "[模型恢复] LLM 已切回主模型: " + recovered_model,
                "warning",
            )
            session.commit()
        return {"recovered": True}
    except Exception:
        logger.warning("Primary LLM recovery probe failed; staying on fallback")
        return {"recovered": False, "reason": "probe_failed"}


def enqueue_record_search(member_profile_id: int, query: str) -> str | None:
    try:
        task = record_search.delay(member_profile_id, query)
        return str(task.id)
    except Exception:
        logger.exception("Failed to enqueue profile search event for member %s", member_profile_id)
        return None


@celery_app.task(name="research_radar.process_feedback")
def process_feedback(member_profile_id: int, paper_id: int, action: str) -> dict[str, object]:
    from app.db.models import Paper
    from app.services.feedback import (
        INTEREST_ACTIONS,
        PROFILE_LEARNING_ACTIONS,
        latest_interest_action,
        topics_for_paper,
    )
    from app.services.profile_learning import (
        FEEDBACK_EVENT_TYPES,
        record_feedback_event,
        update_inferred_profile,
    )

    if action not in PROFILE_LEARNING_ACTIONS:
        return {"ok": True, "skipped": True, "reason": "action_not_for_profile_learning"}
    event_type = FEEDBACK_EVENT_TYPES.get(action)

    with SessionLocal() as session:
        if isinstance(session, Session) and event_type is not None:
            session.execute(
                select(MemberProfile.id)
                .where(MemberProfile.id == member_profile_id)
                .with_for_update()
            )
            # Only the current choice can be learned. An older identical choice
            # before a correction is not a duplicate of the new choice.
            event_types = [event_type]
            if action in INTEREST_ACTIONS:
                if latest_interest_action(session, member_profile_id, paper_id) != action:
                    return {"ok": True, "skipped": True, "reason": "superseded"}
                event_types = [FEEDBACK_EVENT_TYPES[a] for a in INTEREST_ACTIONS]
            last_event_type = session.scalar(
                select(ProfileEvent.event_type)
                .where(
                    ProfileEvent.member_profile_id == member_profile_id,
                    ProfileEvent.event_type.in_(event_types),
                    ProfileEvent.payload["paper_id"].as_integer() == paper_id,
                )
                .order_by(ProfileEvent.created_at.desc(), ProfileEvent.id.desc())
                .limit(1)
            )
            if last_event_type == event_type:
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": "already_processed",
                    "member_profile_id": member_profile_id,
                    "paper_id": paper_id,
                    "action": action,
                }
        paper = session.get(Paper, paper_id)
        topics = topics_for_paper(session, paper) if paper is not None else []
        record_feedback_event(
            session,
            member_profile_id,
            paper_id,
            action,
            topics=topics,
        )
        # SessionLocal uses autoflush=False; flush so recompute sees new events.
        session.flush()
        update_inferred_profile(session, member_profile_id)
        session.commit()
        logger.info(
            "feedback processed member=%s paper=%s action=%s topics=%s",
            member_profile_id,
            paper_id,
            action,
            topics,
        )
        return {
            "ok": True,
            "member_profile_id": member_profile_id,
            "paper_id": paper_id,
            "action": action,
            "topics": topics,
        }


def enqueue_process_feedback(member_profile_id: int, paper_id: int, action: str) -> str | None:
    try:
        task = process_feedback.delay(member_profile_id, paper_id, action)
        return str(task.id)
    except Exception:
        logger.exception(
            "Failed to enqueue process_feedback member=%s paper=%s",
            member_profile_id,
            paper_id,
        )
        return None


@celery_app.task(name="research_radar.process_comment")
def process_comment(comment_id: int) -> dict[str, object]:
    """Analyze a paper comment (LLM topics + sentiment, rule-based fallback)
    and feed the result into profile learning."""
    from app.db.models import Paper, PaperComment
    from app.services.feedback import topics_for_paper
    from app.services.profile_learning import record_feedback_event, update_inferred_profile

    with SessionLocal() as session:
        comment = session.get(PaperComment, comment_id)
        if comment is None:
            return {"ok": False, "reason": "comment_not_found"}
        if comment.analysis_status != "pending":
            return {"ok": True, "skipped": True, "reason": "already_analyzed"}
        snapshot_profile_id = comment.member_profile_id
        snapshot_paper_id = comment.paper_id
        snapshot_content = comment.content
        paper = session.get(Paper, comment.paper_id)
        paper_topics = topics_for_paper(session, paper) if paper is not None else []
        paper_title = paper.title if paper is not None else ""

    # LLM call outside the DB session so a slow model never holds a connection.
    sentiment = "positive"
    topics = paper_topics
    status = "fallback"
    try:
        from app.services.llm_service import LlmService

        analysis = LlmService().analyze_comment(snapshot_content, paper_title, paper_topics)
        sentiment = analysis.sentiment
        status = "done"
        if analysis.topics:
            topics = analysis.topics
    except Exception:
        logger.warning(
            "comment analysis failed comment=%s; using fallback", comment_id, exc_info=True
        )

    with SessionLocal() as session:
        session_obj: object = session
        if isinstance(session_obj, Session):
            comment = session_obj.scalar(
                select(PaperComment)
                .where(PaperComment.id == comment_id)
                .with_for_update()
            )
        else:
            comment = session.get(PaperComment, comment_id)
        if comment is None:
            return {"ok": False, "reason": "comment_not_found"}
        if comment.analysis_status != "pending":
            return {"ok": True, "skipped": True, "reason": "already_analyzed"}
        comment.sentiment = sentiment
        comment.topics = topics
        comment.analysis_status = status
        # Neutral comments are archived but do not move the profile either way.
        if sentiment != "neutral":
            action = "comment_positive" if sentiment == "positive" else "comment_negative"
            record_feedback_event(
                session,
                snapshot_profile_id,
                snapshot_paper_id,
                action,
                topics=topics,
            )
            # SessionLocal uses autoflush=False; flush so recompute sees new events.
            session.flush()
            update_inferred_profile(session, snapshot_profile_id)
        session.commit()
        logger.info(
            "comment processed id=%s member=%s paper=%s sentiment=%s status=%s topics=%s",
            comment_id,
            snapshot_profile_id,
            snapshot_paper_id,
            sentiment,
            status,
            topics,
        )
        return {
            "ok": True,
            "comment_id": comment_id,
            "sentiment": sentiment,
            "analysis_status": status,
            "topics": topics,
        }


def enqueue_process_comment(comment_id: int) -> str | None:
    try:
        task = process_comment.delay(comment_id)
        return str(task.id)
    except Exception:
        logger.exception("Failed to enqueue process_comment comment=%s", comment_id)
        return None


@celery_app.task(name="research_radar.check_digest_alerts")
def check_digest_alerts() -> dict[str, object]:
    """Beat-driven: every 10 min, evaluate today's DigestMetrics and fire
    alerts if thresholds are crossed. Best-effort notification via Feishu."""
    from app.services.alerting import AlertService

    with SessionLocal() as session:
        records = AlertService(session).run()
    if records:
        logger.info("emitted %d new alert(s)", len(records))
    return {"evaluated": True, "new_alerts": len(records)}


@celery_app.task(name="research_radar.cleanup_stale_records")
def cleanup_stale_records() -> dict[str, int]:
    """Daily maintenance: prune expired paper query cache rows and aged audit logs."""
    from app.db.models import AdminAuditLog
    from app.db.models_paper_insights import PaperQueryCache

    now = datetime.now(UTC)
    cache_cutoff = now - timedelta(days=7)
    audit_cutoff = now - timedelta(days=90)
    with SessionLocal() as session:
        cache_res = session.execute(
            delete(PaperQueryCache).where(PaperQueryCache.expires_at < cache_cutoff)
        )
        audit_res = session.execute(
            delete(AdminAuditLog).where(AdminAuditLog.created_at < audit_cutoff)
        )
        session.commit()
    purged_cache = int(getattr(cache_res, "rowcount", 0) or 0)
    purged_audit = int(getattr(audit_res, "rowcount", 0) or 0)
    if purged_cache or purged_audit:
        logger.info(
            "cleanup_stale_records: query_cache=%d audit_logs=%d",
            purged_cache,
            purged_audit,
        )
    return {"purged_query_cache": purged_cache, "purged_audit_logs": purged_audit}
