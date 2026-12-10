"""Async AI normalization for research directions (PRD 2.5, 3.4, 3.10)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import MemberAccount
from app.db.models_research_directions import (
    DRAFT_STATUS_DRAFT,
    DRAFT_STATUS_FAILED,
    DRAFT_STATUS_GENERATING,
    DRAFT_STATUS_READY,
    TASK_EXPIRED,
    TASK_FAILED,
    TASK_QUEUED,
    TASK_RUNNING,
    TASK_SUCCEEDED,
    DirectionGenerationTask,
    ResearchDirection,
)
from app.schemas.research_directions import StructuredDirection
from app.services.research_directions import (
    STRUCTURED_FIELDS,
    DirectionError,
    add_event,
    draft_refs,
    generate_gate,
    lock_direction,
    materials_hash,
    payload_of,
)

PROMPT_VERSION = "rd-v1"
SYSTEM_PROMPT = (
    "You normalize a student's research interest into a structured direction description. "
    "Use ONLY the supplied student text and the supplied paper titles/abstracts. "
    "Background papers describe interests, never claim the user authored them. "
    "Never invent papers, DOIs, authors, methods, results, or claims not supported by the "
    "material. If the material does not support a field, return an empty string/list and add a "
    "specific item to pending_items. representative_papers may only cite the supplied ref_id "
    "values. If the student's description and the papers point to different topics, list the "
    "conflict in conflicts instead of silently choosing one. Keep matching_summary concise "
    "(about 100-220 Chinese characters) and write it strictly as reusable domain matching "
    "criteria (research problems, methods, and scope) without mentioning '学生描述', '学生需求', "
    "'三篇论文', '所给论文', or listing seed paper titles. Return JSON only with keys: "
    "normalized_name, normalized_name_en, overview, core_questions (array), methods (array), "
    "tasks (array), "
    "research_objects (array), keywords_zh (array), keywords_en (array), "
    "term_aliases (object mapping each Chinese term in keywords_zh to 1-3 concise English "
    "academic equivalents), boundaries, "
    "representative_papers (array of {ref_id, title}), matching_summary, pending_items (array), "
    "conflicts (array), field_basis (object mapping field -> {source, ref_ids, note}). "
    "field_basis keys must be exact JSON property names such as keywords_zh, methods, "
    "or matching_summary, NEVER individual keywords such as 低功耗. For example: "
    '"field_basis": {"keywords_zh": {"source": "user_description", '
    '"ref_ids": [], "note": "学生描述"}}. '
    "Allowed source values: user_description, paper_metadata, paper_abstract, "
    "fulltext_excerpt, user_edit, insufficient."
)
ALLOWED_FIELDS = set(STRUCTURED_FIELDS) - {"field_basis"}


def _settings() -> Settings:
    return get_settings()


def _day_start() -> datetime:
    # Beijing day boundary; the feature stores UTC timestamps.
    now = datetime.now(UTC)
    from zoneinfo import ZoneInfo

    local = now.astimezone(ZoneInfo(_settings().schedule_timezone))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(UTC)


def generation_context(session: Session, direction: ResearchDirection) -> dict[str, Any]:
    payload = payload_of(direction)
    refs = draft_refs(session, direction.id)
    papers: list[dict[str, object]] = []
    for ref in refs:
        if ref.user_verified_at is None:
            continue
        papers.append(
            {
                "ref_id": ref.id,
                "reference_role": ref.reference_role,
                "title": ref.title or "",
                "abstract": (ref.abstract or "")[:4000],
                "doi": ref.canonical_doi or "",
                "arxiv": ref.canonical_arxiv or "",
                "material_level": ref.material_level,
            }
        )
    return {
        "student": {
            "name": payload.get("name") or "",
            "description": payload.get("description") or "",
            "excluded_topics": payload.get("excluded_topics") or [],
        },
        "papers": papers,
    }


def _input_hash(session: Session, direction: ResearchDirection) -> str:
    payload = payload_of(direction)
    return materials_hash(payload, draft_refs(session, direction.id))


def create_task(
    session: Session,
    account_id: int,
    direction_id: int,
    *,
    expected_revision: int,
) -> tuple[DirectionGenerationTask, bool]:
    settings = _settings()
    session.scalars(
        select(MemberAccount.id).where(MemberAccount.id == account_id).with_for_update()
    ).one()
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        raise DirectionError("archived", "已归档方向需先恢复再生成", 409)
    if expected_revision != direction.draft_revision:
        raise DirectionError("revision_conflict", "草稿已被其他页面修改，请刷新后重试", 409)
    generate_gate(session, direction)
    input_hash = _input_hash(session, direction)

    in_flight = list(
        session.scalars(
            select(DirectionGenerationTask).where(
                DirectionGenerationTask.owner_account_id == account_id,
                DirectionGenerationTask.status.in_((TASK_QUEUED, TASK_RUNNING)),
            )
        )
    )
    for task in in_flight:
        if task.direction_id == direction.id and task.input_hash == input_hash:
            return task, False
    if in_flight:
        raise DirectionError("generation_busy", "已有方向说明正在生成，请等待完成后再试", 409)

    used_today = int(
        session.scalar(
            select(func.count())
            .select_from(DirectionGenerationTask)
            .where(
                DirectionGenerationTask.owner_account_id == account_id,
                DirectionGenerationTask.created_at >= _day_start(),
            )
        )
        or 0
    )
    if used_today >= settings.rd_daily_generation_limit:
        raise DirectionError(
            "daily_limit",
            f"今日生成次数已达上限（{settings.rd_daily_generation_limit} 次）",
            429,
        )

    task = DirectionGenerationTask(
        direction_id=direction.id,
        owner_account_id=account_id,
        input_revision=direction.draft_revision,
        input_hash=input_hash,
        status=TASK_QUEUED,
        phase="queued",
        model=(
            settings.minicpm_text_model
            if settings.llm_provider == "ollama"
            else settings.openai_model
        )
        or None,
        prompt_version=settings.rd_prompt_version,
    )
    session.add(task)
    payload = payload_of(direction)
    payload["generation_error"] = None
    payload["reviewed_materials_hash"] = None
    direction.draft_payload = payload
    direction.draft_status = DRAFT_STATUS_GENERATING
    add_event(
        session,
        direction,
        "generate",
        actor_account_id=account_id,
        summary={"task_id": task.id, "input_revision": direction.draft_revision},
    )
    session.flush()
    return task, True


def mark_enqueue_failed(session: Session, task: DirectionGenerationTask, message: str) -> None:
    task.status = TASK_FAILED
    task.phase = "enqueue_failed"
    task.error_code = "enqueue_failed"
    task.error_message = message[:500]
    task.finished_at = datetime.now(UTC)
    direction = session.get(ResearchDirection, task.direction_id)
    if direction is not None and direction.draft_revision == task.input_revision:
        direction.draft_status = DRAFT_STATUS_FAILED
    session.flush()


def _validate_model_output(
    session: Session,
    direction: ResearchDirection,
    result: dict[str, Any],
) -> StructuredDirection:
    structured = StructuredDirection.model_validate(result)
    known = {
        ref.id for ref in draft_refs(session, direction.id) if ref.user_verified_at is not None
    }
    citations = []
    for citation in structured.representative_papers:
        if citation.ref_id in known:
            citations.append(citation)
        else:
            raise ValueError(f"model cited unknown ref_id {citation.ref_id}")
    structured = structured.model_copy(update={"representative_papers": citations})
    for key, basis in structured.field_basis.items():
        if key not in ALLOWED_FIELDS:
            raise ValueError(f"model referenced unknown field {key}")
        if any(ref_id not in known for ref_id in basis.ref_ids):
            raise ValueError("model field_basis cited unknown ref_id")
    if len(structured.keywords_zh) > 12 or len(structured.keywords_en) > 12:
        raise ValueError("too many keywords")
    from app.services.recommendation_text import sanitize_direction_focus
    from app.services.text_grounding import is_valid_english_alias

    seed_titles = [
        ref.title
        for ref in draft_refs(session, direction.id)
        if ref.user_verified_at is not None and ref.title
    ]
    cleaned_summary = sanitize_direction_focus(
        structured.matching_summary, seed_titles=seed_titles, max_chars=260
    )
    if not cleaned_summary and structured.overview:
        cleaned_summary = sanitize_direction_focus(
            structured.overview, seed_titles=seed_titles, max_chars=260
        )
    cleaned_aliases: dict[str, list[str]] = {}
    for zh_term, en_list in structured.term_aliases.items():
        clean_zh = zh_term.strip()[:80]
        if not clean_zh:
            continue
        valid_en = [
            v.strip()[:64]
            for v in en_list
            if isinstance(v, str) and is_valid_english_alias(v, source_cjk_term=clean_zh)
        ][:3]
        if valid_en:
            cleaned_aliases[clean_zh] = list(dict.fromkeys(valid_en))
    if (
        not cleaned_aliases
        and structured.keywords_zh
        and len(structured.keywords_zh) == len(structured.keywords_en)
    ):
        for zh, en in zip(structured.keywords_zh, structured.keywords_en, strict=False):
            if is_valid_english_alias(en, source_cjk_term=zh):
                cleaned_aliases[zh] = [en]
    updates: dict[str, Any] = {"term_aliases": cleaned_aliases}
    if cleaned_summary:
        updates["matching_summary"] = cleaned_summary
    structured = structured.model_copy(update=updates)
    return structured


def _finish_ok(
    session: Session,
    task: DirectionGenerationTask,
    direction: ResearchDirection,
    structured: StructuredDirection,
) -> None:
    settings = _settings()
    direction.draft_revision += 1
    payload = payload_of(direction)
    payload["structured"] = structured.model_dump()
    payload["structured_source"] = "ai"
    payload["generated_revision"] = direction.draft_revision
    payload["generated_hash"] = task.input_hash
    payload["generated_at"] = datetime.now(UTC).isoformat()
    payload["generation_error"] = None
    direction.draft_payload = payload
    direction.draft_status = DRAFT_STATUS_READY
    direction.generated_revision = direction.draft_revision
    direction.updated_at = datetime.now(UTC)
    task.status = TASK_SUCCEEDED
    task.phase = "done"
    task.error_code = None
    task.error_message = None
    task.result = {"structured": structured.model_dump()}
    task.result_revision = direction.draft_revision
    task.model = (
        settings.minicpm_text_model if settings.llm_provider == "ollama" else settings.openai_model
    ) or task.model
    task.finished_at = datetime.now(UTC)
    add_event(
        session,
        direction,
        "generate_success",
        actor_account_id=task.owner_account_id,
        summary={"task_id": task.id, "revision": direction.draft_revision},
    )
    session.flush()


def _finish_failed(
    session: Session,
    task: DirectionGenerationTask,
    *,
    code: str,
    message: str,
) -> None:
    task.status = TASK_FAILED
    task.phase = code[:30]
    task.error_code = code
    task.error_message = message[:1000]
    task.finished_at = datetime.now(UTC)
    direction = session.get(ResearchDirection, task.direction_id)
    if direction is not None and direction.draft_revision == task.input_revision:
        payload = payload_of(direction)
        payload["generation_error"] = message[:500]
        direction.draft_payload = payload
        direction.draft_status = DRAFT_STATUS_FAILED
        add_event(
            session,
            direction,
            "generate_failed",
            actor_account_id=task.owner_account_id,
            summary={"task_id": task.id, "error_code": code},
        )
    session.flush()


def run_generation(
    session: Session,
    task_id: str,
    *,
    llm: Any | None = None,
    settings: Settings | None = None,
) -> dict[str, object]:
    settings = settings or _settings()
    task = session.scalar(
        select(DirectionGenerationTask)
        .where(DirectionGenerationTask.id == task_id)
        .with_for_update()
    )
    if task is None:
        return {"ok": False, "error": "task_not_found"}
    if task.status != TASK_QUEUED:
        return {"ok": False, "error": "already_finished", "status": task.status}
    task.status = TASK_RUNNING
    task.phase = "generating"
    task.attempt += 1
    claimed_attempt = task.attempt
    task.started_at = datetime.now(UTC)
    session.flush()

    direction = session.get(ResearchDirection, task.direction_id)
    if direction is None or direction.archived_at is not None:
        _finish_failed(session, task, code="direction_unavailable", message="方向已归档或不存在")
        return {"ok": False, "error": "direction_unavailable"}
    if (
        direction.draft_revision != task.input_revision
        or _input_hash(session, direction) != task.input_hash
    ):
        task.status = TASK_EXPIRED
        task.phase = "expired"
        task.error_code = "stale_input"
        task.error_message = "材料已更新，这份结果对应旧材料"
        task.finished_at = datetime.now(UTC)
        direction.draft_status = DRAFT_STATUS_DRAFT
        session.flush()
        return {"ok": False, "error": "stale_input"}

    if llm is None:
        from app.services.llm_service import LlmConfigurationError, LlmService

        try:
            llm = LlmService(settings)
        except LlmConfigurationError as exc:
            _finish_failed(session, task, code="model_unavailable", message=str(exc))
            return {"ok": False, "error": "model_unavailable"}

    context = generation_context(session, direction)
    # Commit before the model call so a slow model never pins a DB connection.
    session.commit()
    last_error: Exception | None = None
    structured: StructuredDirection | None = None
    for attempt in range(2):
        try:
            raw = llm.generate_direction_description(context)
            candidate = (
                raw
                if isinstance(raw, StructuredDirection)
                else StructuredDirection.model_validate(raw)
            )
            # Publish only after every contract/provenance check succeeds. A
            # parsed but invalid candidate must not survive two failed retries.
            structured = _validate_model_output(session, direction, candidate.model_dump())
            missing_alias_terms = [
                kw
                for kw in structured.keywords_zh
                if kw not in structured.term_aliases
            ]
            if missing_alias_terms and hasattr(llm, "translate_direction_terms"):
                try:
                    extra_aliases = llm.translate_direction_terms(
                        missing_alias_terms,
                        direction_name=structured.normalized_name,
                        direction_overview=structured.overview,
                    )
                    if extra_aliases:
                        merged = {**structured.term_aliases, **extra_aliases}
                        structured = structured.model_copy(update={"term_aliases": merged})
                except Exception:  # noqa: BLE001 - best-effort bilingual enrichment
                    pass
            break
        except Exception as exc:  # noqa: BLE001 - one automatic repair retry
            last_error = exc
            if attempt == 0:
                # Structure failure: repair once with the same material (PRD 3.4).
                context = {
                    **context,
                    "repair": (
                        f"Previous output failed validation: {str(exc)[:300]}. "
                        "Return the required JSON only. field_basis keys must be exact "
                        "JSON field names, not keywords; cite only supplied ref_id values."
                    ),
                }
    # Lock and re-read the task before any terminal write. A timed-out worker
    # must never overwrite the timeout or the replacement worker's candidate.
    session.expire_all()
    task = session.scalar(
        select(DirectionGenerationTask)
        .where(DirectionGenerationTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None or task.status != TASK_RUNNING or task.attempt != claimed_attempt:
        return {"ok": False, "error": "stale_worker"}
    refreshed = session.scalar(
        select(ResearchDirection)
        .where(ResearchDirection.id == task.direction_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        refreshed is None
        or refreshed.archived_at is not None
        or refreshed.draft_revision != task.input_revision
        or _input_hash(session, refreshed) != task.input_hash
    ):
        task.status = TASK_EXPIRED
        task.phase = "expired"
        task.error_code = "stale_input"
        task.error_message = "材料已更新，这份结果对应旧材料"
        task.finished_at = datetime.now(UTC)
        if (
            refreshed is not None
            and refreshed.draft_revision == task.input_revision
            and refreshed.draft_status == DRAFT_STATUS_GENERATING
        ):
            refreshed.draft_status = DRAFT_STATUS_DRAFT
        session.flush()
        return {"ok": False, "error": "stale_input"}

    if structured is None:
        _finish_failed(
            session,
            task,
            code="invalid_output",
            message="模型暂时无法生成合格说明，请重试或手工填写。"
            + (f"（{type(last_error).__name__}）" if last_error else ""),
        )
        return {"ok": False, "error": "invalid_output"}
    _finish_ok(session, task, refreshed, structured)
    return {"ok": True, "task_id": task.id, "revision": task.result_revision}


def expire_stale_tasks(session: Session, *, older_than: timedelta | None = None) -> int:
    if older_than is None:
        older_than = timedelta(seconds=_settings().rd_generation_timeout_seconds)
    cutoff = datetime.now(UTC) - older_than
    tasks = list(
        session.scalars(
            select(DirectionGenerationTask)
            .where(
                DirectionGenerationTask.status.in_((TASK_QUEUED, TASK_RUNNING)),
                func.coalesce(
                    DirectionGenerationTask.started_at, DirectionGenerationTask.created_at
                )
                < cutoff,
            )
            .with_for_update(skip_locked=True)
        )
    )
    for task in tasks:
        _finish_failed(session, task, code="timeout", message="生成超时，请重试")
    return len(tasks)


def task_payload(session: Session, account_id: int, task_id: str) -> dict[str, object]:
    task = session.get(DirectionGenerationTask, task_id)
    if task is None or task.owner_account_id != account_id:
        raise DirectionError("not_found", "生成任务不存在", 404)
    return {
        "task_id": task.id,
        "direction_id": task.direction_id,
        "status": task.status,
        "phase": task.phase,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "input_revision": task.input_revision,
        "result_revision": task.result_revision,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
    }
