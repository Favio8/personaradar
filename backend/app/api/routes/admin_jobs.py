from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.security import require_admin
from app.db.session import get_db
from app.schemas.jobs import (
    DailyDigestRequest,
    JobAccepted,
    JobStatusResponse,
    SearchPapersRequest,
)
from app.services.jobs import get_job
from app.workers.tasks import enqueue_digest

router = APIRouter(
    prefix="/api/admin/jobs",
    tags=["admin-jobs"],
    dependencies=[Depends(require_admin)],
)


@router.post("/daily-digest", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
def create_daily_digest(request: DailyDigestRequest) -> JobAccepted:
    job_id, task_id = enqueue_digest("manual_digest", request.chat_id)
    return JobAccepted(job_id=job_id, task_id=task_id)


@router.post("/search", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
def search_papers(request: SearchPapersRequest) -> JobAccepted:
    job_id, task_id = enqueue_digest(
        "manual_search",
        request.chat_id,
        query=request.query,
        max_results=request.max_results,
    )
    return JobAccepted(job_id=job_id, task_id=task_id)


@router.get("/{job_id}", response_model=JobStatusResponse)
def read_job(
    job_id: str,
    session: Annotated[Session, Depends(get_db)],
) -> JobStatusResponse:
    job = get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return JobStatusResponse(
        job_id=job.id,
        kind=job.kind,
        status=job.status,
        chat_id=job.chat_id,
        progress=job.progress,
        result=job.result,
        error=job.error,
    )
