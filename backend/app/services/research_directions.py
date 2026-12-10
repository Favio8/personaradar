"""Research-direction lifecycle: drafts, immutable versions, confirmation, profile.

Layering follows the repository rule: routes handle HTTP, this service owns
business rules/transactions, workers run async generation, models persist facts.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import MemberAccount, Paper
from app.db.models_research_directions import (
    DRAFT_STATUS_DRAFT,
    DRAFT_STATUS_FAILED,
    DRAFT_STATUS_GENERATING,
    DRAFT_STATUS_READY,
    PARSE_AMBIGUOUS,
    PARSE_RESOLVED,
    PARSE_USER_ONLY,
    RELATION_FOCUS,
    RELATION_PRIMARY,
    DirectionGenerationTask,
    DirectionPaperReference,
    DirectionRevisionEvent,
    ResearchDirection,
    ResearchDirectionVersion,
)
from app.schemas.research_directions import DirectionPatchRequest, FieldBasis, StructuredDirection
from app.services.paper_identity import (
    duplicate_references,
    paper_keys,
    reference_keys,
    unique_references,
)

STRUCTURED_FIELDS = (
    "normalized_name",
    "normalized_name_en",
    "overview",
    "core_questions",
    "methods",
    "tasks",
    "research_objects",
    "keywords_zh",
    "keywords_en",
    "boundaries",
    "representative_papers",
    "matching_summary",
    "pending_items",
    "conflicts",
    "field_basis",
)
MATERIAL_FIELDS = ("name", "description", "relation_type", "excluded_topics")


class DirectionError(Exception):
    """Business-rule failure with a stable machine code and HTTP status."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _settings() -> Settings:
    return get_settings()


def _now() -> datetime:
    return datetime.now(UTC)


def _clean_text(value: object, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _clean_topics(values: object, *, max_items: int, max_chars: int) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned: list[str] = []
    for item in values:
        text = _clean_text(item, max_chars)
        if text and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= max_items:
            break
    return cleaned


def empty_payload() -> dict[str, object]:
    return {
        "name": "",
        "description": "",
        "relation_type": RELATION_FOCUS,
        "excluded_topics": [],
        "structured": StructuredDirection().model_dump(),
        "structured_source": None,
        "generated_revision": None,
        "generated_hash": None,
        "generated_at": None,
        "generation_error": None,
        "last_confirmed_hash": None,
        "conflicts_acknowledged": False,
    }


def payload_of(direction: ResearchDirection) -> dict[str, object]:
    base = empty_payload()
    raw = direction.draft_payload if isinstance(direction.draft_payload, dict) else {}
    base.update(raw)
    if not isinstance(base.get("structured"), dict):
        base["structured"] = StructuredDirection().model_dump()
    if not isinstance(base.get("excluded_topics"), list):
        base["excluded_topics"] = []
    return base


def structured_of(direction: ResearchDirection) -> StructuredDirection:
    payload = payload_of(direction)
    try:
        structured = StructuredDirection.model_validate(payload.get("structured") or {})
        # Older model results used individual keywords as provenance keys.
        # Keep the content, but do not present those entries as field evidence.
        return structured.model_copy(
            update={
                "field_basis": {
                    key: value
                    for key, value in structured.field_basis.items()
                    if key in STRUCTURED_FIELDS and key != "field_basis"
                }
            }
        )
    except ValueError:
        return StructuredDirection()


def _material_input(
    payload: dict[str, object], refs: list[DirectionPaperReference]
) -> dict[str, Any]:
    papers = []
    for ref in sorted(refs, key=lambda item: item.id):
        papers.append(
            {
                "ref_id": ref.id,
                **({"reference_role": "background"} if ref.reference_role == "background" else {}),
                "title": ref.title or "",
                "doi": ref.canonical_doi or "",
                "arxiv": ref.canonical_arxiv or "",
                "abstract": ref.abstract or "",
                "material_level": ref.material_level,
                "verified": ref.user_verified_at is not None,
            }
        )
    return {
        "name": payload.get("name") or "",
        "description": payload.get("description") or "",
        "relation_type": payload.get("relation_type") or RELATION_FOCUS,
        "excluded_topics": payload.get("excluded_topics") or [],
        "papers": papers,
    }


def materials_hash(payload: dict[str, object], refs: list[DirectionPaperReference]) -> str:
    canonical = json.dumps(
        _material_input(payload, refs), ensure_ascii=False, sort_keys=True, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def draft_hash(direction: ResearchDirection, refs: list[DirectionPaperReference]) -> str:
    payload = payload_of(direction)
    state = _material_input(payload, refs)
    state["structured"] = payload.get("structured") or {}
    canonical = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def draft_scope(direction_id: int) -> str:
    return f"d{direction_id}"


def version_scope(version_id: int) -> str:
    return f"v{version_id}"


def load_direction(session: Session, account_id: int, direction_id: int) -> ResearchDirection:
    direction = session.get(ResearchDirection, direction_id)
    if direction is None or direction.owner_account_id != account_id:
        raise DirectionError("not_found", "研究方向不存在", 404)
    return direction


def lock_direction(session: Session, account_id: int, direction_id: int) -> ResearchDirection:
    direction = session.scalars(
        select(ResearchDirection).where(ResearchDirection.id == direction_id).with_for_update()
    ).one_or_none()
    if direction is None or direction.owner_account_id != account_id:
        raise DirectionError("not_found", "研究方向不存在", 404)
    return direction


def active_version(
    session: Session, direction: ResearchDirection
) -> ResearchDirectionVersion | None:
    if direction.active_version_id is None:
        return None
    return session.get(ResearchDirectionVersion, direction.active_version_id)


def draft_refs(session: Session, direction_id: int) -> list[DirectionPaperReference]:
    return list(
        session.scalars(
            select(DirectionPaperReference)
            .where(
                DirectionPaperReference.direction_id == direction_id,
                DirectionPaperReference.version_id.is_(None),
            )
            .order_by(DirectionPaperReference.id.asc())
        )
    )


def version_refs(session: Session, version_id: int) -> list[DirectionPaperReference]:
    return list(
        session.scalars(
            select(DirectionPaperReference)
            .where(DirectionPaperReference.version_id == version_id)
            .order_by(DirectionPaperReference.id.asc())
        )
    )


def verified_refs(session: Session, direction_id: int) -> list[DirectionPaperReference]:
    return [
        ref
        for ref in draft_refs(session, direction_id)
        if ref.user_verified_at is not None
        and ref.parse_status in {PARSE_RESOLVED, PARSE_USER_ONLY, PARSE_AMBIGUOUS}
    ]


def add_event(
    session: Session,
    direction: ResearchDirection,
    action: str,
    *,
    actor_account_id: int | None,
    summary: dict[str, object] | None = None,
    from_version_no: int | None = None,
    to_version_no: int | None = None,
) -> DirectionRevisionEvent:
    event = DirectionRevisionEvent(
        direction_id=direction.id,
        actor_account_id=actor_account_id,
        action=action,
        from_version_no=from_version_no,
        to_version_no=to_version_no,
        summary=summary or {},
    )
    session.add(event)
    return event


def direction_state(
    direction: ResearchDirection,
    active: ResearchDirectionVersion | None,
    *,
    current_hash: str | None = None,
) -> str:
    if direction.archived_at is not None:
        return "archived"
    if direction.draft_status == DRAFT_STATUS_GENERATING:
        return "generating"
    if direction.draft_status == DRAFT_STATUS_FAILED:
        return "failed"
    if active is None:
        return "ready" if direction.draft_status == DRAFT_STATUS_READY else "draft"
    payload = payload_of(direction)
    confirmed_hash = str(payload.get("last_confirmed_hash") or "")
    if current_hash and confirmed_hash and current_hash != confirmed_hash:
        return "confirmed_with_draft"
    if direction.draft_status == DRAFT_STATUS_READY:
        return "confirmed_with_draft"
    return "confirmed"


def serialize_ref(ref: DirectionPaperReference) -> dict[str, object]:
    return {
        "id": ref.id,
        "input_kind": ref.input_kind,
        "reference_role": ref.reference_role,
        "raw_input": ref.raw_input,
        "paper_id": ref.paper_id,
        "title": ref.title,
        "authors": list(ref.authors or []),
        "year": ref.year,
        "abstract_available": bool((ref.abstract or "").strip()),
        "abstract": ref.abstract,
        "url": ref.url,
        "doi": ref.canonical_doi,
        "arxiv": ref.canonical_arxiv,
        "material_level": ref.material_level,
        "parse_status": ref.parse_status,
        "parse_error": ref.parse_error,
        "source": ref.source,
        "candidates": list(ref.candidates or []),
        "verified": ref.user_verified_at is not None,
        "private_file_id": ref.private_file_id,
    }


def serialize_version(version: ResearchDirectionVersion) -> dict[str, object]:
    return {
        "id": version.id,
        "version_no": version.version_no,
        "relation_type": version.relation_type,
        "structured": version.structured,
        "excluded_topics": list(version.excluded_topics or []),
        "paper_count": len(version.material_snapshot or []),
        "generation_meta": version.generation_meta,
        "confirmed_at": version.confirmed_at,
    }


def summary_for(
    session: Session,
    direction: ResearchDirection,
    *,
    include_draft: bool = True,
) -> dict[str, object]:
    active = active_version(session, direction)
    payload = payload_of(direction)
    refs = draft_refs(session, direction.id) if include_draft else []
    current_hash = draft_hash(direction, refs) if include_draft else None
    item: dict[str, object] = {
        "id": direction.id,
        "name": payload.get("name") or "",
        "relation_type": payload.get("relation_type") or RELATION_FOCUS,
        "state": direction_state(direction, active, current_hash=current_hash),
        "draft_revision": direction.draft_revision,
        "draft_status": direction.draft_status,
        "updated_at": direction.updated_at,
        "archived": direction.archived_at is not None,
        "active_version": serialize_version(active) if active is not None else None,
    }
    if include_draft:
        item["draft"] = {
            "revision": direction.draft_revision,
            "name": payload.get("name") or "",
            "description": payload.get("description") or "",
            "relation_type": payload.get("relation_type") or RELATION_FOCUS,
            "excluded_topics": _str_list(payload.get("excluded_topics")),
            "structured": structured_of(direction).model_dump(),
            "structured_source": payload.get("structured_source"),
            "generated_revision": payload.get("generated_revision"),
            "generated_hash": payload.get("generated_hash"),
            "generated_at": payload.get("generated_at"),
            "generation_error": payload.get("generation_error"),
            "stale": bool(
                not (active is not None and current_hash == payload.get("last_confirmed_hash"))
                and (
                    payload.get("reviewed_materials_hash")
                    and payload.get("reviewed_materials_hash") != materials_hash(payload, refs)
                    or payload.get("generated_hash")
                    and (
                        payload.get("generated_hash") != materials_hash(payload, refs)
                        or payload.get("generated_revision") != direction.draft_revision
                    )
                )
            ),
            "paper_count": len(refs),
            "verified_paper_count": len(
                unique_references(
                    [
                        ref
                        for ref in refs
                        if ref.user_verified_at is not None
                        and ref.parse_status in {PARSE_RESOLVED, PARSE_USER_ONLY}
                    ]
                )
            ),
        }
    return item


def list_directions(
    session: Session,
    account_id: int,
    *,
    include_archived: bool = False,
) -> list[dict[str, object]]:
    statement = select(ResearchDirection).where(ResearchDirection.owner_account_id == account_id)
    if not include_archived:
        statement = statement.where(ResearchDirection.archived_at.is_(None))
    rows = list(
        session.scalars(
            statement.order_by(
                ResearchDirection.is_active_primary.desc(),
                ResearchDirection.updated_at.desc(),
                ResearchDirection.id.desc(),
            )
        )
    )
    return [summary_for(session, direction) for direction in rows]


def _validate_name(name: str) -> str:
    settings = _settings()
    cleaned = name.strip()
    if len(cleaned) < settings.rd_name_min_chars:
        raise DirectionError(
            "name_too_short", f"方向名称至少 {settings.rd_name_min_chars} 个字符", 422
        )
    if len(cleaned) > settings.rd_name_max_chars:
        raise DirectionError(
            "name_too_long", f"方向名称最多 {settings.rd_name_max_chars} 个字符", 422
        )
    return cleaned


def _validate_description(description: str, *, require_min: bool) -> str:
    settings = _settings()
    cleaned = description.strip()
    if len(cleaned) > settings.rd_description_max_chars:
        raise DirectionError(
            "description_too_long",
            f"自由描述最多 {settings.rd_description_max_chars} 个字符",
            422,
        )
    if require_min and len(cleaned) < settings.rd_description_min_chars:
        raise DirectionError(
            "description_too_short",
            f"自由描述至少 {settings.rd_description_min_chars} 个字符",
            422,
        )
    return cleaned


def create_direction(
    session: Session,
    account_id: int,
    *,
    name: str,
    description: str,
    relation_type: str,
    excluded_topics: list[str],
) -> ResearchDirection:
    settings = _settings()
    count = int(
        session.scalar(
            select(func.count())
            .select_from(ResearchDirection)
            .where(
                ResearchDirection.owner_account_id == account_id,
                ResearchDirection.archived_at.is_(None),
            )
        )
        or 0
    )
    if count >= settings.rd_max_directions:
        raise DirectionError(
            "too_many_directions",
            f"每人最多维护 {settings.rd_max_directions} 个未归档方向",
            409,
        )
    payload = empty_payload()
    payload["name"] = _validate_name(name)
    payload["description"] = _validate_description(description, require_min=False)
    payload["relation_type"] = (
        relation_type if relation_type in {RELATION_PRIMARY, RELATION_FOCUS} else RELATION_FOCUS
    )
    payload["excluded_topics"] = _clean_topics(
        excluded_topics,
        max_items=settings.rd_max_excluded_topics,
        max_chars=settings.rd_max_excluded_topic_chars,
    )
    direction = ResearchDirection(
        owner_account_id=account_id,
        draft_payload=payload,
        draft_revision=1,
        draft_status=DRAFT_STATUS_DRAFT,
    )
    session.add(direction)
    session.flush()
    add_event(session, direction, "create", actor_account_id=account_id)
    return direction


def update_draft(
    session: Session,
    account_id: int,
    direction_id: int,
    patch: DirectionPatchRequest,
) -> ResearchDirection:
    settings = _settings()
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        raise DirectionError("archived", "已归档方向需先恢复再编辑", 409)
    if patch.expected_revision != direction.draft_revision:
        raise DirectionError("revision_conflict", "草稿已被其他页面修改，请刷新后重试", 409)

    payload = payload_of(direction)
    changed: list[str] = []
    if patch.name is not None:
        name = _validate_name(patch.name)
        if name != payload.get("name"):
            payload["name"] = name
            changed.append("name")
    if patch.description is not None:
        description = _validate_description(patch.description, require_min=False)
        if description != payload.get("description"):
            payload["description"] = description
            changed.append("description")
    if patch.relation_type is not None and patch.relation_type != payload.get("relation_type"):
        payload["relation_type"] = patch.relation_type
        changed.append("relation_type")
    if patch.excluded_topics is not None:
        topics = _clean_topics(
            patch.excluded_topics,
            max_items=settings.rd_max_excluded_topics,
            max_chars=settings.rd_max_excluded_topic_chars,
        )
        if topics != payload.get("excluded_topics"):
            payload["excluded_topics"] = topics
            changed.append("excluded_topics")
    for ref_id in dict.fromkeys(patch.removed_ref_ids):
        ref = session.get(DirectionPaperReference, ref_id)
        if ref is None or ref.direction_id != direction.id or ref.version_id is not None:
            raise DirectionError("not_found", "代表论文条目不存在", 404)
        session.delete(ref)
        changed.append("papers")
    if patch.structured is not None:
        current_refs = draft_refs(session, direction.id)
        known_ids = {ref.id for ref in current_refs}
        structured = patch.structured.model_dump()
        for citation in structured.get("representative_papers") or []:
            ref_id = int(citation.get("ref_id") or 0)
            if ref_id not in known_ids:
                raise DirectionError(
                    "unknown_paper_reference",
                    "方向说明只能引用本方向已录入的代表论文",
                    422,
                )
        previous = structured_of(direction).model_dump()
        # Provenance belongs to the server; an old client may omit it on a
        # no-op save. Preserve unchanged field evidence rather than erasing it.
        structured["field_basis"] = dict(previous.get("field_basis") or {})
        edited_fields = [
            key
            for key in STRUCTURED_FIELDS
            if key not in {"field_basis", "conflicts", "pending_items", "representative_papers"}
            and structured.get(key) != previous.get(key)
        ]
        for key in edited_fields:
            structured["field_basis"][key] = {
                "source": "user_edit",
                "ref_ids": [],
                "note": "本人修改并核对",
            }
        hint = "问题、方法或边界已修改，请核对匹配摘要与关键词是否一致"
        if (
            set(edited_fields) & {"core_questions", "methods", "boundaries"}
            and previous.get("matching_summary")
            and structured.get("matching_summary") == previous.get("matching_summary")
            and not patch.acknowledge_conflicts
        ):
            structured["conflicts"] = list(dict.fromkeys([*structured["conflicts"], hint]))
        if patch.acknowledge_conflicts:
            structured["conflicts"] = [item for item in structured["conflicts"] if item != hint]
        if structured != payload.get("structured") or patch.acknowledge_conflicts:
            payload["structured"] = structured
            payload["structured_source"] = "manual"
            payload["generated_revision"] = None
            payload["reviewed_materials_hash"] = materials_hash(payload, current_refs)
            changed.append("structured")

    if not changed:
        return direction

    # Any draft edit invalidates a previously generated candidate (PRD 2.5).
    payload["draft_status"] = DRAFT_STATUS_DRAFT
    payload["generation_error"] = None
    payload["generated_revision"] = None
    if "structured" in changed:
        payload["generated_hash"] = None
    direction.draft_payload = payload
    direction.draft_revision += 1
    direction.draft_status = DRAFT_STATUS_DRAFT
    direction.generated_revision = None
    direction.updated_at = _now()
    add_event(
        session,
        direction,
        "save",
        actor_account_id=account_id,
        summary={"fields": changed},
    )
    session.flush()
    return direction


def get_direction_detail(
    session: Session,
    account_id: int,
    direction_id: int,
) -> dict[str, object]:
    direction = load_direction(session, account_id, direction_id)
    active = active_version(session, direction)
    payload = payload_of(direction)
    refs = draft_refs(session, direction.id)
    detail = summary_for(session, direction)
    detail["draft"] = {
        **(cast(dict[str, object], detail.get("draft") or {})),
        "papers": [
            {**serialize_ref(ref), "duplicate_of": duplicate_references(refs).get(ref.id)}
            for ref in refs
        ],
        "conflicts_acknowledged": bool(payload.get("conflicts_acknowledged")),
    }
    if active is not None:
        detail["active_version"] = {
            **serialize_version(active),
            "raw_input": active.raw_input,
            "papers": [serialize_ref(ref) for ref in version_refs(session, active.id)],
        }
    tasks = list(
        session.scalars(
            select(DirectionGenerationTask)
            .where(DirectionGenerationTask.direction_id == direction.id)
            .order_by(DirectionGenerationTask.created_at.desc())
            .limit(5)
        )
    )
    detail["tasks"] = [
        {
            "id": task.id,
            "status": task.status,
            "phase": task.phase,
            "error_code": task.error_code,
            "error_message": task.error_message,
            "input_revision": task.input_revision,
            "result_revision": task.result_revision,
            "created_at": task.created_at,
            "finished_at": task.finished_at,
        }
        for task in tasks
    ]
    return detail


def _verified_unique_refs(session: Session, direction_id: int) -> list[DirectionPaperReference]:
    return unique_references(
        [
            ref
            for ref in verified_refs(session, direction_id)
            if ref.parse_status in {PARSE_RESOLVED, PARSE_USER_ONLY}
        ]
    )


def generate_gate(session: Session, direction: ResearchDirection) -> None:
    payload = payload_of(direction)
    _validate_name(str(payload.get("name") or ""))
    _validate_description(str(payload.get("description") or ""), require_min=True)


def build_version_structured(
    direction: ResearchDirection,
    *,
    fresh_generation: bool,
) -> StructuredDirection:
    payload = payload_of(direction)
    candidate = structured_of(direction)
    if payload.get("structured_source") in {None, "basic"}:
        # Direct confirmation preserves the student's words without inventing
        # methods or keywords. Keep the complete description in raw_input.
        description = str(payload.get("description") or "")[:600]
        return StructuredDirection(
            normalized_name=str(payload.get("name") or ""),
            overview=description,
            matching_summary=description,
            field_basis={
                key: FieldBasis(source="user_description", note="本人填写")
                for key in ("normalized_name", "overview", "matching_summary")
            },
        )
    if not fresh_generation:
        # A stale AI result cannot be published; manual content still can.
        if payload.get("structured_source") == "manual":
            return candidate
        raise DirectionError(
            "stale_candidate", "说明尚未核对或材料已变化，请重新整理或在确认页核对当前说明", 409
        )
    if not candidate.normalized_name:
        candidate = candidate.model_copy(update={"normalized_name": str(payload.get("name") or "")})
    return candidate


def confirm_direction(
    session: Session,
    account_id: int,
    direction_id: int,
    *,
    expected_revision: int,
    acknowledge_conflicts: bool,
) -> tuple[ResearchDirection, ResearchDirectionVersion]:
    settings = _settings()
    # Serialize primary switches per account (PRD 3.8, AC08).
    session.scalars(
        select(MemberAccount.id).where(MemberAccount.id == account_id).with_for_update()
    ).one()
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        raise DirectionError("archived", "已归档方向需先恢复再确认", 409)
    payload = payload_of(direction)
    current_refs = draft_refs(session, direction.id)
    unchanged = payload.get("last_confirmed_hash") == draft_hash(direction, current_refs)
    active = active_version(session, direction)
    if (
        active is not None
        and unchanged
        and expected_revision in {direction.draft_revision, direction.draft_revision - 1}
    ):
        return direction, active
    if expected_revision != direction.draft_revision:
        raise DirectionError("revision_conflict", "草稿已被其他页面修改，请刷新后重试", 409)
    if session.scalar(
        select(func.count(DirectionGenerationTask.id)).where(
            DirectionGenerationTask.direction_id == direction.id,
            DirectionGenerationTask.status.in_(("queued", "running")),
        )
    ):
        raise DirectionError("generating", "说明仍在整理，请等待完成后再确认", 409)
    name = _validate_name(str(payload.get("name") or ""))
    description = _validate_description(str(payload.get("description") or ""), require_min=True)
    refs = _verified_unique_refs(session, direction.id)
    if len(refs) < settings.rd_confirm_min_papers:
        raise DirectionError(
            "papers_not_ready",
            "确认前需核对 "
            f"{settings.rd_confirm_min_papers}～{settings.rd_confirm_max_papers} "
            "篇不重复代表论文",
            422,
        )
    if len(refs) > settings.rd_confirm_max_papers:
        raise DirectionError(
            "too_many_papers",
            f"最终最多保留 {settings.rd_confirm_max_papers} 篇代表论文",
            422,
        )

    if len(current_refs) != len(refs):
        raise DirectionError(
            "unresolved_materials", "请先核对或移除未完成、存在歧义或重复的论文条目", 422
        )
    current_materials_hash = materials_hash(payload, current_refs)
    fresh = (
        direction.generated_revision == direction.draft_revision
        and payload.get("generated_hash") == current_materials_hash
        and direction.draft_status == DRAFT_STATUS_READY
    )
    structured = build_version_structured(direction, fresh_generation=fresh)
    if not structured.normalized_name.strip() or not structured.matching_summary.strip():
        raise DirectionError("description_required", "请核对规范名称和匹配摘要后再确认", 422)
    basic = payload.get("structured_source") in {None, "basic"}
    if not fresh and not basic and payload.get("reviewed_materials_hash") != current_materials_hash:
        raise DirectionError("stale_candidate", "材料已变化，请在确认页核对当前说明后再发布", 409)
    if structured.conflicts and not acknowledge_conflicts:
        raise DirectionError(
            "conflicts_unresolved",
            "方向说明仍有冲突提示，请先处理或明确接受后再确认",
            409,
        )

    relation_type = str(payload.get("relation_type") or RELATION_FOCUS)
    if relation_type not in {RELATION_PRIMARY, RELATION_FOCUS}:
        relation_type = RELATION_FOCUS

    if basic:
        payload["structured"] = structured.model_dump()
        payload["structured_source"] = "basic"
        direction.draft_payload = payload
    source = "basic" if basic else "ai" if fresh else "manual"

    # Demote the previous primary first so the partial unique index never sees
    # two active primaries inside this transaction.
    if relation_type == RELATION_PRIMARY:
        previous = list(
            session.scalars(
                select(ResearchDirection).where(
                    ResearchDirection.owner_account_id == account_id,
                    ResearchDirection.id != direction.id,
                    ResearchDirection.is_active_primary.is_(True),
                )
            )
        )
        for other in previous:
            _publish_relation_only_version(
                session,
                other,
                account_id=account_id,
                relation_type=RELATION_FOCUS,
            )
        session.flush()

    version_no = (
        int(
            session.scalar(
                select(func.max(ResearchDirectionVersion.version_no)).where(
                    ResearchDirectionVersion.direction_id == direction.id
                )
            )
            or 0
        )
        + 1
    )
    version = ResearchDirectionVersion(
        direction_id=direction.id,
        version_no=version_no,
        relation_type=relation_type,
        raw_input={**payload, "name": name, "description": description},
        structured=structured.model_dump(),
        excluded_topics=_str_list(payload.get("excluded_topics")),
        material_snapshot=[serialize_ref(ref) for ref in current_refs],
        source_markers={key: basis.model_dump() for key, basis in structured.field_basis.items()},
        generation_meta={
            "source": source,
            "model": None,
            "prompt_version": settings.rd_prompt_version,
            "materials_hash": current_materials_hash,
            "generated_revision": payload.get("generated_revision"),
            "generated_at": payload.get("generated_at"),
            "relation_only_change": False,
        },
        confirmed_by_account_id=account_id,
        confirmed_at=_now(),
    )
    session.add(version)
    session.flush()
    _copy_refs_to_version(session, current_refs, version)

    payload["last_confirmed_hash"] = draft_hash(direction, current_refs)
    payload["conflicts_acknowledged"] = bool(acknowledge_conflicts)
    direction.draft_payload = payload
    direction.active_version_id = version.id
    direction.is_active_primary = relation_type == RELATION_PRIMARY
    direction.draft_revision += 1
    direction.draft_status = DRAFT_STATUS_DRAFT
    direction.generated_revision = None
    direction.updated_at = _now()
    add_event(
        session,
        direction,
        "confirm",
        actor_account_id=account_id,
        summary={
            "version_no": version_no,
            "relation_type": relation_type,
            "source": source,
            "paper_count": len(refs),
        },
        to_version_no=version_no,
    )
    session.flush()
    return direction, version


def _copy_refs_to_version(
    session: Session,
    refs: list[DirectionPaperReference],
    version: ResearchDirectionVersion,
) -> None:
    for ref in refs:
        session.add(
            DirectionPaperReference(
                direction_id=ref.direction_id,
                draft_revision=None,
                version_id=version.id,
                paper_id=ref.paper_id,
                input_kind=ref.input_kind,
                reference_role=ref.reference_role,
                raw_input=ref.raw_input,
                canonical_doi=ref.canonical_doi,
                canonical_arxiv=ref.canonical_arxiv,
                title=ref.title,
                authors=list(ref.authors or []),
                year=ref.year,
                abstract=ref.abstract,
                url=ref.url,
                material_level=ref.material_level,
                parse_status=ref.parse_status,
                parse_error=ref.parse_error,
                source=ref.source,
                candidates=list(ref.candidates or []),
                private_file_id=ref.private_file_id,
                user_verified_at=ref.user_verified_at,
                dedupe_key=ref.dedupe_key,
                scope_key=version_scope(version.id),
            )
        )


def _publish_relation_only_version(
    session: Session,
    direction: ResearchDirection,
    *,
    account_id: int,
    relation_type: str,
) -> ResearchDirectionVersion | None:
    previous = active_version(session, direction)
    if previous is None:
        direction.is_active_primary = False
        return None
    version_no = (
        int(
            session.scalar(
                select(func.max(ResearchDirectionVersion.version_no)).where(
                    ResearchDirectionVersion.direction_id == direction.id
                )
            )
            or 0
        )
        + 1
    )
    version = ResearchDirectionVersion(
        direction_id=direction.id,
        version_no=version_no,
        relation_type=relation_type,
        raw_input=previous.raw_input,
        structured=previous.structured,
        excluded_topics=list(previous.excluded_topics or []),
        material_snapshot=previous.material_snapshot,
        source_markers=previous.source_markers,
        generation_meta={
            **dict(previous.generation_meta or {}),
            "relation_only_change": True,
        },
        confirmed_by_account_id=account_id,
        confirmed_at=_now(),
    )
    session.add(version)
    session.flush()
    _copy_refs_to_version(session, version_refs(session, previous.id), version)
    payload = payload_of(direction)
    refs = draft_refs(session, direction.id)
    if payload.get("last_confirmed_hash") == draft_hash(direction, refs):
        payload["relation_type"] = relation_type
        direction.draft_payload = payload
        payload["last_confirmed_hash"] = draft_hash(direction, refs)
        payload["reviewed_materials_hash"] = materials_hash(payload, refs)
        direction.draft_payload = dict(payload)
        direction.draft_revision += 1
        direction.generated_revision = None
    direction.active_version_id = version.id
    direction.is_active_primary = relation_type == RELATION_PRIMARY
    direction.updated_at = _now()
    add_event(
        session,
        direction,
        "relation_change",
        actor_account_id=account_id,
        summary={
            "relation_type": relation_type,
            "relation_only_change": True,
            "version_no": version_no,
        },
        from_version_no=previous.version_no,
        to_version_no=version_no,
    )
    return version


def archive_direction(session: Session, account_id: int, direction_id: int) -> ResearchDirection:
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        return direction
    direction.archived_at = _now()
    direction.draft_revision += 1
    direction.generated_revision = None
    direction.is_active_primary = False
    direction.updated_at = _now()
    add_event(session, direction, "archive", actor_account_id=account_id)
    session.flush()
    return direction


def restore_direction(session: Session, account_id: int, direction_id: int) -> ResearchDirection:
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is None:
        return direction
    direction.archived_at = None
    direction.draft_revision += 1
    # Restoring never re-activates the old version: the owner confirms again.
    direction.active_version_id = None
    direction.is_active_primary = False
    direction.draft_status = DRAFT_STATUS_DRAFT
    direction.generated_revision = None
    direction.updated_at = _now()
    add_event(session, direction, "restore", actor_account_id=account_id)
    session.flush()
    return direction


def history(session: Session, account_id: int, direction_id: int) -> dict[str, object]:
    direction = load_direction(session, account_id, direction_id)
    versions = list(
        session.scalars(
            select(ResearchDirectionVersion)
            .where(ResearchDirectionVersion.direction_id == direction.id)
            .order_by(ResearchDirectionVersion.version_no.desc())
        )
    )
    events = list(
        session.scalars(
            select(DirectionRevisionEvent)
            .where(DirectionRevisionEvent.direction_id == direction.id)
            .order_by(DirectionRevisionEvent.created_at.desc(), DirectionRevisionEvent.id.desc())
            .limit(100)
        )
    )
    return {
        "direction_id": direction.id,
        "versions": [
            {
                **serialize_version(version),
                "papers": [serialize_ref(ref) for ref in version_refs(session, version.id)],
            }
            for version in versions
        ],
        "events": [
            {
                "id": event.id,
                "action": event.action,
                "summary": event.summary,
                "from_version_no": event.from_version_no,
                "to_version_no": event.to_version_no,
                "created_at": event.created_at,
            }
            for event in events
        ],
    }


def account_profile(session: Session, account_id: int) -> dict[str, object]:
    directions = list(
        session.scalars(
            select(ResearchDirection)
            .where(
                ResearchDirection.owner_account_id == account_id,
                ResearchDirection.archived_at.is_(None),
                ResearchDirection.active_version_id.is_not(None),
            )
            .order_by(
                ResearchDirection.is_active_primary.desc(),
                ResearchDirection.updated_at.desc(),
            )
        )
    )
    items: list[dict[str, object]] = []
    for direction in directions:
        version = active_version(session, direction)
        if version is None:
            continue
        items.append(
            {
                "direction_id": direction.id,
                "version_id": version.id,
                "version_no": version.version_no,
                "relation_type": version.relation_type,
                "structured": version.structured,
                "excluded_topics": list(version.excluded_topics or []),
                "confirmed_at": version.confirmed_at,
                "papers": [serialize_ref(ref) for ref in version_refs(session, version.id)],
            }
        )
    return {
        "has_confirmed_directions": bool(items),
        "primary_direction_id": next(
            (item["direction_id"] for item in items if item["relation_type"] == RELATION_PRIMARY),
            None,
        ),
        "directions": items,
    }


def has_active_direction(session: Session, account_id: int) -> bool:
    return (
        session.scalar(
            select(func.count())
            .select_from(ResearchDirection)
            .where(
                ResearchDirection.owner_account_id == account_id,
                ResearchDirection.archived_at.is_(None),
                ResearchDirection.active_version_id.is_not(None),
            )
        )
        or 0
    ) > 0


def legacy_write_blocked(session: Session, open_id: str) -> bool:
    if not _settings().directions_available:
        return False
    account = session.scalar(select(MemberAccount).where(MemberAccount.open_id == open_id))
    if account is None:
        return False
    return has_active_direction(session, account.id)


def confirmed_direction_contexts(
    session: Session, account_id: int, *, limit: int | None = None
) -> list[dict[str, object]]:
    settings = _settings()
    cap = limit or settings.rd_context_max_directions
    rows = list(
        session.scalars(
            select(ResearchDirection)
            .where(
                ResearchDirection.owner_account_id == account_id,
                ResearchDirection.archived_at.is_(None),
                ResearchDirection.active_version_id.is_not(None),
            )
            .order_by(
                ResearchDirection.is_active_primary.desc(),
                ResearchDirection.updated_at.desc(),
            )
            .limit(cap)
        )
    )
    contexts: list[dict[str, object]] = []
    for direction in rows:
        version = active_version(session, direction)
        if version is None:
            continue
        structured = version.structured if isinstance(version.structured, dict) else {}
        keywords_zh = _str_list(structured.get("keywords_zh"))
        keywords_en = _str_list(structured.get("keywords_en"))
        keywords: list[str] = []
        for value in keywords_zh + keywords_en:
            text = _clean_text(value, 80)
            if text and text not in keywords:
                keywords.append(text)
        raw_aliases = structured.get("term_aliases")
        term_aliases: dict[str, list[str]] = {}
        if isinstance(raw_aliases, dict):
            for k, vals in raw_aliases.items():
                key_text = _clean_text(k, 80)
                if not key_text:
                    continue
                cleaned_vals = [
                    _clean_text(v, 80)
                    for v in (vals if isinstance(vals, list) else [vals])
                    if _clean_text(v, 80)
                ][:4]
                if cleaned_vals:
                    term_aliases[key_text] = cleaned_vals
        # If no explicit term_aliases were persisted yet and keywords_zh/keywords_en are
        # 1-to-1 aligned (same length), pair them deterministically as initial aliases.
        if not term_aliases and keywords_zh and len(keywords_zh) == len(keywords_en):
            for zh, en in zip(keywords_zh, keywords_en, strict=False):
                zh_clean = _clean_text(zh, 80)
                en_clean = _clean_text(en, 80)
                if zh_clean and en_clean:
                    term_aliases[zh_clean] = [en_clean]
        papers = version_refs(session, version.id)
        contexts.append(
            {
                "direction_id": direction.id,
                "version_id": version.id,
                "version_no": version.version_no,
                "relation_type": version.relation_type,
                "name": _clean_text(
                    structured.get("normalized_name") or payload_of(direction).get("name"), 120
                ),
                "overview": _clean_text(structured.get("overview"), 400),
                "core_questions": [
                    _clean_text(item, 120)
                    for item in _str_list(structured.get("core_questions"))[:3]
                ],
                "methods": [
                    _clean_text(item, 80) for item in _str_list(structured.get("methods"))[:4]
                ],
                "tasks": [_clean_text(item, 80) for item in _str_list(structured.get("tasks"))[:4]],
                "keywords": keywords[: settings.rd_context_max_keywords],
                "term_aliases": term_aliases,
                "boundaries": _clean_text(structured.get("boundaries"), 200),
                "matching_summary": _clean_text(structured.get("matching_summary"), 300),
                "excluded_topics": [
                    _clean_text(item, 80) for item in _str_list(version.excluded_topics)[:10]
                ],
                "seed_titles": [
                    _clean_text(ref.title, 200) for ref in papers if (ref.title or "").strip()
                ][:3],
            }
        )
    return contexts


def account_for_open_id(session: Session, open_id: str) -> MemberAccount | None:
    return session.scalar(select(MemberAccount).where(MemberAccount.open_id == open_id))


def direction_contexts_for_open_id(
    session: Session, open_id: str, *, limit: int | None = None
) -> list[dict[str, object]]:
    account = account_for_open_id(session, open_id)
    if account is None:
        return []
    return confirmed_direction_contexts(session, account.id, limit=limit)


def seed_paper_ids_by_open_id(
    session: Session, open_ids: set[str], paper_ids: list[int]
) -> dict[str, set[int]]:
    if not open_ids or not paper_ids:
        return {}
    rows = session.execute(
        select(MemberAccount.open_id, DirectionPaperReference)
        .join(ResearchDirection, ResearchDirection.owner_account_id == MemberAccount.id)
        .join(
            DirectionPaperReference,
            DirectionPaperReference.direction_id == ResearchDirection.id,
        )
        .where(
            MemberAccount.open_id.in_(open_ids),
            ResearchDirection.archived_at.is_(None),
            DirectionPaperReference.version_id == ResearchDirection.active_version_id,
            ResearchDirection.active_version_id.is_not(None),
            DirectionPaperReference.user_verified_at.is_not(None),
        )
    ).all()
    seeds: dict[str, set[int]] = {}
    candidates = list(session.scalars(select(Paper).where(Paper.id.in_(paper_ids))))
    for open_id, ref in rows:
        keys = reference_keys(ref)
        for paper in candidates:
            if keys & paper_keys(paper):
                seeds.setdefault(str(open_id), set()).add(paper.id)
    return seeds


def resolve_paper(session: Session, paper_id: int) -> Paper | None:
    return session.get(Paper, paper_id)
