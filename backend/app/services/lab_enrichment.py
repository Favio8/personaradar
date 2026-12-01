"""AI metadata, summary and tags for shared lab materials."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models_lab_directions import (
    AI_FAILED,
    AI_PENDING,
    AI_RUNNING,
    AI_SKIPPED,
    PROCESSING_READY,
    LabDirectionMaterial,
)
from app.schemas.lab_directions import LabMaterialAiResult
from app.services.lab_materials import apply_ai_result, mark_ai_failed

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You organize a research group's shared academic materials. "
    "Use ONLY the supplied title, abstract/excerpt, authors, year and URL. "
    "Never invent experiments, datasets, results, venues or citations. "
    "Produce a concise Chinese summary (at most 120 Chinese characters), "
    "3 to 5 short Chinese tags, and fill only the metadata that is missing when "
    "you are confident from the supplied text. "
    "Also classify the material kind as one of paper, blog, news, report, other; "
    "return null when the supplied evidence is not enough. "
    "Return JSON only with keys: summary_zh, tags (array of 3-5 strings), kind, "
    "title, authors (array), year (integer or null), doi. "
    "If the material is too thin to summarize, still return a factual one-line "
    "description without speculation."
)


def _now() -> datetime:
    return datetime.now(UTC)


def _context(material: LabDirectionMaterial) -> dict[str, object]:
    body = material.abstract or material.excerpt or ""
    return {
        "kind": material.kind,
        "title": material.title,
        "authors": list(material.authors or []),
        "year": material.year,
        "doi": material.doi,
        "url": material.url,
        "text": body[:6000],
    }


def run_enrichment(session: Session, material_id: int) -> dict[str, object]:
    material = session.get(LabDirectionMaterial, material_id)
    if material is None or material.removed_at is not None:
        return {"ok": False, "reason": "not_found"}
    if material.processing_status != PROCESSING_READY:
        return {"ok": False, "reason": "not_ready"}
    # A worker lost after setting "running" can be redelivered by Celery;
    # allow it to retry instead of leaving the row stuck forever.
    if material.ai_status not in {AI_PENDING, AI_FAILED, AI_RUNNING}:
        return {"ok": False, "reason": "not_pending"}

    settings = get_settings()
    material.ai_status = AI_RUNNING
    material.ai_meta = {
        **(material.ai_meta or {}),
        "prompt_version": settings.lab_prompt_version,
        "started_at": _now().isoformat(),
    }
    material.updated_at = _now()
    session.commit()
    session.refresh(material)
    if material.removed_at is not None or material.processing_status != PROCESSING_READY:
        return {"ok": False, "reason": "not_ready"}

    started = time.monotonic()
    try:
        from app.services.llm_service import LlmConfigurationError, LlmService

        try:
            service = LlmService()
        except LlmConfigurationError:
            mark_ai_failed(
                session,
                material,
                "AI 摘要服务未配置，可稍后重试或手动填写摘要",
                skipped=True,
            )
            session.commit()
            return {"ok": False, "reason": "model_not_configured"}

        raw = service.analyze_lab_material(_context(material))
        parsed = LabMaterialAiResult.model_validate(raw)
    except ValidationError as exc:
        mark_ai_failed(session, material, f"模型输出格式不正确：{exc.error_count()} 项")
        session.commit()
        return {"ok": False, "reason": "invalid_output"}
    except Exception as exc:  # noqa: BLE001 - AI failure never blocks the material
        logger.warning("Lab material enrichment failed id=%s", material_id, exc_info=True)
        mark_ai_failed(session, material, f"AI 摘要失败：{str(exc)[:200]}")
        session.commit()
        return {"ok": False, "reason": "model_error"}

    apply_ai_result(
        session,
        material,
        parsed.summary_zh,
        parsed.tags,
        kind=parsed.kind,
        title=parsed.title,
        authors=parsed.authors,
        year=parsed.year,
        doi=parsed.doi,
    )
    duration_ms = int((time.monotonic() - started) * 1000)
    material.ai_meta = {
        **(material.ai_meta or {}),
        "model": service.model_in_use(),
        "prompt_version": settings.lab_prompt_version,
        "duration_ms": duration_ms,
        "finished_at": _now().isoformat(),
    }
    material.updated_at = _now()
    session.commit()
    return {"ok": True, "material_id": material.id, "ai_status": material.ai_status}


def mark_skipped(session: Session, material: LabDirectionMaterial, reason: str) -> None:
    material.ai_status = AI_SKIPPED
    material.ai_meta = {**(material.ai_meta or {}), "skipped_reason": reason}
    session.flush()
