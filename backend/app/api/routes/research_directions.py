"""Member API for research directions and the personal academic profile (PRD 3.9)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.db.models_research_directions import DirectionPaperReference
from app.db.session import get_db
from app.schemas.research_directions import (
    DirectionConfirmRequest,
    DirectionCreateRequest,
    DirectionGenerateRequest,
    DirectionPaperCreateRequest,
    DirectionPaperEditRequest,
    DirectionPaperVerifyRequest,
    DirectionPatchRequest,
)
from app.services import direction_papers, research_directions
from app.services.direction_files import read_file, save_upload
from app.services.direction_generation import (
    create_task,
    mark_enqueue_failed,
    task_payload,
)
from app.services.research_directions import DirectionError
from app.workers.direction_tasks import enqueue_direction_generation, enqueue_resolve_paper

router = APIRouter(prefix="/api/member", tags=["research-directions"])


def _fail(exc: DirectionError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


def _require_enabled() -> None:
    if not get_settings().directions_available:
        raise DirectionError("feature_disabled", "研究方向功能尚未开放", 403)


def _limits() -> dict[str, int]:
    settings = get_settings()
    return {
        "max_directions": settings.rd_max_directions,
        "name_min": settings.rd_name_min_chars,
        "name_max": settings.rd_name_max_chars,
        "description_min": settings.rd_description_min_chars,
        "description_max": settings.rd_description_max_chars,
        "confirm_min_papers": settings.rd_confirm_min_papers,
        "confirm_max_papers": settings.rd_confirm_max_papers,
        "max_excluded_topics": settings.rd_max_excluded_topics,
        "max_excluded_topic_chars": settings.rd_max_excluded_topic_chars,
        "max_upload_mb": settings.rd_max_upload_mb,
        "daily_generation_limit": settings.rd_daily_generation_limit,
    }


@router.get("/research-directions")
def list_directions(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    include_archived: bool = False,
) -> dict[str, object]:
    settings = get_settings()
    if not settings.directions_available:
        return {"enabled": False, "limits": _limits(), "items": []}
    return {
        "enabled": True,
        "recommendations_enabled": settings.use_confirmed_directions,
        "limits": _limits(),
        "items": research_directions.list_directions(
            session, principal.account_id, include_archived=include_archived
        ),
    }


@router.post("/research-directions", status_code=201)
def create_direction(
    payload: DirectionCreateRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = research_directions.create_direction(
            session,
            principal.account_id,
            name=payload.name,
            description=payload.description,
            relation_type=payload.relation_type,
            excluded_topics=payload.excluded_topics,
        )
        session.commit()
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    return {
        "id": direction.id,
        "draft_revision": direction.draft_revision,
        "direction": research_directions.get_direction_detail(
            session, principal.account_id, direction.id
        ),
    }


@router.get("/research-directions/{direction_id}")
def get_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        return research_directions.get_direction_detail(session, principal.account_id, direction_id)
    except DirectionError as exc:
        raise _fail(exc) from exc


@router.patch("/research-directions/{direction_id}")
def update_direction(
    direction_id: int,
    payload: DirectionPatchRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        research_directions.update_draft(session, principal.account_id, direction_id, payload)
        session.commit()
        return research_directions.get_direction_detail(session, principal.account_id, direction_id)
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/research-directions/{direction_id}/papers", status_code=201)
def add_paper(
    direction_id: int,
    payload: DirectionPaperCreateRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        ref, duplicate = direction_papers.create_reference(
            session,
            principal.account_id,
            direction_id,
            expected_revision=payload.expected_revision,
            input_kind=payload.input_kind,
            reference_role=payload.reference_role,
            raw_input=payload.value,
        )
        session.commit()
        if not duplicate:
            task_id = enqueue_resolve_paper(ref.id)
            if task_id is None:
                # Local deployments may run without a broker: resolve inline.
                inline_ref = session.get(DirectionPaperReference, ref.id)
                if inline_ref is not None:
                    direction_papers.resolve_reference_entry(session, inline_ref)
                    session.commit()
        stored = session.get(DirectionPaperReference, ref.id)
        direction = research_directions.load_direction(session, principal.account_id, direction_id)
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    if stored is None:
        raise HTTPException(status_code=404, detail="代表论文条目不存在")
    return {
        "duplicate": duplicate,
        "paper": research_directions.serialize_ref(stored),
        "draft_revision": direction.draft_revision,
    }


@router.post("/research-directions/{direction_id}/papers/upload", status_code=201)
async def upload_paper(
    direction_id: int,
    request: Request,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    expected_revision: int | None = Query(default=None, ge=1),
    reference_role: Literal["representative", "background"] = "representative",
) -> dict[str, object]:
    settings = get_settings()
    limit = settings.rd_max_upload_mb * 1024 * 1024
    filename = request.headers.get("x-filename") or "uploaded.pdf"
    if request.headers.get("x-filename-encoding") == "utf-8":
        filename = unquote(filename, encoding="utf-8", errors="replace")
    content_type = request.headers.get("content-type") or "application/pdf"
    try:
        _require_enabled()
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise HTTPException(
                status_code=413,
                detail={"code": "file_too_large", "message": "PDF 超过大小上限"},
            )
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > limit:
                raise HTTPException(
                    status_code=413,
                    detail={"code": "file_too_large", "message": "PDF 超过大小上限"},
                )
            chunks.extend(chunk)
        data = bytes(chunks)

        def _persist_upload() -> dict[str, object]:
            digest = hashlib.sha256(data).hexdigest()
            direction = research_directions.lock_direction(
                session, principal.account_id, direction_id
            )
            if direction.archived_at is not None:
                raise DirectionError("archived", "已归档方向需先恢复再编辑", 409)
            if expected_revision is not None and expected_revision != direction.draft_revision:
                raise DirectionError("revision_conflict", "草稿已变化，请加载最新内容后再上传", 409)
            existing = session.scalar(
                select(DirectionPaperReference).where(
                    DirectionPaperReference.scope_key
                    == research_directions.draft_scope(direction.id),
                    DirectionPaperReference.dedupe_key == f"file:{digest}",
                )
            )
            if existing is not None:
                session.commit()
                return {
                    "duplicate": True,
                    "paper": research_directions.serialize_ref(existing),
                    "draft_revision": direction.draft_revision,
                }
            file_row = save_upload(
                session,
                principal.account_id,
                filename=filename,
                content_type=content_type,
                data=data,
                settings=settings,
            )
            ref, duplicate = direction_papers.create_reference(
                session,
                principal.account_id,
                direction_id,
                expected_revision=research_directions.load_direction(
                    session, principal.account_id, direction_id
                ).draft_revision,
                input_kind="pdf_upload",
                reference_role=reference_role,
                raw_input=filename,
                dedupe_key=f"file:{digest}",
                private_file_id=file_row.id,
            )
            session.commit()
            if not duplicate and enqueue_resolve_paper(ref.id) is None:
                ref.parse_status = "failed"
                ref.parse_error = "解析队列暂不可用，文件已保存，请稍后重试"
                session.commit()
            return {
                "duplicate": duplicate,
                "paper": research_directions.serialize_ref(ref),
                "draft_revision": direction.draft_revision,
            }

        return await run_in_threadpool(_persist_upload)
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except ValueError as exc:
        session.rollback()
        raise HTTPException(
            status_code=422, detail={"code": "invalid_pdf", "message": str(exc)}
        ) from exc


@router.post("/research-directions/{direction_id}/papers/{ref_id}/resolve")
def resolve_paper(
    direction_id: int,
    ref_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    expected_revision: int | None = Query(default=None, ge=1),
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = research_directions.lock_direction(session, principal.account_id, direction_id)
        if direction.archived_at is not None:
            raise DirectionError("archived", "已归档方向需先恢复再解析", 409)
        if expected_revision is not None and direction.draft_revision != expected_revision:
            raise DirectionError("revision_conflict", "草稿已变化，请加载最新内容后重试", 409)
        ref = session.get(DirectionPaperReference, ref_id)
        if ref is None or ref.direction_id != direction.id or ref.version_id is not None:
            raise DirectionError("not_found", "代表论文条目不存在", 404)
        if ref.input_kind == "pdf_upload":
            if ref.private_file_id is None:
                raise DirectionError("pdf_expired", "原 PDF 不可用，请重新添加文件。", 422)
            try:
                read_file(session, principal.account_id, ref.private_file_id)
            except DirectionError as exc:
                raise DirectionError("pdf_expired", "原 PDF 已过期，请重新添加文件。", 422) from exc
        ref.parse_status = "pending"
        ref.parse_error = None
        ref.user_verified_at = None
        ref.updated_at = datetime.now(UTC)
        direction.draft_revision += 1
        direction.generated_revision = None
        direction.draft_status = "draft"
        session.commit()
        if enqueue_resolve_paper(ref.id) is None:
            ref.parse_status = "failed"
            ref.parse_error = "解析队列暂不可用，请稍后重试"
            session.commit()
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    return {
        "paper": research_directions.serialize_ref(ref),
        "draft_revision": direction.draft_revision,
    }


@router.patch("/research-directions/{direction_id}/papers/{ref_id}")
def edit_paper(
    direction_id: int,
    ref_id: int,
    payload: DirectionPaperEditRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        ref = direction_papers.edit_reference(
            session,
            principal.account_id,
            direction_id,
            ref_id,
            expected_revision=payload.expected_revision,
            value=payload.value,
            title=payload.title,
            abstract=payload.abstract,
        )
        session.commit()
        if ref.parse_status == "pending" and enqueue_resolve_paper(ref.id) is None:
            ref.parse_status = "failed"
            ref.parse_error = "解析队列暂不可用，请稍后重试"
            session.commit()
        return {"paper": research_directions.serialize_ref(ref)}
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/research-directions/{direction_id}/papers/verify")
def verify_paper(
    direction_id: int,
    payload: DirectionPaperVerifyRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        ref = direction_papers.verify_reference(
            session,
            principal.account_id,
            direction_id,
            expected_revision=payload.expected_revision,
            ref_id=payload.ref_id,
            paper_id=payload.paper_id,
            candidate_index=payload.candidate_index,
            verified=payload.verified,
        )
        session.commit()
        direction = research_directions.load_direction(session, principal.account_id, direction_id)
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    return {
        "paper": research_directions.serialize_ref(ref),
        "draft_revision": direction.draft_revision,
    }


@router.post("/research-directions/{direction_id}/generate", status_code=202)
def generate_direction(
    direction_id: int,
    payload: DirectionGenerateRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        settings = get_settings()
        if settings.desktop_managed and settings.llm_provider == "ollama":
            from app.services.llm_service import (
                LlmConfigurationError,
                LlmUnavailableError,
                probe_ollama_readiness,
            )

            try:
                probe_ollama_readiness(settings)
            except (LlmConfigurationError, LlmUnavailableError) as exc:
                raise DirectionError(
                    "model_unavailable", "请先在「设置 → 连接」准备所选文本模型，再整理画像。", 503
                ) from exc
        task, created = create_task(
            session,
            principal.account_id,
            direction_id,
            expected_revision=payload.expected_revision,
        )
        session.commit()
        if created:
            task_id = enqueue_direction_generation(task.id)
            if task_id is None:
                mark_enqueue_failed(session, task, "任务队列不可用，请稍后重试")
                session.commit()
                raise DirectionError("enqueue_failed", "生成任务入队失败，请稍后重试", 503)
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    return {
        "task_id": task.id,
        "status": task.status,
        "phase": task.phase,
        "reused": not created,
    }


@router.get("/research-direction-tasks/{task_id}")
def get_task(
    task_id: str,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        return task_payload(session, principal.account_id, task_id)
    except DirectionError as exc:
        raise _fail(exc) from exc


@router.post("/research-directions/{direction_id}/confirm")
def confirm_direction(
    direction_id: int,
    payload: DirectionConfirmRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        research_directions.confirm_direction(
            session,
            principal.account_id,
            direction_id,
            expected_revision=payload.expected_revision,
            acknowledge_conflicts=payload.acknowledge_conflicts,
        )
        session.commit()
        detail = research_directions.get_direction_detail(
            session, principal.account_id, direction_id
        )
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    return {"confirmed": True, "direction": detail}


@router.post("/research-directions/{direction_id}/archive")
def archive_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        research_directions.archive_direction(session, principal.account_id, direction_id)
        session.commit()
        return {"archived": True}
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/research-directions/{direction_id}/restore")
def restore_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        research_directions.restore_direction(session, principal.account_id, direction_id)
        session.commit()
        return {"restored": True, "requires_confirmation": True}
    except DirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.get("/research-directions/{direction_id}/history")
def direction_history(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        return research_directions.history(session, principal.account_id, direction_id)
    except DirectionError as exc:
        raise _fail(exc) from exc


@router.get("/academic-profile")
def academic_profile(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    settings = get_settings()
    if not settings.directions_available:
        return {"enabled": False, "has_confirmed_directions": False, "directions": []}
    return {
        "enabled": True,
        "generated_at": datetime.now(UTC),
        **research_directions.account_profile(session, principal.account_id),
    }
