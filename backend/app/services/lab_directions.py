"""Lab-direction lifecycle, approval, permissions and event trail."""

from __future__ import annotations

import difflib
import re
import unicodedata
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import AdminUser, MemberAccount
from app.db.models_lab_directions import (
    ACTOR_ADMIN,
    ACTOR_MEMBER,
    DIRECTION_ACTIVE,
    DIRECTION_ARCHIVED,
    DIRECTION_PENDING,
    DIRECTION_REJECTED,
    DIRECTION_WITHDRAWN,
    LabDirection,
    LabDirectionEvent,
    LabDirectionMaterial,
)
from app.schemas.lab_directions import (
    LabDirectionApprove,
    LabDirectionCreate,
    LabDirectionPatch,
    LabDirectionReject,
    LabDirectionSubmit,
)
from app.services.member_names import resolve_account_names

MAX_PAGE_SIZE = 50


class LabDirectionError(Exception):
    """Business-rule failure with a stable code and HTTP status."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _settings() -> Settings:
    return get_settings()


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_name(name: str) -> str:
    text = unicodedata.normalize("NFKC", (name or "").strip()).casefold()
    compact = re.sub(r"[\s\W_]+", "", text)
    return compact or text


def validate_owner(session: Session, owner_account_id: int | None) -> MemberAccount:
    if owner_account_id is None:
        raise LabDirectionError("owner_required", "请指派方向负责人", 422)
    account = session.get(MemberAccount, owner_account_id)
    if account is None or not account.enabled:
        raise LabDirectionError("owner_not_found", "负责人账号不存在或已停用", 422)
    return account


def add_event(
    session: Session,
    direction_id: int,
    action: str,
    *,
    actor_kind: str,
    actor_account_id: int | None = None,
    actor_admin_id: int | None = None,
    material_id: int | None = None,
    payload: dict[str, object] | None = None,
) -> LabDirectionEvent:
    event = LabDirectionEvent(
        direction_id=direction_id,
        material_id=material_id,
        actor_kind=actor_kind,
        actor_account_id=actor_account_id,
        actor_admin_id=actor_admin_id,
        action=action,
        payload=payload or {},
    )
    session.add(event)
    return event


def _touch(direction: LabDirection) -> None:
    direction.updated_at = _now()


def load_direction(
    session: Session, direction_id: int, *, for_update: bool = False
) -> LabDirection:
    query = select(LabDirection).where(LabDirection.id == direction_id)
    if for_update:
        query = query.with_for_update()
    direction = session.scalar(query)
    if direction is None:
        raise LabDirectionError("not_found", "课题组方向不存在", 404)
    return direction


def load_for_member(session: Session, account_id: int, direction_id: int) -> LabDirection:
    direction = load_direction(session, direction_id)
    if direction.status == DIRECTION_ACTIVE:
        return direction
    if direction.owner_account_id == account_id or direction.created_by_account_id == account_id:
        return direction
    raise LabDirectionError("not_found", "课题组方向不存在", 404)


def can_manage(direction: LabDirection, account_id: int) -> bool:
    return direction.owner_account_id == account_id


def _ensure_editable(direction: LabDirection) -> None:
    if direction.status == DIRECTION_ARCHIVED:
        raise LabDirectionError("archived", "已归档方向需先恢复再编辑", 409)


def _ensure_live_name_free(
    session: Session, name_key: str, *, exclude_id: int | None = None
) -> None:
    query = select(LabDirection.id).where(
        LabDirection.name_key == name_key,
        LabDirection.status.in_((DIRECTION_PENDING, DIRECTION_ACTIVE)),
    )
    if exclude_id is not None:
        query = query.where(LabDirection.id != exclude_id)
    if session.scalar(query) is not None:
        raise LabDirectionError("duplicate_name", "已有同名的待审批或进行中方向", 409)


def similar_directions(
    session: Session, name: str, *, exclude_id: int | None = None, limit: int = 5
) -> list[dict[str, object]]:
    key = normalize_name(name)
    if not key:
        return []
    query = select(LabDirection).where(
        LabDirection.status.in_((DIRECTION_PENDING, DIRECTION_ACTIVE))
    )
    if exclude_id is not None:
        query = query.where(LabDirection.id != exclude_id)
    rows = list(session.scalars(query.order_by(LabDirection.updated_at.desc()).limit(200)))
    threshold = _settings().lab_similarity_threshold
    matches: list[tuple[float, LabDirection]] = []
    for row in rows:
        ratio = difflib.SequenceMatcher(None, key, row.name_key).ratio()
        if ratio >= threshold:
            matches.append((ratio, row))
    matches.sort(key=lambda item: item[0], reverse=True)
    return [
        {"id": row.id, "name": row.name, "status": row.status, "similarity": round(ratio, 2)}
        for ratio, row in matches[:limit]
    ]


def create_admin(
    session: Session,
    admin_id: int | None,
    payload: LabDirectionCreate,
) -> tuple[LabDirection, list[dict[str, object]]]:
    owner = validate_owner(session, payload.owner_account_id)
    name_key = normalize_name(payload.name)
    _ensure_live_name_free(session, name_key)
    similar = similar_directions(session, payload.name)
    direction = LabDirection(
        name=payload.name.strip(),
        name_key=name_key,
        description=payload.description.strip(),
        status=DIRECTION_ACTIVE,
        owner_account_id=owner.id,
        created_by_admin_id=admin_id,
        approved_by_admin_id=admin_id,
        approved_at=_now(),
    )
    session.add(direction)
    session.flush()
    add_event(
        session,
        direction.id,
        "created",
        actor_kind=ACTOR_ADMIN,
        actor_admin_id=admin_id,
        payload={"name": direction.name, "owner_account_id": owner.id},
    )
    return direction, similar


def submit_member(
    session: Session, account_id: int, payload: LabDirectionSubmit
) -> tuple[LabDirection, list[dict[str, object]]]:
    settings = _settings()
    pending = (
        session.scalar(
            select(func.count(LabDirection.id)).where(
                LabDirection.created_by_account_id == account_id,
                LabDirection.status == DIRECTION_PENDING,
            )
        )
        or 0
    )
    if pending >= settings.lab_max_pending_per_member:
        raise LabDirectionError("pending_limit", "待审批方向数量已达上限，请等待管理员处理", 422)
    name_key = normalize_name(payload.name)
    _ensure_live_name_free(session, name_key)
    similar = similar_directions(session, payload.name)
    direction = LabDirection(
        name=payload.name.strip(),
        name_key=name_key,
        description=payload.description.strip(),
        status=DIRECTION_PENDING,
        created_by_account_id=account_id,
    )
    session.add(direction)
    session.flush()
    add_event(
        session,
        direction.id,
        "submitted",
        actor_kind=ACTOR_MEMBER,
        actor_account_id=account_id,
        payload={"name": direction.name},
    )
    return direction, similar


def approve(
    session: Session,
    admin_id: int | None,
    direction_id: int,
    payload: LabDirectionApprove,
) -> LabDirection:
    direction = load_direction(session, direction_id, for_update=True)
    if direction.status != DIRECTION_PENDING:
        raise LabDirectionError("invalid_state", "仅待审批方向可通过", 409)
    owner = validate_owner(session, payload.owner_account_id)
    direction.status = DIRECTION_ACTIVE
    direction.owner_account_id = owner.id
    direction.approved_by_admin_id = admin_id
    direction.approved_at = _now()
    direction.rejection_reason = None
    _touch(direction)
    add_event(
        session,
        direction.id,
        "approved",
        actor_kind=ACTOR_ADMIN,
        actor_admin_id=admin_id,
        payload={"owner_account_id": owner.id, "note": payload.note},
    )
    return direction


def reject(
    session: Session, admin_id: int | None, direction_id: int, payload: LabDirectionReject
) -> LabDirection:
    direction = load_direction(session, direction_id, for_update=True)
    if direction.status != DIRECTION_PENDING:
        raise LabDirectionError("invalid_state", "仅待审批方向可驳回", 409)
    direction.status = DIRECTION_REJECTED
    direction.rejection_reason = payload.reason.strip()
    _touch(direction)
    add_event(
        session,
        direction.id,
        "rejected",
        actor_kind=ACTOR_ADMIN,
        actor_admin_id=admin_id,
        payload={"reason": direction.rejection_reason},
    )
    return direction


def withdraw(session: Session, account_id: int, direction_id: int) -> LabDirection:
    direction = load_direction(session, direction_id, for_update=True)
    if direction.created_by_account_id != account_id:
        raise LabDirectionError("forbidden", "只能撤回自己提交的方向", 403)
    if direction.status != DIRECTION_PENDING:
        raise LabDirectionError("invalid_state", "仅待审批方向可撤回", 409)
    direction.status = DIRECTION_WITHDRAWN
    _touch(direction)
    add_event(
        session,
        direction.id,
        "withdrawn",
        actor_kind=ACTOR_MEMBER,
        actor_account_id=account_id,
    )
    return direction


def update_direction(
    session: Session,
    direction_id: int,
    payload: LabDirectionPatch,
    *,
    is_admin: bool,
    account_id: int | None = None,
    admin_id: int | None = None,
) -> LabDirection:
    direction = load_direction(session, direction_id, for_update=True)
    if not is_admin:
        if direction.status == DIRECTION_PENDING:
            if direction.created_by_account_id != account_id:
                raise LabDirectionError("forbidden", "只能编辑自己提交的方向", 403)
        elif direction.status == DIRECTION_ACTIVE:
            if direction.owner_account_id != account_id:
                raise LabDirectionError("forbidden", "只能编辑自己负责的方向", 403)
        else:
            raise LabDirectionError("invalid_state", "当前状态不支持编辑", 409)
        if payload.owner_account_id is not None:
            raise LabDirectionError("forbidden", "负责人只能由管理员指派", 403)
    _ensure_editable(direction)
    if payload.name is not None:
        name_key = normalize_name(payload.name)
        _ensure_live_name_free(session, name_key, exclude_id=direction.id)
        direction.name = payload.name.strip()
        direction.name_key = name_key
    if payload.description is not None:
        direction.description = payload.description.strip()
    if payload.owner_account_id is not None:
        owner = validate_owner(session, payload.owner_account_id)
        direction.owner_account_id = owner.id
    _touch(direction)
    add_event(
        session,
        direction.id,
        "edited",
        actor_kind=ACTOR_ADMIN if is_admin else ACTOR_MEMBER,
        actor_account_id=account_id,
        actor_admin_id=admin_id,
        payload=payload.model_dump(exclude_none=True),
    )
    return direction


def archive(
    session: Session,
    direction_id: int,
    *,
    is_admin: bool,
    account_id: int | None = None,
    admin_id: int | None = None,
) -> LabDirection:
    direction = load_direction(session, direction_id, for_update=True)
    if direction.status != DIRECTION_ACTIVE:
        raise LabDirectionError("invalid_state", "仅进行中方向可归档", 409)
    if not is_admin and direction.owner_account_id != account_id:
        raise LabDirectionError("forbidden", "只能归档自己负责的方向", 403)
    direction.status = DIRECTION_ARCHIVED
    direction.archived_at = _now()
    _touch(direction)
    add_event(
        session,
        direction.id,
        "archived",
        actor_kind=ACTOR_ADMIN if is_admin else ACTOR_MEMBER,
        actor_account_id=account_id,
        actor_admin_id=admin_id,
    )
    return direction


def restore(session: Session, admin_id: int | None, direction_id: int) -> LabDirection:
    direction = load_direction(session, direction_id, for_update=True)
    if direction.status != DIRECTION_ARCHIVED:
        raise LabDirectionError("invalid_state", "仅已归档方向可恢复", 409)
    _ensure_live_name_free(session, direction.name_key, exclude_id=direction.id)
    if direction.owner_account_id is not None:
        validate_owner(session, direction.owner_account_id)
    direction.status = DIRECTION_ACTIVE
    direction.archived_at = None
    _touch(direction)
    add_event(
        session,
        direction.id,
        "restored",
        actor_kind=ACTOR_ADMIN,
        actor_admin_id=admin_id,
    )
    return direction


def delete(
    session: Session, admin_id: int | None, direction_id: int, confirmation: str
) -> list[str]:
    direction = load_direction(session, direction_id, for_update=True)
    if direction.status != DIRECTION_ARCHIVED:
        raise LabDirectionError("invalid_state", "仅已归档方向可删除", 409)
    if confirmation.strip() != direction.name:
        raise LabDirectionError("confirmation_mismatch", "请输入完整方向名称以确认删除", 422)
    from app.db.models_lab_directions import LabMaterialFile

    storage_keys = list(
        session.scalars(
            select(LabMaterialFile.storage_key).where(LabMaterialFile.direction_id == direction.id)
        )
    )
    session.delete(direction)
    return storage_keys


def event_items(session: Session, direction_id: int, limit: int = 50) -> list[dict[str, object]]:
    rows = list(
        session.scalars(
            select(LabDirectionEvent)
            .where(LabDirectionEvent.direction_id == direction_id)
            .order_by(LabDirectionEvent.created_at.desc())
            .limit(limit)
        )
    )
    account_ids = {row.actor_account_id for row in rows if row.actor_account_id}
    admin_ids = {row.actor_admin_id for row in rows if row.actor_admin_id}
    accounts = _account_map(session, [value for value in account_ids if value])
    admins = _admin_map(session, [value for value in admin_ids if value])
    names = resolve_account_names(session, accounts.values())
    items: list[dict[str, object]] = []
    for row in rows:
        actor = accounts.get(row.actor_account_id) if row.actor_account_id else None
        admin = admins.get(row.actor_admin_id) if row.actor_admin_id else None
        items.append(
            {
                "id": row.id,
                "action": row.action,
                "material_id": row.material_id,
                "actor_kind": row.actor_kind,
                "actor_name": (names.get(actor.open_id) or actor.username)
                if actor is not None
                else (admin.username if admin is not None else None),
                "payload": row.payload,
                "created_at": row.created_at,
            }
        )
    return items


def _account_map(session: Session, account_ids: list[int]) -> dict[int, MemberAccount]:
    if not account_ids:
        return {}
    rows = session.scalars(select(MemberAccount).where(MemberAccount.id.in_(account_ids)))
    return {row.id: row for row in rows}


def _admin_map(session: Session, admin_ids: list[int]) -> dict[int, AdminUser]:
    if not admin_ids:
        return {}
    rows = session.scalars(select(AdminUser).where(AdminUser.id.in_(admin_ids)))
    return {row.id: row for row in rows}


def material_counts(session: Session, direction_ids: list[int]) -> dict[int, dict[str, int]]:
    result = {direction_id: _empty_counts() for direction_id in direction_ids}
    if not direction_ids:
        return result
    rows = session.execute(
        select(
            LabDirectionMaterial.direction_id,
            LabDirectionMaterial.kind,
            LabDirectionMaterial.processing_status,
            func.count(LabDirectionMaterial.id),
        )
        .where(
            LabDirectionMaterial.direction_id.in_(direction_ids),
            LabDirectionMaterial.removed_at.is_(None),
        )
        .group_by(
            LabDirectionMaterial.direction_id,
            LabDirectionMaterial.kind,
            LabDirectionMaterial.processing_status,
        )
    )
    for direction_id, kind, processing_status, count in rows:
        bucket = result.setdefault(direction_id, _empty_counts())
        bucket["total"] += count
        bucket[kind] = bucket.get(kind, 0) + count
        if processing_status in {"uploaded", "extracting"}:
            bucket["processing"] += count
        if processing_status == "failed":
            bucket["failed"] += count
    return result


def _empty_counts() -> dict[str, int]:
    return {
        "total": 0,
        "paper": 0,
        "blog": 0,
        "news": 0,
        "report": 0,
        "other": 0,
        "processing": 0,
        "failed": 0,
    }


def serialize_direction(
    direction: LabDirection,
    *,
    names: dict[str, str],
    owner: MemberAccount | None = None,
    creator: MemberAccount | None = None,
    counts: dict[str, int] | None = None,
    viewer_account_id: int | None = None,
    is_admin: bool = False,
) -> dict[str, object]:
    can_edit = direction.status != DIRECTION_ARCHIVED and (
        is_admin
        or (
            viewer_account_id is not None
            and direction.owner_account_id == viewer_account_id
            and direction.status == DIRECTION_ACTIVE
        )
    )
    return {
        "id": direction.id,
        "name": direction.name,
        "description": direction.description,
        "status": direction.status,
        "owner": _account_item(owner, names),
        "owner_account_id": direction.owner_account_id,
        "creator": _account_item(creator, names),
        "created_by_account_id": direction.created_by_account_id,
        "rejection_reason": direction.rejection_reason,
        "approved_at": direction.approved_at,
        "archived_at": direction.archived_at,
        "created_at": direction.created_at,
        "updated_at": direction.updated_at,
        "counts": counts or _empty_counts(),
        "can_edit": can_edit,
        "can_archive": can_edit and direction.status == DIRECTION_ACTIVE,
        "can_restore": is_admin and direction.status == DIRECTION_ARCHIVED,
        "can_delete": is_admin and direction.status == DIRECTION_ARCHIVED,
    }


def _account_item(account: MemberAccount | None, names: dict[str, str]) -> dict[str, object] | None:
    if account is None:
        return None
    return {
        "account_id": account.id,
        "username": account.username,
        "display_name": names.get(account.open_id) or account.username,
    }


def list_admin(
    session: Session,
    *,
    status: str | None = None,
    q: str | None = None,
    owner_account_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, object]:
    page = max(1, page)
    page_size = min(max(1, page_size), MAX_PAGE_SIZE)
    filters: list[Any] = []
    if status:
        filters.append(LabDirection.status == status)
    if q:
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(LabDirection.name.ilike(pattern), LabDirection.description.ilike(pattern))
        )
    if owner_account_id is not None:
        filters.append(LabDirection.owner_account_id == owner_account_id)
    total = session.scalar(select(func.count(LabDirection.id)).where(*filters)) or 0
    rows = list(
        session.scalars(
            select(LabDirection)
            .where(*filters)
            .order_by(LabDirection.updated_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return _serialize_page(
        session, rows, total=total, page=page, page_size=page_size, is_admin=True
    )


def list_member(
    session: Session,
    account_id: int,
    *,
    q: str | None = None,
    joined_only: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, object]:
    page = max(1, page)
    page_size = min(max(1, page_size), MAX_PAGE_SIZE)
    filters: list[Any] = [
        or_(
            LabDirection.status == DIRECTION_ACTIVE,
            (
                (LabDirection.created_by_account_id == account_id)
                & LabDirection.status.in_(
                    (DIRECTION_PENDING, DIRECTION_REJECTED, DIRECTION_WITHDRAWN)
                )
            ),
            (
                (LabDirection.owner_account_id == account_id)
                & LabDirection.status.in_(
                    (DIRECTION_PENDING, DIRECTION_REJECTED, DIRECTION_WITHDRAWN)
                )
            ),
        )
    ]
    if joined_only:
        from app.db.models_libraries import LabDirectionMembership

        filters = [LabDirection.status.in_((DIRECTION_ACTIVE, DIRECTION_ARCHIVED))]
        filters.append(
            LabDirection.id.in_(
                select(LabDirectionMembership.direction_id).where(
                    LabDirectionMembership.account_id == account_id,
                    LabDirectionMembership.active.is_(True),
                )
            )
        )
    if q:
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(LabDirection.name.ilike(pattern), LabDirection.description.ilike(pattern))
        )
    total = session.scalar(select(func.count(LabDirection.id)).where(*filters)) or 0
    rows = list(
        session.scalars(
            select(LabDirection)
            .where(*filters)
            .order_by(LabDirection.updated_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return _serialize_page(
        session,
        rows,
        total=total,
        page=page,
        page_size=page_size,
        viewer_account_id=account_id,
    )


def _serialize_page(
    session: Session,
    rows: list[LabDirection],
    *,
    total: int,
    page: int,
    page_size: int,
    viewer_account_id: int | None = None,
    is_admin: bool = False,
) -> dict[str, object]:
    owner_ids = [row.owner_account_id for row in rows if row.owner_account_id]
    creator_ids = [row.created_by_account_id for row in rows if row.created_by_account_id]
    account_ids = list({value for value in [*owner_ids, *creator_ids] if value})
    accounts = _account_map(session, account_ids)
    names = resolve_account_names(session, accounts.values())
    counts = material_counts(session, [row.id for row in rows])
    from app.services.lab_memberships import membership_summaries

    memberships = membership_summaries(session, [row.id for row in rows], viewer_account_id)
    items = []
    for row in rows:
        item = serialize_direction(
            row,
            names=names,
            owner=accounts.get(row.owner_account_id) if row.owner_account_id else None,
            creator=accounts.get(row.created_by_account_id) if row.created_by_account_id else None,
            counts=counts.get(row.id),
            viewer_account_id=viewer_account_id,
            is_admin=is_admin,
        )
        if row.id in memberships:
            membership = memberships[row.id]
            item.update(
                {
                    **membership,
                    "members": membership["members"][:5],
                    "can_join": row.status == DIRECTION_ACTIVE and not membership["joined_by_me"],
                    "can_leave": membership["joined_by_me"],
                }
            )
        if row.status == DIRECTION_PENDING:
            item["similar"] = similar_directions(session, row.name, exclude_id=row.id)
        items.append(item)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def detail(
    session: Session,
    direction: LabDirection,
    *,
    viewer_account_id: int | None = None,
    is_admin: bool = False,
    include_events: bool = True,
) -> dict[str, object]:
    owner = (
        session.get(MemberAccount, direction.owner_account_id)
        if direction.owner_account_id
        else None
    )
    counts = material_counts(session, [direction.id]).get(direction.id, _empty_counts())
    creator = (
        session.get(MemberAccount, direction.created_by_account_id)
        if direction.created_by_account_id
        else None
    )
    payload = serialize_direction(
        direction,
        names=resolve_account_names(session, [row for row in (owner, creator) if row]),
        owner=owner,
        creator=creator,
        counts=counts,
        viewer_account_id=viewer_account_id,
        is_admin=is_admin,
    )
    from app.services.lab_memberships import effective_profile, membership_summaries

    membership = membership_summaries(session, [direction.id], viewer_account_id).get(direction.id)
    if membership is not None:
        payload.update(
            {
                **membership,
                "can_join": direction.status == DIRECTION_ACTIVE and not membership["joined_by_me"],
                "can_leave": membership["joined_by_me"],
            }
        )
    if get_settings().lab_recommendations_enabled:
        payload["recommendation_profile"] = effective_profile(session, direction, get_settings())
    if direction.status == DIRECTION_PENDING:
        payload["similar"] = similar_directions(session, direction.name, exclude_id=direction.id)
    if include_events:
        payload["events"] = event_items(session, direction.id)
    return payload

