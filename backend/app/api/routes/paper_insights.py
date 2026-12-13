from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.security import (
    AdminPrincipal,
    MemberPrincipal,
    atomic_incr_with_ttl,
    require_admin,
    require_member,
)
from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import PaidSearchReceipt, Paper
from app.db.models_paper_insights import (
    PaperDailyUsage,
    PaperDocument,
    PaperQueryCache,
    PaperReviewTask,
)
from app.db.session import get_db
from app.services.paper_documents import read_document
from app.services.paper_reviews import current_review, enqueue_review
from app.services.paper_views import discovery_list, paper_detail
from app.services.sources.openalex import openalex_pause_key

member_router = APIRouter(
    prefix="/api/member", tags=["paper-insights"], dependencies=[Depends(require_member)]
)
admin_router = APIRouter(
    prefix="/api/admin", tags=["paper-insights"], dependencies=[Depends(require_admin)]
)


@member_router.get("/paper-discovery")
def member_discovery(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    lane: Literal["recent", "classic"] = "recent",
    q: str = Query("", max_length=200),
    direction_kind: Literal["personal", "lab"] | None = None,
    direction_id: int | None = None,
    year: int | None = Query(None, ge=1800, le=2200),
    review_status: str | None = None,
    sort: Literal["relevance", "year_asc", "year_desc"] = "relevance",
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=50),
) -> dict[str, object]:
    return discovery_list(
        session,
        get_settings(),
        account_id=principal.account_id,
        open_id=principal.open_id,
        lane=lane,
        q=q,
        direction_kind=direction_kind,
        direction_id=direction_id,
        year=year,
        review_status=review_status,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@member_router.get("/papers/{paper_id}/review")
def member_paper_review(
    paper_id: int,
    session: Annotated[Session, Depends(get_db)],
    principal: Annotated[MemberPrincipal, Depends(require_member)],
) -> dict[str, object]:
    return paper_detail(session, paper_id, get_settings(), viewer_account_id=principal.account_id)


def retry_paper(session: Session, paper_id: int, *, requested_by: str) -> dict[str, object]:
    settings = get_settings()
    if not settings.paper_review_enabled:
        raise HTTPException(409, "全文评审尚未启用")
    paper = session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(404, "论文不存在")
    task = enqueue_review(session, paper, settings, retry=True, requested_by=requested_by)
    return {"task_id": task.id, "status": task.status, "generation": task.generation}


@member_router.post("/papers/{paper_id}/review-retry", status_code=202)
def retry_member_review(
    paper_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from app.services.material_candidates import paper_readable

    paper = session.get(Paper, paper_id)
    if paper is None or not paper_readable(session, paper, principal.account_id):
        raise HTTPException(404, "论文来源当前不可访问")
    redis = get_redis()
    key = f"paper-review-retry:{principal.open_id}:{int(datetime.now(UTC).timestamp()) // 60}"
    try:
        count = atomic_incr_with_ttl(redis, key, 120)
        if count > get_settings().paper_review_retry_per_minute:
            raise HTTPException(429, "评审请求过于频繁，请稍后重试")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "评审请求限流服务暂不可用") from exc
    return retry_paper(session, paper_id, requested_by=principal.open_id)


@admin_router.get("/papers/{paper_id}/review/document")
def admin_review_document(paper_id: int, session: Annotated[Session, Depends(get_db)]) -> Response:
    return review_document(session, paper_id)


@member_router.get("/papers/{paper_id}/review/document")
def member_review_document(
    paper_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> Response:
    return review_document(session, paper_id, principal.account_id)


def review_document(session: Session, paper_id: int, account_id: int | None = None) -> Response:
    from app.services.material_candidates import paper_readable, review_source_visible

    settings = get_settings()
    paper = session.get(Paper, paper_id)
    if paper is None or not paper_readable(session, paper, account_id):
        raise HTTPException(404, "论文来源当前不可访问")
    review = current_review(session, paper, settings) if paper is not None else None
    if review is not None and not review_source_visible(session, review.usage, account_id):
        review = None
    document = session.get(PaperDocument, review.document_id) if review else None
    if document is None:
        raise HTTPException(404, "可读取的全文尚未就绪")
    try:
        body = read_document(document.storage_key, settings)
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "全文文件暂不可用，请重试获取") from exc
    suffix = "pdf" if document.mime == "application/pdf" else "html"
    return Response(
        body,
        media_type=document.mime,
        headers={
            "Content-Disposition": f'attachment; filename="paper-{paper_id}.{suffix}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@admin_router.get("/papers/{paper_id}/review")
def admin_paper_review(
    paper_id: int, session: Annotated[Session, Depends(get_db)]
) -> dict[str, object]:
    return paper_detail(session, paper_id, get_settings(), include_usage=True)


@admin_router.get("/paper-discovery")
def admin_discovery(
    session: Annotated[Session, Depends(get_db)],
    lane: Literal["recent", "classic"] = "recent",
    q: str = Query("", max_length=200),
    direction_kind: Literal["lab"] | None = None,
    direction_id: int | None = None,
    year: int | None = Query(None, ge=1800, le=2200),
    review_status: str | None = None,
    sort: Literal["relevance", "year_asc", "year_desc"] = "relevance",
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=50),
) -> dict[str, object]:
    return discovery_list(
        session,
        get_settings(),
        lane=lane,
        q=q,
        direction_kind=direction_kind,
        direction_id=direction_id,
        year=year,
        review_status=review_status,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@admin_router.post("/papers/{paper_id}/review-retry", status_code=202)
def retry_admin_review(
    paper_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return retry_paper(session, paper_id, requested_by=f"admin:{principal.user_id or 'token'}")


@admin_router.post("/paper-discovery/run", status_code=202)
def run_discovery() -> dict[str, object]:
    from app.workers.paper_tasks import dispatch_paper_catalog

    if not get_settings().paper_discovery_enabled:
        raise HTTPException(409, "论文扩源尚未启用")
    try:
        task = dispatch_paper_catalog.delay(force=True)
    except (OperationalError, OSError) as exc:
        raise HTTPException(503, "论文扩源任务未能排队，请稍后重试") from exc
    return {"task_id": str(task.id)}


@admin_router.get("/paper-discovery/status")
def discovery_status(session: Annotated[Session, Depends(get_db)]) -> dict[str, object]:
    from app.services.paid_search import usage_totals

    settings = get_settings()
    return {
        "enabled": settings.paper_discovery_enabled,
        "review_enabled": settings.paper_review_enabled,
        "gate_enabled": settings.paper_review_gate_enabled,
        "classics_enabled": settings.paper_classics_enabled,
        "openalex_configured": bool(settings.openalex_api_key.get_secret_value()),
        "openalex_mode": "keyed" if settings.openalex_api_key.get_secret_value() else "anonymous",
        "source_pauses": [
            {"provider": "openalex", "status": row.status, "until": row.expires_at}
            for row in session.scalars(
                select(PaperQueryCache).where(
                    PaperQueryCache.key == openalex_pause_key(settings),
                    PaperQueryCache.owner == "openalex",
                    PaperQueryCache.status == "paused",
                    PaperQueryCache.expires_at > datetime.now(UTC),
                )
            )
        ],
        "review_states": {
            status: count
            for status, count in session.execute(
                select(PaperReviewTask.status, func.count()).group_by(PaperReviewTask.status)
            )
        },
        "budgets": [
            {"purpose": row.purpose, "date": row.usage_date, "count": row.count}
            for row in session.scalars(
                select(PaperDailyUsage).order_by(PaperDailyUsage.usage_date.desc()).limit(30)
            )
        ],
        "search_usage": usage_totals(session, include_scopes=True),
        "paper_search_receipts": [
            {
                "id": row.id,
                "provider": row.provider,
                "scope_kind": row.scope_kind,
                "scope_id": row.scope_id,
                "generation": row.generation,
                "status": row.status,
                "requested_at": row.requested_at,
                "reused": row.reused_count,
                "credits": row.actual_credits
                if row.actual_credits is not None
                else row.reserved_credits,
            }
            for row in session.scalars(
                select(PaidSearchReceipt)
                .where(
                    PaidSearchReceipt.scope_kind.in_(["paper_discovery", "paper_review"]),
                )
                .order_by(PaidSearchReceipt.requested_at.desc())
                .limit(30)
            )
        ],
    }
