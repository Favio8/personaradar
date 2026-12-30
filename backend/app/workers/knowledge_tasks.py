"""Separate bounded IO tasks so attachments cannot block search or matching."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import TopicReport
from app.db.models_libraries import TopicKnowledgeResource, TopicKnowledgeVersion
from app.db.session import SessionLocal
from app.workers.celery_app import celery_app


def enqueue_version(version_id: str) -> bool:
    try:
        build_topic_knowledge.apply_async(args=[version_id], queue="knowledge")
        return True
    except Exception:
        return False


def ensure_report_knowledge(report_id: str) -> None:
    if not get_settings().topic_knowledge_enabled:
        return
    from app.services.topic_knowledge import create_version

    with SessionLocal() as session:
        report = session.get(TopicReport, report_id)
        if report is None or report.status != "completed":
            return
        version = create_version(session, report)
        session.commit()
        enqueue_version(version.id)


@celery_app.task(name="research_radar.build_topic_knowledge", acks_late=True)
def build_topic_knowledge(version_id: str) -> dict[str, int]:
    from app.services.topic_knowledge import finish_version

    if not get_settings().topic_knowledge_enabled:
        return {"queued": 0}
    with SessionLocal() as session:
        from sqlalchemy import func

        from app.db.models import KnowledgeBase

        version = session.scalar(
            select(TopicKnowledgeVersion)
            .where(TopicKnowledgeVersion.id == version_id)
            .with_for_update()
        )
        if version is None:
            return {"queued": 0}
        kb = session.get(KnowledgeBase, version.kb_id)
        report = session.get(TopicReport, kb.report_id) if kb else None
        if (
            report is None
            or kb is None
            or report.generation != version.report_generation
            or kb.version != version.version
        ):
            for row in session.scalars(
                select(TopicKnowledgeResource).where(
                    TopicKnowledgeResource.version_id == version_id,
                    TopicKnowledgeResource.status.in_(["pending", "queued", "fetching"]),
                )
            ):
                row.status = "cancelled"
            session.flush()
            finish_version(session, version)
            session.commit()
            return {"queued": 0}
        active = (
            session.scalar(
                select(func.count())
                .select_from(TopicKnowledgeResource)
                .where(
                    TopicKnowledgeResource.version_id == version_id,
                    TopicKnowledgeResource.status.in_(["queued", "fetching"]),
                )
            )
            or 0
        )
        resources = list(
            session.scalars(
                select(TopicKnowledgeResource)
                .where(
                    TopicKnowledgeResource.version_id == version_id,
                    TopicKnowledgeResource.status == "pending",
                )
                .order_by(TopicKnowledgeResource.source_id)
                .limit(max(0, 4 - active))
            )
        )
        for resource in resources:
            resource.status = "queued"
            resource.metadata_snapshot = {
                **resource.metadata_snapshot,
                "enqueued_at": datetime.now(UTC).isoformat(),
            }
        session.flush()
        finish_version(session, version)
        session.commit()
        for resource in resources:
            fetch_topic_resource.apply_async(args=[resource.id], queue="knowledge")
        return {"queued": len(resources)}


@celery_app.task(
    name="research_radar.fetch_topic_resource", acks_late=True, soft_time_limit=110, time_limit=120
)
def fetch_topic_resource(resource_id: str) -> dict[str, object]:
    from app.services.topic_knowledge import fetch_resource

    with SessionLocal() as session:
        result = fetch_resource(session, resource_id)
        resource = session.get(TopicKnowledgeResource, resource_id)
        if resource is not None and resource.status in {
            "pdf",
            "html",
            "abstract",
            "snippet",
            "failed",
            "restricted",
            "cancelled",
        }:
            enqueue_version(resource.version_id)
        return result


@celery_app.task(name="research_radar.reconcile_topic_knowledge")
def reconcile_topic_knowledge() -> dict[str, int]:
    if not get_settings().topic_knowledge_enabled:
        return {"queued": 0}
    with SessionLocal() as session:
        from app.db.models import KnowledgeBase
        from app.services.topic_knowledge import create_version, finish_version

        reports = list(
            session.scalars(
                select(TopicReport)
                .outerjoin(KnowledgeBase, KnowledgeBase.report_id == TopicReport.id)
                .where(
                    TopicReport.status == "completed",
                    TopicReport.academic_config["build_knowledge_base"].as_boolean().is_(True),
                    KnowledgeBase.id.is_(None),
                )
                .limit(10)
            )
        )
        for report in reports:
            version = create_version(session, report)
            session.commit()
            enqueue_version(version.id)
        unfinished = list(
            session.scalars(
                select(TopicKnowledgeVersion)
                .where(TopicKnowledgeVersion.status.in_(["queued", "building"]))
                .limit(100)
                .with_for_update(skip_locked=True)
            )
        )
        for version in unfinished:
            finish_version(session, version)
        session.commit()
        for version in unfinished:
            if version.status in {"queued", "building"}:
                enqueue_version(version.id)
        rows = list(
            session.scalars(
                select(TopicKnowledgeResource)
                .where(TopicKnowledgeResource.status.in_(["queued", "fetching"]))
                .limit(100)
            )
        )
        queued = []
        for resource in rows:
            if resource.status == "queued":
                queued_at = resource.metadata_snapshot.get("enqueued_at")
                try:
                    if isinstance(queued_at, str) and datetime.fromisoformat(
                        queued_at
                    ) > datetime.now(UTC) - timedelta(hours=2):
                        continue
                except ValueError:
                    pass
            started_raw = resource.metadata_snapshot.get("fetch_started_at")
            if resource.status == "fetching" and isinstance(started_raw, str):
                try:
                    started = datetime.fromisoformat(started_raw)
                    if started > datetime.now(UTC) - timedelta(minutes=3):
                        continue
                except ValueError:
                    pass
            attempts = int(str(resource.metadata_snapshot.get("recovery_attempts") or 0))
            if attempts >= 2:
                resource.status, resource.error = "failed", "资料处理多次中断，请重建或补传"
            else:
                resource.status = "pending"
                resource.metadata_snapshot = {
                    **resource.metadata_snapshot,
                    "recovery_attempts": attempts + 1,
                }
                queued.append(resource.id)
        session.commit()
        for resource_id in queued:
            recovered = session.get(TopicKnowledgeResource, resource_id)
            if recovered is not None:
                enqueue_version(recovered.version_id)
        return {"queued": len(queued)}
