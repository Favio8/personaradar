from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.db.models import JobRun, JobStatus, ProfileEvent
from app.db.session import get_db
from app.services.jobs import mark_job_failed
from app.services.member_chats import profile_for_open_id
from app.services.profile_learning import empty_profile_data
from app.services.radar_scan import QUEUE_TIMEOUT, find_scan, request_scan, scan_payload
from app.workers.radar_tasks import run_workspace_scan

router = APIRouter(prefix="/api/member/radar", tags=["personal-workspace"])
Member = Annotated[MemberPrincipal, Depends(require_member)]
Db = Annotated[Session, Depends(get_db)]


@router.post("/run-now", status_code=202)
def run_now(principal: Member, session: Db) -> dict[str, object]:
    settings = get_settings()
    if not (
        settings.openai_base_url.strip()
        and settings.openai_model.strip()
        and settings.openai_api_key.get_secret_value()
    ):
        raise HTTPException(503, "请先配置兼容模型的地址、名称与 API Key，再启动扫描。")
    job, created = request_scan(session, principal.account_id)
    session.commit()
    if created:
        try:
            run_workspace_scan.apply_async(
                args=[job.id], task_id=job.id, expires=QUEUE_TIMEOUT, retry=False
            )
        except (OperationalError, OSError) as exc:
            current = session.get(JobRun, job.id, with_for_update=True, populate_existing=True)
            if current is not None and current.status == JobStatus.PENDING:
                message = "扫描任务未能排队，请检查 Redis 和任务 Worker 后重试。"
                mark_job_failed(current, message)
                session.commit()
                raise HTTPException(503, message) from exc
    session.refresh(job)
    return scan_payload(job)


@router.get("/scans/latest")
def latest_scan(principal: Member, session: Db) -> dict[str, object] | None:
    job = find_scan(session, principal.account_id)
    return scan_payload(job) if job else None


@router.get("/scans/{scan_id}")
def get_scan(scan_id: str, principal: Member, session: Db) -> dict[str, object]:
    job = find_scan(session, principal.account_id, scan_id)
    if job is None:
        raise HTTPException(404, "扫描任务不存在。")
    return scan_payload(job)


@router.get("/profile-events")
def profile_events(
    principal: Member,
    session: Db,
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    profile = profile_for_open_id(session, principal.open_id)
    if profile is None:
        raise HTTPException(404, "个人画像不存在。")
    layers = {**empty_profile_data(), **(profile.profile_data or {})}
    events = session.scalars(
        select(ProfileEvent)
        .where(ProfileEvent.member_profile_id == profile.id)
        .order_by(ProfileEvent.created_at.desc(), ProfileEvent.id.desc())
        .limit(limit)
    )
    return {
        "layers": layers,
        "events": [
            {
                "id": row.id,
                "type": row.event_type,
                "created_at": row.created_at,
                "topics": (row.payload or {}).get("topics", []),
                "query": (row.payload or {}).get("search_query"),
                "weight_delta": (row.payload or {}).get("weight_delta"),
            }
            for row in events
        ],
    }
