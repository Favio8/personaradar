"""Admin API for lab-wide directions and shared materials."""

from __future__ import annotations

from typing import Annotated, cast
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.security import AdminPrincipal, extract_client_ip, require_admin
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
    LabDirectionApprove,
    LabDirectionCreate,
    LabDirectionDelete,
    LabDirectionPatch,
    LabDirectionReject,
    LabMaterialCreate,
    LabMaterialPatch,
    MaterialKind,
)
from app.services import lab_directions, lab_ingestion, lab_materials
from app.services.admin_audit import model_snapshot, record_audit
from app.services.lab_directions import LabDirectionError
from app.workers.lab_direction_tasks import enqueue_lab_enrichment, enqueue_lab_material

router = APIRouter(
    prefix="/api/admin/lab-directions",
    tags=["lab-directions"],
    dependencies=[Depends(require_admin)],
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


def _audit(
    session: Session,
    principal: AdminPrincipal,
    request: Request,
    action: str,
    direction_id: int,
    *,
    before: dict[str, object] | None = None,
    after: dict[str, object] | None = None,
) -> None:
    record_audit(
        session,
        principal,
        action,
        "lab_direction",
        direction_id,
        before=before,
        after=after,
        ip_address=extract_client_ip(request, get_settings()),
    )


def _queue_ai(session: Session, material: LabDirectionMaterial) -> None:
    task = enqueue_lab_enrichment(material.id)
    if task is None:
        material.ai_status = AI_FAILED
        material.error_message = "AI 队列暂不可用，可稍后重试"
        meta = dict(material.ai_meta or {})
        meta["enqueue_error"] = material.error_message
        material.ai_meta = meta


@router.get("")
def list_directions(
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    owner_account_id: int | None = Query(default=None, gt=0),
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
    result = lab_directions.list_admin(
        session,
        status=status,
        q=q,
        owner_account_id=owner_account_id,
        page=page,
        page_size=page_size,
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
def create_direction(
    payload: LabDirectionCreate,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction, similar = lab_directions.create_admin(session, principal.user_id, payload)
        _audit(
            session,
            principal,
            request,
            "lab_direction.create",
            direction.id,
            after=model_snapshot(direction),
        )
        session.commit()
        result = lab_directions.detail(session, direction, is_admin=True)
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
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        return lab_directions.detail(session, direction, is_admin=True)
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.patch("/{direction_id}")
def update_direction(
    direction_id: int,
    payload: LabDirectionPatch,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        before = model_snapshot(direction)
        lab_directions.update_direction(
            session,
            direction_id,
            payload,
            is_admin=True,
            admin_id=principal.user_id,
        )
        _audit(
            session,
            principal,
            request,
            "lab_direction.update",
            direction_id,
            before=before,
            after=model_snapshot(direction),
        )
        session.commit()
        return lab_directions.detail(session, direction, is_admin=True)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "duplicate_name", "message": "方向名称已被占用，请刷新后重试"},
        ) from exc


@router.post("/{direction_id}/approve")
def approve_direction(
    direction_id: int,
    payload: LabDirectionApprove,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.approve(session, principal.user_id, direction_id, payload)
        _audit(
            session,
            principal,
            request,
            "lab_direction.approve",
            direction_id,
            after=model_snapshot(direction),
        )
        session.commit()
        return lab_directions.detail(session, direction, is_admin=True)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/reject")
def reject_direction(
    direction_id: int,
    payload: LabDirectionReject,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.reject(session, principal.user_id, direction_id, payload)
        _audit(
            session,
            principal,
            request,
            "lab_direction.reject",
            direction_id,
            after=model_snapshot(direction),
        )
        session.commit()
        return lab_directions.detail(session, direction, is_admin=True)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/archive")
def archive_direction(
    direction_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.archive(
            session, direction_id, is_admin=True, admin_id=principal.user_id
        )
        _audit(session, principal, request, "lab_direction.archive", direction_id)
        session.commit()
        return lab_directions.detail(session, direction, is_admin=True)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/restore")
def restore_direction(
    direction_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.restore(session, principal.user_id, direction_id)
        _audit(session, principal, request, "lab_direction.restore", direction_id)
        session.commit()
        return lab_directions.detail(session, direction, is_admin=True)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "已有同名的待审批或进行中方向") from exc


@router.delete("/{direction_id}")
def delete_direction(
    direction_id: int,
    payload: LabDirectionDelete,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        before = model_snapshot(direction)
        storage_keys = lab_directions.delete(
            session, principal.user_id, direction_id, payload.confirmation
        )
        _audit(
            session,
            principal,
            request,
            "lab_direction.delete",
            direction_id,
            before=before,
        )
        session.commit()
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc
    for storage_key in storage_keys:
        lab_materials.remove_storage_key(storage_key)
    return {"deleted": True, "files_removed": len(storage_keys)}


@router.get("/{direction_id}/materials")
def list_materials(
    direction_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    kind: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        return lab_materials.list_materials(
            session,
            direction,
            kind=kind,
            status=status,
            q=q,
            page=page,
            page_size=page_size,
            is_admin=True,
        )
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.get("/{direction_id}/materials/{material_id}")
def get_material(
    direction_id: int,
    material_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        return lab_materials.serialize_material(material, is_admin=True, direction=direction)
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.post("/{direction_id}/materials", status_code=201)
def create_material(
    direction_id: int,
    payload: LabMaterialCreate,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        if payload.source_kind == "library":
            result = lab_materials.create_from_library(
                session,
                direction,
                None,
                paper_ids=payload.paper_ids,
                kind=payload.kind,
                actor_kind="admin",
                actor_admin_id=principal.user_id,
            )
            for item in result["created"]:
                raw_id = item.get("id")
                if not isinstance(raw_id, int):
                    continue
                material = session.get(LabDirectionMaterial, raw_id)
                if material is not None and material.ai_status == AI_PENDING:
                    _queue_ai(session, material)
            _audit(
                session,
                principal,
                request,
                "lab_direction.material_import",
                direction_id,
                after={"created": len(result["created"]), "skipped": len(result["skipped"])},
            )
            session.commit()
            return cast(dict[str, object], result)
        if payload.source_kind == "url":
            material, duplicate = lab_materials.create_url(
                session,
                direction,
                None,
                url=payload.url or "",
                kind=payload.kind,
                actor_kind="admin",
                actor_admin_id=principal.user_id,
            )
        else:
            material, duplicate = lab_materials.create_manual(
                session,
                direction,
                None,
                payload,
                actor_kind="admin",
                actor_admin_id=principal.user_id,
            )
        _audit(
            session,
            principal,
            request,
            "lab_direction.material_add",
            direction_id,
            after={"material_id": material.id, "duplicate": duplicate},
        )
        session.commit()
        if not duplicate:
            _process_after_create(session, material)
            session.commit()
            session.refresh(material)
        return {
            "duplicate": duplicate,
            "material": lab_materials.serialize_material(
                material, is_admin=True, direction=direction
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
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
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
            direction = lab_directions.load_direction(session, direction_id)
            material, duplicate = lab_materials.create_upload(
                session,
                direction,
                None,
                filename=filename,
                content_type=content_type,
                data=data,
                kind=kind,
                actor_kind="admin",
                actor_admin_id=principal.user_id,
            )
            session.commit()
            if not duplicate:
                _process_after_create(session, material)
                session.commit()
                session.refresh(material)
            return {
                "duplicate": duplicate,
                "material": lab_materials.serialize_material(
                    material, is_admin=True, direction=direction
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
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        before = model_snapshot(material)
        lab_materials.update_material(
            session,
            material,
            direction,
            0,
            payload,
            is_admin=True,
        )
        _audit(
            session,
            principal,
            request,
            "lab_direction.material_update",
            direction_id,
            before=before,
            after=model_snapshot(material),
        )
        session.commit()
        return lab_materials.serialize_material(material, is_admin=True, direction=direction)
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.delete("/{direction_id}/materials/{material_id}")
def delete_material(
    direction_id: int,
    material_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        before = model_snapshot(material)
        lab_materials.soft_delete_material(session, material, direction, 0, is_admin=True)
        _audit(
            session,
            principal,
            request,
            "lab_direction.material_delete",
            direction_id,
            before=before,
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
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    request: Request,
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        _require_enabled()
        direction = lab_directions.load_direction(session, direction_id)
        material = lab_materials.load_material(session, direction_id, material_id)
        mode = lab_materials.retry_material(session, material, direction, 0, is_admin=True)
        _audit(
            session,
            principal,
            request,
            "lab_direction.material_retry",
            direction_id,
            after={"material_id": material.id, "mode": mode},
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
                material, is_admin=True, direction=direction
            ),
        }
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.get("/{direction_id}/materials/{material_id}/file")
def download_material(
    direction_id: int,
    material_id: int,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> Response:
    try:
        _require_enabled()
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


from app.services.lab_memberships import LabProfilePayload  # noqa: E402


@router.get("/{direction_id}/members")
def direction_members(
    direction_id: int,
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
) -> dict[str, object]:
    from app.services.lab_memberships import members

    try:
        _require_enabled()
        return members(
            session,
            lab_directions.load_direction(session, direction_id),
            page=page,
            page_size=page_size,
        )
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.get("/{direction_id}/recommendation-profile")
def direction_recommendation_profile(
    direction_id: int, session: Annotated[Session, Depends(get_db)]
) -> dict[str, object]:
    from app.services.lab_memberships import effective_profile

    try:
        _require_enabled()
        return effective_profile(
            session, lab_directions.load_direction(session, direction_id), get_settings()
        )
    except LabDirectionError as exc:
        raise _fail(exc) from exc


@router.patch("/{direction_id}/recommendation-profile")
def edit_recommendation_profile(
    direction_id: int,
    payload: LabProfilePayload,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    from app.services.lab_memberships import correct_profile

    try:
        _require_enabled()
        result = correct_profile(session, direction_id, payload.model_dump(exclude_unset=True))
        lab_directions.add_event(
            session,
            direction_id,
            "profile.corrected",
            actor_kind="admin",
            actor_admin_id=principal.user_id,
        )
        session.commit()
        return result
    except LabDirectionError as exc:
        session.rollback()
        raise _fail(exc) from exc


@router.post("/{direction_id}/recommendation-profile/rebuild", status_code=202)
def rebuild_recommendation_profile(
    direction_id: int, session: Annotated[Session, Depends(get_db)]
) -> dict[str, object]:
    try:
        _require_enabled()
        lab_directions.load_direction(session, direction_id)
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
