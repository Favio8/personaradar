from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import JobRun, JobStatus


class JobCancelledError(RuntimeError):
    pass


class ScanTimeoutError(JobCancelledError):
    """Raised when a scan exhausts its wall-clock time budget."""


def create_job(
    session: Session,
    kind: str,
    chat_id: str | None = None,
    *,
    parameters: dict[str, object] | None = None,
    scheduled_for: datetime | None = None,
    dedupe_key: str | None = None,
    digest_date: date | None = None,
) -> JobRun:
    job = JobRun(
        kind=kind,
        chat_id=chat_id,
        parameters=parameters or {},
        scheduled_for=scheduled_for,
        dedupe_key=dedupe_key,
        digest_date=digest_date,
    )
    session.add(job)
    session.flush()
    return job


def get_job(session: Session, job_id: str) -> JobRun | None:
    return session.scalar(select(JobRun).where(JobRun.id == job_id))


def mark_job_running(job: JobRun) -> None:
    job.status = JobStatus.RUNNING.value
    job.started_at = datetime.now(UTC)
    job.finished_at = None
    job.error = None
    job.progress = 1


def mark_job_completed(job: JobRun, result: dict[str, object]) -> None:
    job.status = JobStatus.COMPLETED.value
    job.progress = 100
    job.result = result
    job.error = None
    job.finished_at = datetime.now(UTC)


def mark_job_failed(job: JobRun, error: str) -> None:
    job.status = JobStatus.FAILED.value
    job.error = error[:4000]
    job.finished_at = datetime.now(UTC)


def mark_job_cancel_requested(job: JobRun) -> None:
    job.status = JobStatus.CANCEL_REQUESTED.value
    job.error = None


def mark_job_cancelled(job: JobRun, *, forced: bool = False) -> None:
    job.status = JobStatus.CANCELLED.value
    job.error = None
    job.finished_at = datetime.now(UTC)
    job.result = {
        **job.result,
        "cancelled": True,
        "forced": forced,
        "cancelled_at": job.finished_at.isoformat(),
    }
