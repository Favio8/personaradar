"""Owned keyword search, explicit current focus and controlled material submissions."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.core.config import get_settings
from app.db.models_lab_directions import LabDirectionMaterial
from app.db.models_research_updates import MemberCurrentFocus
from app.db.session import get_db
from app.services.current_focus import focus_payload, save_focus
from app.services.material_candidates import candidate_payload, submit_candidate
from app.services.member_chats import profile_for_open_id
from app.services.member_paper_search import create_search, owned_search, search_results
from app.workers.research_tasks import dispatch_research_job

member_router = APIRouter(
    prefix="/api/member", tags=["research-updates"], dependencies=[Depends(require_member)]
)
member_lab_router = APIRouter(
    prefix="/api/member", tags=["research-updates"], dependencies=[Depends(require_member)]
)
admin_router = APIRouter(
    prefix="/api/admin", tags=["research-updates"], dependencies=[Depends(require_admin)]
)


class VersionCommand(BaseModel):
    request_key: str = Field(min_length=8, max_length=80)
    expected_revision: int = Field(default=0, ge=0)
    expected_material_updated_at: AwareDatetime | None = None


class FocusCommand(VersionCommand):
    keywords: list[str] = Field(default_factory=list, max_length=20)


class SearchCommand(BaseModel):
    request_key: str = Field(min_length=8, max_length=80)
    keywords: list[str] = Field(min_length=1, max_length=20)
    match_mode: Literal["all", "any"] = "all"
    mode: Literal["library", "online"] = "library"
    search_strategy: Literal["keyword", "profile"] = "keyword"
    sources: list[Literal["arxiv", "openalex", "semantic_scholar", "pubmed"]] = Field(
        default_factory=list
    )
    year: int | None = Field(default=None, ge=1800, le=2200)


@member_router.get("/research-updates/meta")
@admin_router.get("/research-updates/meta")
def meta() -> dict[str, object]:
    settings = get_settings()
    return {
        "search_enabled": settings.member_search_available,
        "candidates_enabled": settings.material_candidates_enabled,
        "news_threshold": settings.news_threshold,
    }


@member_router.get("/paper-searches/options")
def search_options(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_search()
    settings = get_settings()
    profile = profile_for_open_id(session, principal.open_id)
    words = list(profile.keywords or []) if profile else []
    if settings.directions_available:
        from app.services.research_directions import direction_contexts_for_open_id

        for direction in direction_contexts_for_open_id(
            session, principal.open_id, limit=settings.rd_max_directions
        ):
            direction_words = direction.get("keywords")
            if isinstance(direction_words, list):
                words.extend(str(word) for word in direction_words)
    return {"keywords": list(dict.fromkeys(words))}


def _require_search() -> None:
    if not get_settings().member_search_available:
        raise HTTPException(403, "关键词检索功能尚未启用")


@member_router.get("/current-focus")
def get_focus(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_search()
    profile = profile_for_open_id(session, principal.open_id)
    return focus_payload(session.get(MemberCurrentFocus, profile.id) if profile else None)


@member_router.put("/current-focus")
@member_router.delete("/current-focus")
def update_focus(
    payload: FocusCommand,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_search()
    profile = profile_for_open_id(session, principal.open_id)
    if profile is None:
        raise HTTPException(404, "成员画像不存在")
    if any(len(word) > 200 for word in payload.keywords):
        raise HTTPException(422, "关键词长度超过限制")
    result = save_focus(
        session, profile.id, payload.keywords, payload.expected_revision, payload.request_key
    )
    session.commit()
    return result


@member_router.post("/paper-searches", status_code=202)
def start_search(
    payload: SearchCommand,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_search()
    if any(len(word) > 200 for word in payload.keywords):
        raise HTTPException(422, "关键词长度超过限制")
    job = create_search(
        session,
        get_settings(),
        principal.account_id,
        principal.open_id,
        payload.model_dump(exclude={"request_key"}),
        payload.request_key,
    )
    session.commit()
    dispatch_research_job(job.id, session=session)
    return {"id": job.id, "status": job.status}


@member_router.get("/paper-searches/{job_id}")
def get_search(
    job_id: str,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    _require_search()
    job = owned_search(session, job_id, principal.account_id)
    return search_results(session, get_settings(), job, principal.account_id, page, page_size)


@member_router.post("/paper-searches/{job_id}/retry", status_code=202)
def retry_search(
    job_id: str,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_search()
    job = owned_search(session, job_id, principal.account_id)
    if job.status == "running":
        raise HTTPException(409, "检索仍在进行中")
    if job.status != "pending":
        job.status, job.celery_task_id, job.error, job.finished_at = "pending", None, None, None
    session.commit()
    dispatch_research_job(job.id, session=session)
    return {"id": job.id, "status": job.status}


def _material(
    session: Session, direction_id: int, material_id: int, account_id: int, admin: bool
) -> LabDirectionMaterial:
    from app.services.lab_directions import LabDirectionError, load_direction, load_for_member
    from app.services.lab_materials import load_material

    try:
        if admin:
            load_direction(session, direction_id)
        else:
            load_for_member(session, account_id, direction_id)
        return load_material(session, direction_id, material_id)
    except LabDirectionError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@member_lab_router.get("/lab-directions/{direction_id}/materials/{material_id}/candidate")
def member_candidate(
    direction_id: int,
    material_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return candidate_payload(
        session, _material(session, direction_id, material_id, principal.account_id, False)
    )


@admin_router.get("/lab-directions/{direction_id}/materials/{material_id}/candidate")
def admin_candidate(
    direction_id: int, material_id: int, session: Annotated[Session, Depends(get_db)]
) -> dict[str, object]:
    return candidate_payload(session, _material(session, direction_id, material_id, 0, True))


def _candidate_command(
    session: Session,
    direction_id: int,
    material_id: int,
    payload: VersionCommand,
    account_id: int,
    admin: bool,
    withdraw: bool,
    admin_user_id: int | None = None,
) -> dict[str, object]:
    from app.services.lab_directions import LabDirectionError

    try:
        origin = submit_candidate(
            session,
            get_settings(),
            direction_id,
            material_id,
            account_id,
            payload.request_key,
            admin=admin,
            withdraw=withdraw,
            expected_generation=payload.expected_revision,
            expected_material_updated_at=payload.expected_material_updated_at,
            admin_user_id=admin_user_id,
        )
    except LabDirectionError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    session.commit()
    if not withdraw and origin.job_id:
        dispatch_research_job(origin.job_id, session=session)
    return candidate_payload(
        session, _material(session, direction_id, material_id, account_id, admin)
    )


@member_lab_router.post(
    "/lab-directions/{direction_id}/materials/{material_id}/candidate", status_code=202
)
def submit_member_candidate(
    direction_id: int,
    material_id: int,
    payload: VersionCommand,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return _candidate_command(
        session, direction_id, material_id, payload, principal.account_id, False, False
    )


@member_lab_router.delete("/lab-directions/{direction_id}/materials/{material_id}/candidate")
def withdraw_member_candidate(
    direction_id: int,
    material_id: int,
    payload: VersionCommand,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return _candidate_command(
        session, direction_id, material_id, payload, principal.account_id, False, True
    )


@admin_router.post(
    "/lab-directions/{direction_id}/materials/{material_id}/candidate", status_code=202
)
def submit_admin_candidate(
    direction_id: int,
    material_id: int,
    payload: VersionCommand,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return _candidate_command(
        session, direction_id, material_id, payload, 0, True, False, principal.user_id
    )


@admin_router.delete("/lab-directions/{direction_id}/materials/{material_id}/candidate")
def withdraw_admin_candidate(
    direction_id: int,
    material_id: int,
    payload: VersionCommand,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return _candidate_command(
        session, direction_id, material_id, payload, 0, True, True, principal.user_id
    )
