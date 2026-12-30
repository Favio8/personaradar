from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, extract_client_ip, require_admin
from app.core.config import get_settings
from app.db.models import MemberAccount
from app.db.models_lab_directions import LabDirection
from app.db.session import get_db
from app.services.admin_audit import record_audit
from app.services.profile_checks import ISSUE_LABELS, check_snapshot

router = APIRouter(
    prefix="/api/admin/profile-checks",
    tags=["profile-checks"],
    dependencies=[Depends(require_admin)],
)


class CheckReview(BaseModel):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    note: str = Field(min_length=1, max_length=2000)


@router.get("")
def list_checks(
    session: Annotated[Session, Depends(get_db)],
    q: str = Query("", max_length=200),
    issue: str | None = None,
    review_state: Literal["needs_review", "reviewed"] | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    if issue and issue not in ISSUE_LABELS:
        raise HTTPException(422, "检查类型无效")
    items = check_snapshot(session, get_settings())
    keyword = q.strip().casefold()
    items = [
        item
        for item in items
        if (
            (not keyword or keyword in (item["name"] + " " + item["owner"]).casefold())
            and (not issue or issue in item["issues"])
            and (not review_state or item["review_state"] == review_state)
        )
    ]
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": len(items),
        "page": page,
        "page_size": page_size,
        "issue_labels": ISSUE_LABELS,
    }


@router.post("/{kind}/{object_id}/reviews")
def review_check(
    kind: Literal["member", "direction"],
    object_id: int,
    payload: CheckReview,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    note = payload.note.strip()
    if not note:
        raise HTTPException(422, "请填写核查说明")
    model = MemberAccount if kind == "member" else LabDirection
    session.execute(select(model).where(model.id == object_id).with_for_update()).first()
    key = f"{kind}:{object_id}"
    item = next(
        (item for item in check_snapshot(session, get_settings()) if item["key"] == key), None
    )
    if item is None:
        raise HTTPException(404, "该检查项已变化，请刷新列表")
    if item["fingerprint"] != payload.fingerprint:
        raise HTTPException(409, "检查数据已更新，请刷新后重新核查")
    record_audit(
        session,
        principal,
        "review_profile_check",
        "profile_check",
        key,
        after={"fingerprint": payload.fingerprint, "note": note, "snapshot": item},
        ip_address=extract_client_ip(request, get_settings()),
    )
    session.commit()
    return {"ok": True}
