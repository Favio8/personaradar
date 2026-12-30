"""Member portal API for lab-wide directions and shared materials."""

from __future__ import annotations

from typing import Annotated, cast
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.db.models_lab_directions import (
    AI_FAILED,
    AI_PENDING,
    PROCESSING_READY,
    LabDirectionMaterial,
    LabMaterialFile,
)
from app.db.session import get_db
from app.schemas.lab_directions import (
    LabDirectionPatch,
    LabDirectionSubmit,
    LabMaterialCreate,
    LabMaterialPatch,
    MaterialKind,
)
from app.services import lab_directions, lab_ingestion, lab_materials
from app.services.lab_directions import LabDirectionError
from app.workers.lab_direction_tasks import enqueue_lab_enrichment, enqueue_lab_material

router = APIRouter(
    prefix="/api/member/lab-directions",
    tags=["lab-directions"],
    dependencies=[Depends(require_member)],
)
paper_router = APIRouter(
    prefix="/api/member",
    tags=["lab-directions"],
    dependencies=[Depends(require_member)],
)


def _fail(exc: LabDirectionError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


def _require_enabled() -> None:
    if not get_settings().lab_directions_enabled:
        raise LabDirectionError("feature_disabled", "课题组方向功能尚未开放", 403)


def _limits() -> dict[str, int | float]:
    settings = get_settings()
    return {
        "max_upload_mb": settings.lab_max_upload_mb,
        "max_pdf_pages": settings.lab_max_pdf_pages,
        "max_materials_per_direction": settings.lab_max_materials_per_direction,
        "max_pending_per_member": settings.lab_max_pending_per_member,
        "similarity_threshold": settings.lab_similarity_threshold,
    }


def _queue_ai(session: Session, material: LabDirectionMaterial) -> None:
    task = enqueue_lab_enrichment(material.id)
    if task is None:
        material.ai_status = AI_FAILED
        material.error_message = "AI 队列暂不可用，可稍后重试"
        meta = dict(material.ai_meta or {})
        meta["enqueue_error"] = material.error_message
        material.ai_meta = meta


def _process_after_create(session: Session, material: LabDirectionMaterial) -> None:
    if material.processing_status == PROCESSING_READY:
        if material.ai_status == AI_PENDING:
            _queue_ai(session, material)
        return
    task = enqueue_lab_material(material.id)
    if task is None:
        lab_ingestion.process_material(session, material.id)
        session.refresh(material)
        if material.processing_status == PROCESSING_READY and material.ai_status == AI_PENDING:
            _queue_ai(session, material)


@router.get("")
def list_directions(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    joined_only: bool = False,
    q: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
) -> dict[str, object]:
    settings = get_settings()
    if not settings.lab_directions_enabled:
        return {
            "enabled": False,
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "limits": _limits(),
        }
    result = lab_directions.list_member(
        session, principal.account_id, q=q, page=page, page_size=page_size, joined_only=joined_only
    )
    result.update(
        {
            "enabled": True,
            "limits": _limits(),
            "memberships_enabled": settings.lab_memberships_enabled,
            "recommendations_enabled": settings.lab_recommendations_enabled,
        }
    )
    return result


@router.post("", status_code=201)
def submit_direction(
    payload: LabDirectionSubmit,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction, similar = lab_directions.submit_member(session, principal.account_id, payload)
        session.commit()
        result = lab_directions.detail(
            session,
            direction,
            viewer_account_id=principal.account_id,
            include_events=False,
        )
        result["similar"] = similar
        return result
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "duplicate_name", "message": "方向名称已被占用，请刷新后重试"},
        ) from exc


@router.get("/{direction_id}")
def get_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        return lab_directions.detail(
            session,
            direction,
            viewer_account_id=principal.account_id,
            include_events=False,
        )
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.patch("/{direction_id}")
def update_direction(
    direction_id: int,
    payload: LabDirectionPatch,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.update_direction(
            session,
            direction_id,
            payload,
            is_admin=False,
            account_id=principal.account_id,
        )
        session.commit()
        return lab_directions.detail(
            session,
            direction,
            viewer_account_id=principal.account_id,
            include_events=False,
        )
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "duplicate_name", "message": "方向名称已被占用，请刷新后重试"},
        ) from exc


@router.post("/{direction_id}/withdraw")
def withdraw_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.withdraw(session, principal.account_id, direction_id)
        session.commit()
        return lab_directions.detail(
            session,
            direction,
            viewer_account_id=principal.account_id,
            include_events=False,
        )
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/archive")
def archive_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.archive(
            session, direction_id, is_admin=False, account_id=principal.account_id
        )
        session.commit()
        return lab_directions.detail(
            session,
            direction,
            viewer_account_id=principal.account_id,
            include_events=False,
        )
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.get("/{direction_id}/materials")
def list_materials(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    kind: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        return lab_materials.list_materials(
            session,
            direction,
            kind=kind,
            status=status,
            q=q,
            page=page,
            page_size=page_size,
            viewer_account_id=principal.account_id,
        )
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.post("/{direction_id}/materials", status_code=201)
def create_material(
    direction_id: int,
    payload: LabMaterialCreate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        if payload.source_kind == "library":
            result = lab_materials.create_from_library(
                session,
                direction,
                principal.account_id,
                paper_ids=payload.paper_ids,
                kind=payload.kind,
                entry_point=payload.entry_point,
            )
            for item in result["created"]:
                raw_id = item.get("id")
                if not isinstance(raw_id, int):
                    continue
                material = session.get(LabDirectionMaterial, raw_id)
                if material is not None and material.ai_status == AI_PENDING:
                    _queue_ai(session, material)
            session.commit()
            return cast(dict[str, object], result)
        if payload.source_kind == "url":
            material, duplicate = lab_materials.create_url(
                session,
                direction,
                principal.account_id,
                url=payload.url or "",
                kind=payload.kind,
            )
        else:
            material, duplicate = lab_materials.create_manual(
                session, direction, principal.account_id, payload
            )
        session.commit()
        if not duplicate:
            _process_after_create(session, material)
            session.commit()
            session.refresh(material)
        return {
            "duplicate": duplicate,
            "material": lab_materials.serialize_material(
                material,
                viewer_account_id=principal.account_id,
                direction=direction,
            ),
        }
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "duplicate", "message": "并发写入冲突，请刷新后重试"},
        ) from exc


@router.post("/{direction_id}/materials/upload", status_code=201)
async def upload_material(
    direction_id: int,
    request: Request,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    kind: Annotated[MaterialKind | None, Query()] = None,
) -> dict[str, object]:
    settings = get_settings()
    limit = settings.lab_max_upload_mb * 1024 * 1024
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
            direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
            material, duplicate = lab_materials.create_upload(
                session,
                direction,
                principal.account_id,
                filename=filename,
                content_type=content_type,
                data=data,
                kind=kind,
            )
            session.commit()
            if not duplicate:
                _process_after_create(session, material)
                session.commit()
                session.refresh(material)
            return {
                "duplicate": duplicate,
                "material": lab_materials.serialize_material(
                    material,
                    viewer_account_id=principal.account_id,
                    direction=direction,
                ),
            }

        return await run_in_threadpool(_persist_upload)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "duplicate", "message": "并发写入冲突，请刷新后重试"},
        ) from exc


@router.patch("/{direction_id}/materials/{material_id}")
def update_material(
    direction_id: int,
    material_id: int,
    payload: LabMaterialPatch,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        lab_materials.update_material(
            session,
            material,
            direction,
            principal.account_id,
            payload,
            is_admin=False,
        )
        session.commit()
        return lab_materials.serialize_material(
            material,
            viewer_account_id=principal.account_id,
            direction=direction,
        )
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.delete("/{direction_id}/materials/{material_id}")
def delete_material(
    direction_id: int,
    material_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        lab_materials.soft_delete_material(
            session, material, direction, principal.account_id, is_admin=False
        )
        session.commit()
        return {"deleted": True}
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/materials/{material_id}/retry")
def retry_material(
    direction_id: int,
    material_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        mode = lab_materials.retry_material(
            session, material, direction, principal.account_id, is_admin=False
        )
        session.commit()
        if mode == "process":
            _process_after_create(session, material)
        else:
            _queue_ai(session, material)
        session.commit()
        session.refresh(material)
        return {
            "mode": mode,
            "material": lab_materials.serialize_material(
                material,
                viewer_account_id=principal.account_id,
                direction=direction,
            ),
        }
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.get("/{direction_id}/materials/{material_id}/file")
def download_material(
    direction_id: int,
    material_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> Response:
    try:
        _require_enabled()
        lab_directions.load_for_member(session, principal.account_id, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        file_row = (
            session.get(LabMaterialFile, material.file_id) if material.file_id is not None else None
        )
        data = lab_materials.read_file_bytes(session, material)
    except LabDirectionError as exc:
        raise _fail(exc) from exc
    name = lab_materials.clean_filename(file_row.original_name if file_row else None)
    name = name or f"lab-material-{material_id}.pdf"
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
            "Content-Length": str(len(data)),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@paper_router.get("/papers/search")
def search_papers(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, object]:
    try:
        _require_enabled()
    except LabDirectionError as exc:
        raise _fail(exc) from exc
    return {
        "items": lab_materials.paper_search(
            session, q, limit=limit, account_id=principal.account_id
        )
    }


@router.put("/{direction_id}/membership")
def join_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from app.services.lab_memberships import set_membership

    try:
        _require_enabled()
        result = set_membership(session, principal.account_id, direction_id, active=True)
        session.commit()
        return result
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.delete("/{direction_id}/membership")
def leave_direction(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from app.services.lab_memberships import set_membership

    try:
        _require_enabled()
        result = set_membership(session, principal.account_id, direction_id, active=False)
        session.commit()
        return result
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.get("/{direction_id}/members")
def direction_members(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
) -> dict[str, object]:
    from app.services.lab_memberships import members

    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        return members(session, direction, principal.account_id, page=page, page_size=page_size)
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.get("/{direction_id}/recommendation-profile")
def direction_recommendation_profile(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from app.services.lab_memberships import effective_profile

    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        return effective_profile(session, direction, get_settings())
    except LabDirectionError as exc:
        raise _fail(exc) from exc


from app.services.lab_memberships import LabProfilePayload  # noqa: E402


@router.patch("/{direction_id}/recommendation-profile")
def edit_recommendation_profile(
    direction_id: int,
    payload: LabProfilePayload,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from app.services.lab_memberships import correct_profile

    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        if direction.owner_account_id != principal.account_id:
            raise LabDirectionError("forbidden", "仅负责人可修正方向画像", 403)
        result = correct_profile(session, direction_id, payload.model_dump(exclude_unset=True))
        lab_directions.add_event(
            session,
            direction_id,
            "profile.corrected",
            actor_kind="member",
            actor_account_id=principal.account_id,
        )
        session.commit()
        return result
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/recommendation-profile/rebuild", status_code=202)
def rebuild_recommendation_profile(
    direction_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_for_member(session, principal.account_id, direction_id)
        if direction.owner_account_id != principal.account_id:
            raise LabDirectionError("forbidden", "仅负责人可重建方向画像", 403)
        from app.workers.lab_direction_tasks import rebuild_lab_profile

        direction = lab_directions.load_direction(session, direction_id, for_update=True)
        if direction.profile_status != "building":
            direction.profile_status = "pending"
            direction.profile_input_hash = ""
        session.commit()
        task = rebuild_lab_profile.apply_async(args=[direction_id, False], queue="llm")
        return {"queued": True, "task_id": str(task.id)}
    except LabDirectionError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise HTTPException(503, "任务队列暂不可用") from exc


@paper_router.get("/lab-direction-memberships")
def my_lab_direction_memberships(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from sqlalchemy import select

    from app.db.models_lab_directions import LabDirection
    from app.db.models_libraries import LabDirectionMembership

    try:
        _require_enabled()
        from app.services.lab_memberships import enabled

        enabled()
        rows = session.execute(
            select(LabDirectionMembership, LabDirection)
            .join(LabDirection, LabDirection.id == LabDirectionMembership.direction_id)
            .where(
                LabDirectionMembership.account_id == principal.account_id,
                LabDirectionMembership.active.is_(True),
            )
            .order_by(LabDirection.name)
        ).all()
        return {
            "items": [
                {
                    "direction_id": d.id,
                    "name": d.name,
                    "status": d.status,
                    "joined_at": m.joined_at,
                    "can_leave": True,
                }
                for m, d in rows
            ],
            "total": len(rows),
        }
    except LabDirectionError as exc:
        raise _fail(exc) from exc
