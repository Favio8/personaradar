"""Supervisor board admin APIs."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import require_admin
from app.db.models import FeishuChat
from app.db.session import get_db
from app.services.supervisor import ALL_SCOPE, CHAT_SCOPE, SupervisorService

router = APIRouter(
    prefix="/api/admin/supervisor",
    tags=["admin-supervisor"],
    dependencies=[Depends(require_admin)],
)


def _require_chat(session: Session, chat_id: str) -> FeishuChat:
    chat = session.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


def _resolve_chat_ids(
    session: Session,
    *,
    scope: Literal["chat", "all"],
    chat_id: str | None,
) -> list[str]:
    service = SupervisorService(session)
    if scope == ALL_SCOPE:
        ids = service.list_enabled_chat_ids()
        if not ids:
            raise HTTPException(status_code=404, detail="No enabled chats")
        return ids
    if not chat_id:
        raise HTTPException(status_code=422, detail="chat_id is required when scope=chat")
    _require_chat(session, chat_id)
    return [chat_id]


@router.get("/fleet-summary")
def supervisor_fleet_summary(
    session: Annotated[Session, Depends(get_db)],
    enabled_only: bool = Query(True),
) -> dict[str, object]:
    items = SupervisorService(session).list_chat_fleet_summary(enabled_only=enabled_only)
    return {"items": items, "total": len(items)}


@router.get("/overview")
def supervisor_overview(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
) -> dict[str, object]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    payload = SupervisorService(session).get_overview(chat_ids)
    payload["scope"] = scope
    return payload


@router.get("/coverage-matrix")
def supervisor_coverage_matrix(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
) -> dict[str, object]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    return SupervisorService(session).get_coverage_matrix(chat_ids)


@router.get("/cross-topics")
def supervisor_cross_topics(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
) -> list[dict[str, object]]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    return SupervisorService(session).get_cross_topics(chat_ids)


@router.get("/direction-gaps")
def supervisor_direction_gaps(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
) -> list[dict[str, object]]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    return SupervisorService(session).get_direction_gaps(chat_ids)


@router.get("/seminar-picks")
def supervisor_seminar_picks(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
) -> list[dict[str, object]]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    return SupervisorService(session).get_seminar_picks(chat_ids)


@router.post("/generate-report")
def supervisor_generate_report(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
) -> dict[str, object]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    service = SupervisorService(session)
    if scope == ALL_SCOPE or len(chat_ids) > 1:
        result = service.generate_weekly_reports_for_chats(chat_ids)
        session.commit()
        return result
    result = service.generate_weekly_report(chat_ids[0])
    session.commit()
    return result


@router.get("/reports")
def supervisor_list_reports(
    session: Annotated[Session, Depends(get_db)],
    scope: Literal["chat", "all"] = Query(CHAT_SCOPE),
    chat_id: str | None = Query(default=None, min_length=3),
    limit: int = Query(12, ge=1, le=50),
) -> dict[str, object]:
    chat_ids = _resolve_chat_ids(session, scope=scope, chat_id=chat_id)
    items = SupervisorService(session).list_reports(chat_ids, limit=limit)
    return {"items": items, "total": len(items), "scope": scope}
