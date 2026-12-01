"""Read-only academic-profile view for the admin console.

The member portal owns the editable directions; this module only aggregates the
current state (active versions, drafts, generation tasks) for administrators so
they can tell whether a member's confirmed direction is in effect.  It never
writes and never exposes draft materials beyond what the portal already shows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import FeishuChat, MemberAccount, MemberProfile
from app.db.models_research_directions import (
    DRAFT_STATUS_FAILED,
    DRAFT_STATUS_GENERATING,
    TASK_QUEUED,
    TASK_RUNNING,
    DirectionGenerationTask,
    DirectionPaperReference,
    ResearchDirection,
    ResearchDirectionVersion,
)
from app.services.research_directions import (
    direction_state,
    draft_scope,
    payload_of,
    version_scope,
)

STATE_CONFIRMED = "confirmed"
STATE_GENERATING = "generating"
STATE_FAILED = "failed"
STATE_DRAFT = "draft"
STATE_NONE = "none"
STATE_UNBOUND = "unbound"


def _direction_name(direction: ResearchDirection) -> str:
    return str(payload_of(direction).get("name") or "")


def _generation_error(direction: ResearchDirection) -> str | None:
    value = payload_of(direction).get("generation_error")
    return str(value) if value else None


def derive_status(
    *,
    account_exists: bool,
    directions: Sequence[ResearchDirection],
    versions: Mapping[int, ResearchDirectionVersion],
    task_statuses: Mapping[int, Sequence[str]] | None = None,
) -> dict[str, object]:
    """Compute the one-line academic-profile status used by the admin list."""
    if not account_exists:
        return {"state": STATE_UNBOUND}
    if not directions:
        return {"state": STATE_NONE}
    statuses = task_statuses or {}
    confirmed = next(
        (d for d in directions if d.is_active_primary and d.active_version_id is not None),
        None,
    ) or next((d for d in directions if d.active_version_id is not None), None)
    if confirmed is not None:
        version = versions.get(confirmed.active_version_id or 0)
        return {
            "state": STATE_CONFIRMED,
            "direction_id": confirmed.id,
            "direction_name": _direction_name(confirmed),
            "version_no": version.version_no if version is not None else None,
            "confirmed_at": version.confirmed_at if version is not None else None,
        }
    failed = next((d for d in directions if d.draft_status == DRAFT_STATUS_FAILED), None)
    if failed is not None:
        return {
            "state": STATE_FAILED,
            "direction_id": failed.id,
            "direction_name": _direction_name(failed),
            "generation_error": _generation_error(failed),
        }
    generating = next(
        (
            d
            for d in directions
            if d.draft_status == DRAFT_STATUS_GENERATING
            or any(status in {TASK_QUEUED, TASK_RUNNING} for status in statuses.get(d.id, ()))
        ),
        None,
    )
    if generating is not None:
        return {
            "state": STATE_GENERATING,
            "direction_id": generating.id,
            "direction_name": _direction_name(generating),
        }
    first = directions[0]
    return {
        "state": STATE_DRAFT,
        "direction_id": first.id,
        "direction_name": _direction_name(first),
        "draft_status": first.draft_status,
    }


def _directions_for_accounts(
    session: Session, account_ids: Sequence[int]
) -> list[ResearchDirection]:
    if not account_ids:
        return []
    return list(
        session.scalars(
            select(ResearchDirection)
            .where(
                ResearchDirection.owner_account_id.in_(account_ids),
                ResearchDirection.archived_at.is_(None),
            )
            .order_by(
                ResearchDirection.is_active_primary.desc(),
                ResearchDirection.updated_at.desc(),
                ResearchDirection.id.desc(),
            )
        )
    )


def _versions_by_id(
    session: Session, version_ids: Sequence[int]
) -> dict[int, ResearchDirectionVersion]:
    if not version_ids:
        return {}
    rows = session.scalars(
        select(ResearchDirectionVersion).where(ResearchDirectionVersion.id.in_(version_ids))
    )
    return {row.id: row for row in rows}


def _tasks_by_direction(
    session: Session,
    account_ids: Sequence[int],
    *,
    limit_per_direction: int,
    statuses: Sequence[str] | None = None,
    max_rows: int = 200,
) -> dict[int, list[DirectionGenerationTask]]:
    if not account_ids:
        return {}
    statement = (
        select(DirectionGenerationTask)
        .where(DirectionGenerationTask.owner_account_id.in_(account_ids))
        .order_by(DirectionGenerationTask.created_at.desc())
        .limit(max_rows)
    )
    if statuses:
        statement = statement.where(DirectionGenerationTask.status.in_(statuses))
    grouped: dict[int, list[DirectionGenerationTask]] = {}
    for task in session.scalars(statement):
        bucket = grouped.setdefault(task.direction_id, [])
        if len(bucket) < limit_per_direction:
            bucket.append(task)
    return grouped


def status_by_open_id(session: Session, open_ids: set[str]) -> dict[str, dict[str, object]]:
    """Batch status for the member list; one query per table, no N+1."""
    result: dict[str, dict[str, object]] = {
        open_id: {"state": STATE_UNBOUND} for open_id in open_ids
    }
    if not open_ids:
        return result
    accounts = list(
        session.scalars(select(MemberAccount).where(MemberAccount.open_id.in_(open_ids)))
    )
    if not accounts:
        return result
    directions = _directions_for_accounts(session, [account.id for account in accounts])
    versions = _versions_by_id(
        session, [d.active_version_id for d in directions if d.active_version_id is not None]
    )
    tasks = _tasks_by_direction(
        session,
        [account.id for account in accounts],
        limit_per_direction=1,
        statuses=(TASK_QUEUED, TASK_RUNNING),
        max_rows=100,
    )
    by_account: dict[int, list[ResearchDirection]] = {}
    for direction in directions:
        by_account.setdefault(direction.owner_account_id, []).append(direction)
    for account in accounts:
        account_directions = by_account.get(account.id, [])
        result[account.open_id] = derive_status(
            account_exists=True,
            directions=account_directions,
            versions=versions,
            task_statuses={
                direction.id: [task.status for task in tasks.get(direction.id, [])]
                for direction in account_directions
            },
        )
    return result


def _admin_ref(ref: DirectionPaperReference) -> dict[str, object]:
    return {
        "title": ref.title,
        "authors": list(ref.authors or []),
        "year": ref.year,
        "doi": ref.canonical_doi,
        "arxiv": ref.canonical_arxiv,
        "url": ref.url,
        "parse_status": ref.parse_status,
        "verified": ref.user_verified_at is not None,
    }


def _admin_task(task: DirectionGenerationTask) -> dict[str, object]:
    return {
        "id": task.id,
        "status": task.status,
        "phase": task.phase,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "created_at": task.created_at,
        "finished_at": task.finished_at,
    }


def profile_view(session: Session, profile: MemberProfile) -> dict[str, object]:
    """Full read-only view for one member profile, including drafts and tasks."""
    chat_id_value = profile.primary_chat_id
    chat_name = session.scalar(
        select(FeishuChat.chat_name).where(FeishuChat.chat_id == chat_id_value)
    )
    base: dict[str, object] = {
        "member_profile_id": profile.id,
        "chat_id": chat_id_value,
        "chat_name": chat_name,
        "member_name": profile.name,
        "legacy_research_direction": profile.research_direction,
        "keywords": list(profile.keywords or []),
        "negative_keywords": list(profile.negative_keywords or []),
        "profile_enabled": profile.enabled,
    }
    account = session.scalar(select(MemberAccount).where(MemberAccount.open_id == profile.open_id))
    if account is None:
        base.update(
            {
                "account": None,
                "state": STATE_UNBOUND,
                "status": {"state": STATE_UNBOUND},
                "directions": [],
                "archived_count": 0,
            }
        )
        return base
    directions = _directions_for_accounts(session, [account.id])
    versions = _versions_by_id(
        session, [d.active_version_id for d in directions if d.active_version_id is not None]
    )
    tasks = _tasks_by_direction(session, [account.id], limit_per_direction=3)
    scopes = [draft_scope(direction.id) for direction in directions] + [
        version_scope(version.id) for version in versions.values()
    ]
    refs_by_scope: dict[str, list[DirectionPaperReference]] = {}
    if scopes:
        for ref in session.scalars(
            select(DirectionPaperReference)
            .where(DirectionPaperReference.scope_key.in_(scopes))
            .order_by(DirectionPaperReference.id.asc())
        ):
            refs_by_scope.setdefault(ref.scope_key, []).append(ref)
    items: list[dict[str, object]] = []
    for direction in directions:
        payload = payload_of(direction)
        active = versions.get(direction.active_version_id or 0)
        draft_papers = refs_by_scope.get(draft_scope(direction.id), [])
        active_papers = (
            refs_by_scope.get(version_scope(active.id), []) if active is not None else []
        )
        items.append(
            {
                "id": direction.id,
                "name": payload.get("name") or "",
                "description": payload.get("description") or "",
                "relation_type": payload.get("relation_type"),
                "is_active_primary": direction.is_active_primary,
                "state": direction_state(direction, active),
                "draft_status": direction.draft_status,
                "draft_revision": direction.draft_revision,
                "generation_error": payload.get("generation_error"),
                "updated_at": direction.updated_at,
                "active_version": None
                if active is None
                else {
                    "version_no": active.version_no,
                    "relation_type": active.relation_type,
                    "confirmed_at": active.confirmed_at,
                    "structured": active.structured,
                    "excluded_topics": list(active.excluded_topics or []),
                    "papers": [_admin_ref(ref) for ref in active_papers],
                },
                "draft": {
                    "paper_count": len(draft_papers),
                    "papers": [_admin_ref(ref) for ref in draft_papers],
                    "generation_error": payload.get("generation_error"),
                },
                "tasks": [_admin_task(task) for task in tasks.get(direction.id, [])],
            }
        )
    archived_count = (
        session.scalar(
            select(func.count())
            .select_from(ResearchDirection)
            .where(
                ResearchDirection.owner_account_id == account.id,
                ResearchDirection.archived_at.is_not(None),
            )
        )
        or 0
    )
    status = derive_status(
        account_exists=True,
        directions=directions,
        versions=versions,
        task_statuses={
            direction.id: [task.status for task in tasks.get(direction.id, [])]
            for direction in directions
        },
    )
    base.update(
        {
            "account": {
                "id": account.id,
                "username": account.username,
                "display_name": account.display_name,
                "enabled": account.enabled,
                "last_login_at": account.last_login_at,
            },
            "state": status.get("state"),
            "status": status,
            "directions": items,
            "archived_count": archived_count,
        }
    )
    return base
