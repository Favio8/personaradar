"""Account-level memberships and versioned, grounded lab recommendation profiles."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import MemberAccount
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_libraries import LabDirectionMembership, LabDirectionProfileVersion
from app.services.lab_directions import LabDirectionError
from app.services.member_names import resolve_account_names


class LabProfilePayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    overview: str = Field(default="", max_length=1600)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    core_questions: list[str] = Field(default_factory=list, max_length=10)
    methods: list[str] = Field(default_factory=list, max_length=12)
    tasks: list[str] = Field(default_factory=list, max_length=12)
    boundaries: str = Field(default="", max_length=1000)
    excluded_topics: list[str] = Field(default_factory=list, max_length=20)


class LabProfileExtraction(LabProfilePayload):
    field_sources: dict[str, list[int]] = Field(default_factory=dict, max_length=100)


def grounded_payload(
    raw: dict[str, Any], inputs: list[dict[str, Any]], name: str, description: str
) -> dict[str, Any]:
    extracted = LabProfileExtraction.model_validate(raw)
    payload = extracted.model_dump(exclude={"field_sources"})
    known = {0, *(int(m["id"]) for m in inputs)}
    sources = {
        key: ids for key, ids in extracted.field_sources.items() if ids and set(ids).issubset(known)
    }
    for field, value in list(payload.items()):
        if isinstance(value, list):
            payload[field] = [item for item in value if f"{field}:{item}" in sources]
        elif value and field not in sources:
            payload[field] = ""
    if not payload["overview"]:
        payload["overview"], sources["overview"] = description, [0]
    if not payload["keywords"]:
        payload["keywords"], sources[f"keywords:{name}"] = [name], [0]
    payload["_field_sources"] = sources
    return payload


def enabled() -> None:
    if not get_settings().lab_memberships_enabled:
        raise LabDirectionError("feature_disabled", "方向加入功能尚未开放", 403)


def set_membership(
    session: Session, account_id: int, direction_id: int, *, active: bool
) -> dict[str, object]:
    enabled()
    account = session.get(MemberAccount, account_id)
    if account is None or not account.enabled:
        raise LabDirectionError("account_disabled", "账号不可用", 403)
    direction = session.scalar(
        select(LabDirection).where(LabDirection.id == direction_id).with_for_update()
    )
    if direction is None:
        raise LabDirectionError("not_found", "课题组方向不存在", 404)
    if active and direction.status != "active":
        raise LabDirectionError("not_active", "只能加入进行中的方向", 409)
    row = session.scalar(
        select(LabDirectionMembership).where(
            LabDirectionMembership.direction_id == direction_id,
            LabDirectionMembership.account_id == account_id,
        )
    )
    changed = (row is None and active) or (row is not None and row.active != active)
    if changed:
        if row is None:
            row = LabDirectionMembership(
                direction_id=direction_id, account_id=account_id, active=True, revision=1
            )
            session.add(row)
        else:
            row.active = active
            row.revision += 1
            row.left_at = None if active else datetime.now(UTC)
            if active:
                row.joined_at = datetime.now(UTC)
        from app.services.lab_directions import add_event

        add_event(
            session,
            direction.id,
            "member.joined" if active else "member.left",
            actor_kind="member",
            actor_account_id=account_id,
            payload={"account_id": account_id},
        )
        session.flush()
    return {
        "direction_id": direction_id,
        "joined": bool(row and row.active),
        "revision": row.revision if row else 0,
        "changed": changed,
    }


def membership_summaries(
    session: Session, ids: list[int], viewer: int | None = None
) -> dict[int, dict[str, Any]]:
    if not ids or not get_settings().lab_memberships_enabled:
        return {}
    rows = session.execute(
        select(LabDirectionMembership, MemberAccount)
        .join(MemberAccount, MemberAccount.id == LabDirectionMembership.account_id)
        .where(
            LabDirectionMembership.direction_id.in_(ids),
            LabDirectionMembership.active.is_(True),
            MemberAccount.enabled.is_(True),
        )
        .order_by(LabDirectionMembership.joined_at, MemberAccount.id)
    ).all()
    owners = session.execute(
        select(LabDirection.id, MemberAccount)
        .join(MemberAccount, MemberAccount.id == LabDirection.owner_account_id)
        .where(LabDirection.id.in_(ids))
        .order_by(LabDirection.id)
    ).all()
    accounts = [account for _, account in rows]
    accounts.extend(account for _, account in owners)
    names = resolve_account_names(session, accounts)
    result: dict[int, dict[str, Any]] = {
        i: {"member_count": 0, "members": [], "joined_by_me": False} for i in ids
    }
    owner_ids = {direction_id: account.id for direction_id, account in owners}
    for direction_id, account in owners:
        result[direction_id]["members"].append(
            {
                "account_id": account.id,
                "display_name": names.get(account.open_id) or "未设置姓名",
                "joined_at": None,
                "is_me": account.id == viewer,
                "is_owner": True,
            }
        )
    for membership, account in rows:
        item = result[membership.direction_id]
        if account.id == viewer:
            item["joined_by_me"] = True
        if account.id == owner_ids.get(membership.direction_id):
            item["members"][0]["joined_at"] = membership.joined_at
            continue
        item["members"].append(
            {
                "account_id": account.id,
                "display_name": names.get(account.open_id) or "未设置姓名",
                "joined_at": membership.joined_at,
                "is_me": account.id == viewer,
                "is_owner": False,
            }
        )
    for item in result.values():
        item["member_count"] = len(item["members"])
    return result


def members(
    session: Session,
    direction: LabDirection,
    viewer: int | None = None,
    *,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    data = membership_summaries(session, [direction.id], viewer).get(direction.id, {})
    items = data.get("members", [])
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": len(items),
        "page": page,
        "page_size": page_size,
    }


def latest_profile(session: Session, direction_id: int) -> LabDirectionProfileVersion | None:
    return session.scalar(
        select(LabDirectionProfileVersion)
        .where(LabDirectionProfileVersion.direction_id == direction_id)
        .order_by(LabDirectionProfileVersion.version.desc())
        .limit(1)
    )


def profile_inputs(
    session: Session, direction: LabDirection, settings: Settings
) -> tuple[str, list[dict[str, Any]], int]:
    rows = list(
        session.scalars(
            select(LabDirectionMaterial)
            .where(
                LabDirectionMaterial.direction_id == direction.id,
                LabDirectionMaterial.removed_at.is_(None),
                LabDirectionMaterial.processing_status == "ready",
            )
            .order_by(LabDirectionMaterial.updated_at.desc(), LabDirectionMaterial.id.desc())
        )
    )
    inputs: list[dict[str, Any]] = [
        {
            "id": m.id,
            "kind": m.kind,
            "title": m.title,
            "tags": list(m.tags or []),
            "text": (m.abstract or m.excerpt or m.summary_zh or "")[:1200],
            "updated_at": str(m.updated_at),
        }
        for m in rows
    ]
    identity = {"name": direction.name, "description": direction.description, "materials": inputs}
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in inputs:
        buckets[item["kind"]].append(item)
    selected: list[dict[str, Any]] = []
    while any(buckets.values()) and len(selected) < settings.lab_profile_max_materials:
        for kind in sorted(buckets):
            if buckets[kind] and len(selected) < settings.lab_profile_max_materials:
                selected.append(buckets[kind].pop(0))
    return digest, selected, len(rows)


def effective_profile(
    session: Session, direction: LabDirection, settings: Settings
) -> dict[str, Any]:
    digest, inputs, total = profile_inputs(session, direction, settings)
    version = latest_profile(session, direction.id)
    fresh = version is not None and version.source_hash == digest
    # Stale/deleted material must never remain an effective evidence source.
    payload: dict[str, Any] = (
        dict(version.payload)
        if fresh and version
        else {"overview": direction.description, "keywords": []}
    )
    payload.update(direction.profile_overrides or {})
    field_sources = payload.pop("_field_sources", {})
    return {
        "version_id": version.id if fresh and version else 0,
        "version": version.version if fresh and version else 0,
        "source_hash": digest,
        "status": direction.profile_status
        if fresh
        or (direction.profile_status == "failed" and direction.profile_input_hash == digest)
        else "pending",
        "source": "materials" if fresh else "name_description",
        "payload": payload,
        "overrides": direction.profile_overrides or {},
        "field_sources": field_sources,
        "coverage": {"total": total, "included": len(inputs), "limited": len(inputs) < total},
        "materials": [{"id": x["id"], "title": x["title"], "kind": x["kind"]} for x in inputs],
    }


def _append_profile(
    session: Session,
    direction: LabDirection,
    digest: str,
    payload: dict[str, Any],
    materials: list[dict[str, Any]],
    total: int,
) -> LabDirectionProfileVersion:
    last = latest_profile(session, direction.id)
    row = LabDirectionProfileVersion(
        direction_id=direction.id,
        version=(last.version if last else 0) + 1,
        source_hash=digest,
        payload=payload,
        overrides=dict(direction.profile_overrides or {}),
        materials=[{"id": m["id"], "title": m["title"], "kind": m["kind"]} for m in materials],
        coverage={"total": total, "included": len(materials), "limited": len(materials) < total},
    )
    session.add(row)
    direction.profile_status = "ready"
    direction.profile_input_hash = digest
    direction.profile_started_at = None
    session.flush()
    return row


def correct_profile(session: Session, direction_id: int, changes: dict[str, Any]) -> dict[str, Any]:
    direction = session.scalar(
        select(LabDirection).where(LabDirection.id == direction_id).with_for_update()
    )
    if direction is None:
        raise LabDirectionError("not_found", "方向不存在", 404)
    if direction.status != "active":
        raise LabDirectionError("not_active", "只能修正进行中方向的推荐画像", 409)
    merged = {**(direction.profile_overrides or {}), **changes}
    LabProfilePayload.model_validate(merged)
    settings = get_settings()
    current = effective_profile(session, direction, settings)
    digest, inputs, total = profile_inputs(session, direction, settings)
    direction.profile_overrides = merged
    _append_profile(
        session,
        direction,
        digest,
        {**current["payload"], "_field_sources": current["field_sources"]},
        inputs,
        total,
    )
    return effective_profile(session, direction, settings)


def build_profile(session: Session, direction_id: int, *, force: bool = False) -> dict[str, object]:
    settings = get_settings()
    if not settings.lab_recommendations_enabled:
        return {"ok": False, "reason": "disabled"}
    direction = session.scalar(
        select(LabDirection).where(LabDirection.id == direction_id).with_for_update()
    )
    if direction is None or direction.status != "active":
        return {"ok": False, "reason": "inactive"}
    digest, inputs, total = profile_inputs(session, direction, settings)
    started = direction.profile_started_at
    if started and started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if (
        direction.profile_status == "building"
        and started
        and started > datetime.now(UTC) - timedelta(minutes=10)
    ):
        return {"ok": False, "reason": "busy"}
    if (
        not force
        and direction.profile_input_hash == digest
        and direction.profile_status in {"ready", "failed"}
    ):
        return {"ok": True, "reason": "unchanged"}
    direction.profile_status = "building"
    direction.profile_input_hash = digest
    claimed_at = datetime.now(UTC)
    direction.profile_started_at = claimed_at
    name, description = direction.name, direction.description
    session.commit()
    try:
        from app.services.llm_service import LlmService

        if not inputs:
            payload = LabProfilePayload(overview=description, keywords=[name]).model_dump()
        else:
            raw = LlmService(settings).build_lab_profile(
                {"name": name, "description": description, "materials": inputs}
            )
            payload = grounded_payload(raw, inputs, name, description)
    except Exception:
        session.rollback()
        direction = session.get(LabDirection, direction_id, populate_existing=True)
        if (
            direction
            and direction.profile_input_hash == digest
            and direction.profile_started_at == claimed_at
        ):
            direction.profile_status = "failed"
            direction.profile_started_at = None
            session.commit()
        return {"ok": False, "reason": "model_failed"}
    direction = session.scalar(
        select(LabDirection)
        .where(LabDirection.id == direction_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if direction is None or direction.status != "active":
        session.rollback()
        return {"ok": False, "reason": "inactive"}
    if direction.profile_started_at != claimed_at:
        session.rollback()
        return {"ok": False, "reason": "superseded"}
    current_hash, _, _ = profile_inputs(session, direction, settings)
    if current_hash != digest:
        direction.profile_status = "pending"
        session.commit()
        return {"ok": False, "reason": "stale"}
    version = _append_profile(session, direction, digest, payload, inputs, total)
    session.commit()
    return {"ok": True, "version": version.version}


def joined_contexts(session: Session, open_id: str, settings: Settings) -> list[dict[str, Any]]:
    if not settings.lab_recommendations_enabled:
        return []
    rows = session.execute(
        select(LabDirectionMembership, LabDirection)
        .join(LabDirection, LabDirection.id == LabDirectionMembership.direction_id)
        .join(MemberAccount, MemberAccount.id == LabDirectionMembership.account_id)
        .where(
            MemberAccount.open_id == open_id,
            MemberAccount.enabled.is_(True),
            LabDirectionMembership.active.is_(True),
            LabDirection.status == "active",
        )
        .order_by(LabDirection.id)
    ).all()
    result = []
    for membership, direction in rows:
        data = effective_profile(session, direction, settings)
        payload = data["payload"]
        result.append(
            {
                "direction_id": direction.id,
                "version_id": data["version_id"],
                "version_no": data["version"],
                "membership_revision": membership.revision,
                "source_hash": data["source_hash"],
                "name": direction.name,
                **{k: v for k, v in payload.items() if k in LabProfilePayload.model_fields},
            }
        )
    return result


def context_hash(contexts: list[dict[str, Any]]) -> str:
    return hashlib.sha256(
        json.dumps(contexts, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def joined_open_ids(session: Session, open_ids: set[str]) -> set[str]:
    if not open_ids:
        return set()
    return set(
        session.scalars(
            select(MemberAccount.open_id)
            .join(LabDirectionMembership, LabDirectionMembership.account_id == MemberAccount.id)
            .join(LabDirection, LabDirection.id == LabDirectionMembership.direction_id)
            .where(
                MemberAccount.open_id.in_(open_ids),
                MemberAccount.enabled.is_(True),
                LabDirectionMembership.active.is_(True),
                LabDirection.status == "active",
            )
        )
    )
