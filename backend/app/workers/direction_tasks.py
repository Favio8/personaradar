"""Celery tasks for research directions (PRD 3.10)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.session import SessionLocal
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="research_radar.resolve_direction_paper", acks_late=True)
def resolve_direction_paper(ref_id: int) -> dict[str, object]:
    from app.db.models_research_directions import DirectionPaperReference, ResearchDirection
    from app.services.direction_papers import resolve_reference_entry

    with SessionLocal() as session:
        ref = session.get(DirectionPaperReference, ref_id)
        if ref is None or ref.version_id is not None:
            return {"ok": False, "reason": "not_found"}
        fingerprint = (ref.raw_input, ref.updated_at)
        # Parse a detached copy. A slow resolver cannot overwrite an input that
        # the member edited, removed or archived while the network was running.
        candidate = DirectionPaperReference(
            **{
                column.key: getattr(ref, column.key)
                for column in DirectionPaperReference.__table__.columns
            }
        )
        resolve_reference_entry(session, candidate)
        session.expire_all()
        ref = session.scalar(
            select(DirectionPaperReference)
            .where(DirectionPaperReference.id == ref_id)
            .with_for_update()
        )
        if ref is None or (ref.raw_input, ref.updated_at) != fingerprint:
            return {"ok": False, "reason": "stale_input"}
        direction = session.get(ResearchDirection, ref.direction_id)
        if direction is None or direction.archived_at is not None:
            return {"ok": False, "reason": "archived"}
        for column in (
            "paper_id",
            "title",
            "authors",
            "year",
            "abstract",
            "url",
            "canonical_doi",
            "canonical_arxiv",
            "material_level",
            "parse_status",
            "parse_error",
            "source",
            "candidates",
            "updated_at",
        ):
            setattr(ref, column, getattr(candidate, column))
        session.commit()
        return {
            "ok": True,
            "ref_id": ref.id,
            "parse_status": ref.parse_status,
            "material_level": ref.material_level,
        }


@celery_app.task(name="research_radar.generate_direction", acks_late=True)
def generate_direction(task_id: str) -> dict[str, object]:
    from app.services.direction_generation import run_generation

    with SessionLocal() as session:
        result = run_generation(session, task_id)
        session.commit()
        return result


@celery_app.task(name="research_radar.expire_direction_tasks")
def expire_direction_tasks() -> dict[str, int]:
    from app.services.direction_generation import expire_stale_tasks

    with SessionLocal() as session:
        count = expire_stale_tasks(session)
        from app.core.config import get_settings
        from app.db.models_research_directions import DirectionPaperReference

        pending = list(
            session.scalars(
                select(DirectionPaperReference)
                .where(
                    DirectionPaperReference.version_id.is_(None),
                    DirectionPaperReference.parse_status == "pending",
                    DirectionPaperReference.updated_at
                    < datetime.now(UTC)
                    - timedelta(seconds=get_settings().rd_generation_timeout_seconds),
                )
                .with_for_update(skip_locked=True)
            )
        )
        for ref in pending:
            ref.parse_status = "failed"
            ref.parse_error = "解析等待超时，请重试或补充标题与摘要"
            ref.updated_at = datetime.now(UTC)
        session.commit()
    return {"expired": count}


@celery_app.task(name="research_radar.cleanup_direction_files")
def cleanup_direction_files() -> dict[str, int]:
    from app.services.direction_files import cleanup_expired

    with SessionLocal() as session:
        count = cleanup_expired(session)
        session.commit()
    return {"deleted": count}


def enqueue_resolve_paper(ref_id: int) -> str | None:
    try:
        return str(resolve_direction_paper.delay(ref_id).id)
    except Exception:
        logger.warning("Failed to enqueue direction paper resolution ref=%s", ref_id, exc_info=True)
        return None


def enqueue_direction_generation(task_id: str) -> str | None:
    try:
        return str(generate_direction.delay(task_id).id)
    except Exception:
        logger.warning("Failed to enqueue direction generation task=%s", task_id, exc_info=True)
        return None
