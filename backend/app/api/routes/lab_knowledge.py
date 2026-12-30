"""Direction knowledge endpoints for the member portal and admin console."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_admin, require_member
from app.db.models_lab_knowledge import LabKnowledgeEntry, LabKnowledgeVersion
from app.db.session import get_db
from app.services import lab_knowledge as knowledge
from app.services.lab_directions import LabDirectionError
from app.workers.lab_direction_tasks import enqueue_lab_knowledge

member_router = APIRouter(
    prefix="/api/member/lab-directions", dependencies=[Depends(require_member)]
)
admin_router = APIRouter(prefix="/api/admin/lab-directions", dependencies=[Depends(require_admin)])
Db = Annotated[Session, Depends(get_db)]
Member = Annotated[MemberPrincipal, Depends(require_member)]


class RevisionRequest(BaseModel):
    revision: int = Field(ge=1)


class DraftUpdate(RevisionRequest):
    content: knowledge.KnowledgeContent


def fail(exc: LabDirectionError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": exc.code, "msg": exc.message})


def _list(
    session: Session, direction_id: int, account_id: int | None, offset: int
) -> dict[str, object]:
    try:
        direction, drafts = knowledge.access(session, direction_id, account_id)
        query = select(LabKnowledgeEntry).where(LabKnowledgeEntry.direction_id == direction_id)
        if not drafts:
            query = query.where(
                exists().where(
                    LabKnowledgeVersion.entry_id == LabKnowledgeEntry.id,
                    LabKnowledgeVersion.status == "published",
                )
            )
        entries = list(
            session.scalars(
                query.order_by(LabKnowledgeEntry.created_at.desc(), LabKnowledgeEntry.id.desc())
                .offset(offset)
                .limit(21)
            )
        )
        items = []
        for entry in entries[:20]:
            versions = knowledge.versions_for(session, entry, drafts=drafts)
            if versions:
                items.append(
                    {
                        "id": entry.id,
                        "latest": knowledge.describe(session, direction_id, versions[0]),
                    }
                )
        return {
            "items": items,
            "has_more": len(entries) > 20,
            "can_manage": drafts and account_id is not None and direction.status == "active",
        }
    except LabDirectionError as exc:
        raise fail(exc) from exc


def _detail(
    session: Session,
    direction_id: int,
    account_id: int | None,
    entry_id: str,
    version_id: str | None,
) -> dict[str, object]:
    try:
        _, drafts = knowledge.access(session, direction_id, account_id)
        entry = knowledge.entry_for(session, direction_id, entry_id)
        versions = knowledge.versions_for(session, entry, drafts=drafts)
        selected = next((v for v in versions if version_id is None or v.id == version_id), None)
        if selected is None:
            raise LabDirectionError("not_found", "版本不存在", 404)
        return {
            "id": entry.id,
            "version": knowledge.describe(session, direction_id, selected, detail=True),
            "versions": [{"id": v.id, "number": v.number, "status": v.status} for v in versions],
        }
    except LabDirectionError as exc:
        raise fail(exc) from exc


@member_router.get("/{direction_id}/knowledge-entries")
def member_list(
    direction_id: int, session: Db, member: Member, offset: int = Query(0, ge=0, le=1_000_000)
) -> dict[str, object]:
    return _list(session, direction_id, member.account_id, offset)


@admin_router.get("/{direction_id}/knowledge-entries")
def admin_list(
    direction_id: int, session: Db, offset: int = Query(0, ge=0, le=1_000_000)
) -> dict[str, object]:
    return _list(session, direction_id, None, offset)


@member_router.get("/{direction_id}/knowledge-entries/{entry_id}")
def member_detail(
    direction_id: int, entry_id: str, session: Db, member: Member, version_id: str | None = None
) -> dict[str, object]:
    return _detail(session, direction_id, member.account_id, entry_id, version_id)


@admin_router.get("/{direction_id}/knowledge-entries/{entry_id}")
def admin_detail(
    direction_id: int, entry_id: str, session: Db, version_id: str | None = None
) -> dict[str, object]:
    return _detail(session, direction_id, None, entry_id, version_id)


@member_router.post("/{direction_id}/knowledge-entries", status_code=202)
@member_router.post("/{direction_id}/knowledge-entries/{entry_id}/versions", status_code=202)
def create_version(
    direction_id: int,
    payload: knowledge.KnowledgeRequest,
    session: Db,
    member: Member,
    entry_id: str | None = None,
) -> dict[str, str]:
    try:
        direction, _ = knowledge.access(session, direction_id, member.account_id, write=True)
        entry = (
            knowledge.entry_for(session, direction_id, entry_id, lock=True) if entry_id else None
        )
        entry, version = knowledge.start_version(
            session, direction, member.account_id, payload, entry
        )
        if version.status == "queued":
            enqueue_lab_knowledge(version.id, session=session)
        return {"id": entry.id, "version_id": version.id}
    except LabDirectionError as exc:
        raise fail(exc) from exc


def _change(
    session: Session,
    direction_id: int,
    entry_id: str,
    version_id: str,
    account_id: int,
    request: RevisionRequest,
    action: str,
) -> dict[str, object]:
    try:
        knowledge.access(session, direction_id, account_id, write=True)
        entry = knowledge.entry_for(session, direction_id, entry_id, lock=True)
        version = session.get(LabKnowledgeVersion, version_id, with_for_update=True)
        if version is None or version.entry_id != entry.id:
            raise LabDirectionError("not_found", "版本不存在", 404)
        if action == "publish" and version.status == "published":
            return knowledge.describe(session, direction_id, version)
        if (
            version.id != knowledge.versions_for(session, entry)[0].id
            or version.revision != request.revision
        ):
            raise LabDirectionError("conflict", "版本已变化，请刷新后操作", 409)
        knowledge.check_sources(session, direction_id, version, lock=True)
        if action == "retry" and version.status == "failed":
            version.status, version.error, version.attempts = "queued", None, 0
            version.requester_id = account_id
        elif isinstance(request, DraftUpdate) and version.status == "draft":
            knowledge.validate_content(request.content, version.evidence)
            version.content = request.content.model_dump()
        elif action == "publish" and version.status == "draft":
            content = knowledge.KnowledgeContent.model_validate(version.content)
            knowledge.validate_content(content, version.evidence, publish=True)
            version.status, version.published_by = "published", account_id
            version.published_at = datetime.now(UTC)
        else:
            raise LabDirectionError("invalid_state", "当前版本状态不支持此操作", 409)
        version.revision += 1
        session.commit()
        if action == "retry":
            enqueue_lab_knowledge(version.id, session=session)
        return knowledge.describe(session, direction_id, version)
    except LabDirectionError as exc:
        raise fail(exc) from exc


@member_router.patch("/{direction_id}/knowledge-entries/{entry_id}/versions/{version_id}")
def update_draft(
    direction_id: int,
    entry_id: str,
    version_id: str,
    payload: DraftUpdate,
    session: Db,
    member: Member,
) -> dict[str, object]:
    return _change(session, direction_id, entry_id, version_id, member.account_id, payload, "edit")


@member_router.post("/{direction_id}/knowledge-entries/{entry_id}/versions/{version_id}/publish")
def publish(
    direction_id: int,
    entry_id: str,
    version_id: str,
    payload: RevisionRequest,
    session: Db,
    member: Member,
) -> dict[str, object]:
    return _change(
        session, direction_id, entry_id, version_id, member.account_id, payload, "publish"
    )


@member_router.post("/{direction_id}/knowledge-entries/{entry_id}/versions/{version_id}/retry")
def retry(
    direction_id: int,
    entry_id: str,
    version_id: str,
    payload: RevisionRequest,
    session: Db,
    member: Member,
) -> dict[str, object]:
    return _change(session, direction_id, entry_id, version_id, member.account_id, payload, "retry")
