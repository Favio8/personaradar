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
