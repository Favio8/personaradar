"""Celery tasks for lab directions and shared materials."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

from app.db.session import SessionLocal
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="research_radar.process_lab_material", acks_late=True)
def process_lab_material(material_id: int) -> dict[str, object]:
    from app.db.models_lab_directions import AI_PENDING, PROCESSING_READY, LabDirectionMaterial
    from app.services.lab_ingestion import process_material

    with SessionLocal() as session:
        result = process_material(session, material_id)
        session.commit()
        material = session.get(LabDirectionMaterial, material_id)
        if (
            material is not None
            and material.removed_at is None
            and material.processing_status == PROCESSING_READY
            and material.ai_status == AI_PENDING
        ):
            enqueue_lab_enrichment(material.id)
        return result


@celery_app.task(name="research_radar.enrich_lab_material", acks_late=True)
def enrich_lab_material(material_id: int) -> dict[str, object]:
    from app.services.lab_enrichment import run_enrichment

    with SessionLocal() as session:
        return run_enrichment(session, material_id)


@celery_app.task(name="research_radar.cleanup_lab_materials")
def cleanup_lab_materials() -> dict[str, int]:
    from app.services.lab_materials import cleanup_removed_files

    with SessionLocal() as session:
        count = cleanup_removed_files(session)
        session.commit()
    return {"deleted": count}


@celery_app.task(name="research_radar.expire_lab_materials")
def expire_lab_materials() -> dict[str, int]:
    from app.services.lab_materials import expire_stale_materials

    with SessionLocal() as session:
        result = expire_stale_materials(session)
        session.commit()
    return result


def enqueue_lab_material(material_id: int) -> str | None:
    try:
        return str(process_lab_material.delay(material_id).id)
    except Exception:
        logger.warning("Failed to enqueue lab material id=%s", material_id, exc_info=True)
        return None


def enqueue_lab_enrichment(material_id: int) -> str | None:
    try:
        return str(enrich_lab_material.delay(material_id).id)
    except Exception:
        logger.warning("Failed to enqueue lab enrichment id=%s", material_id, exc_info=True)
        return None


@celery_app.task(name="research_radar.rebuild_lab_profile", acks_late=True)
def rebuild_lab_profile(direction_id: int, force: bool = False) -> dict[str, object]:
    from app.services.lab_memberships import build_profile

    with SessionLocal() as session:
        return build_profile(session, direction_id, force=force)


@celery_app.task(name="research_radar.refresh_lab_profiles", acks_late=True)
def refresh_lab_profiles() -> dict[str, int]:
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.db.models_lab_directions import LabDirection
    from app.services.lab_memberships import build_profile, profile_inputs

    settings = get_settings()
    if not settings.lab_recommendations_enabled:
        return {"updated": 0}
    updated = 0
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(LabDirection)
                .where(LabDirection.status == "active")
                .order_by(LabDirection.id)
            )
        )
        for direction in rows:
            digest, _, _ = profile_inputs(session, direction, settings)
            if digest == direction.profile_input_hash and direction.profile_status in {
                "ready",
                "failed",
            }:
                continue
            if updated >= settings.lab_profile_batch_size:
                break
            result = build_profile(session, direction.id)
            if result.get("reason") != "busy":
                updated += 1
    return {"updated": updated}


@celery_app.task(name="research_radar.generate_lab_knowledge", acks_late=True, time_limit=14 * 60)
def generate_lab_knowledge(version_id: str) -> None:
    from app.services.lab_knowledge import generate

    with SessionLocal() as session:
        generate(session, version_id)


def enqueue_lab_knowledge(version_id: str, *, session: Any | None = None) -> bool:
    from app.db.models_lab_knowledge import LabKnowledgeVersion

    now = datetime.now(UTC)
    ctx = nullcontext(session) if session is not None else SessionLocal()
    with ctx as db:
        version = db.get(LabKnowledgeVersion, version_id, with_for_update=True)
        if (
            version is None
            or version.status not in {"queued", "running"}
            or (version.lease_until is not None and version.lease_until > now)
        ):
            return False
        version.status, version.lease_token = "queued", None
        version.lease_until = now + timedelta(minutes=5)
        db.commit()
    try:
        generate_lab_knowledge.delay(version_id)
    except Exception:
        logger.warning("Broker handoff failed for lab knowledge %s", version_id)
        return False  # Periodic reconciliation will retry after the dispatch lease.
    return True


@celery_app.task(name="research_radar.reconcile_lab_knowledge")
def reconcile_lab_knowledge() -> dict[str, int]:
    from sqlalchemy import or_, select

    from app.core.config import get_settings
    from app.db.models_lab_knowledge import LabKnowledgeVersion

    if not get_settings().lab_knowledge_enabled:
        return {"enqueued": 0}
    with SessionLocal() as session:
        pending = list(
            session.scalars(
                select(LabKnowledgeVersion.id)
                .where(
                    LabKnowledgeVersion.status.in_(("queued", "running")),
                    or_(
                        LabKnowledgeVersion.lease_until.is_(None),
                        LabKnowledgeVersion.lease_until <= datetime.now(UTC),
                    ),
                )
                .order_by(LabKnowledgeVersion.created_at)
                .limit(20)
            )
        )
    return {"enqueued": sum(enqueue_lab_knowledge(version_id) for version_id in pending)}
