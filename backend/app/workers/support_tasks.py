"""Bounded feedback notifications and orphaned-upload maintenance."""

import logging
import math
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select

from app.core.config import get_settings
from app.db.models_support import SupportNotificationDelivery
from app.db.session import SessionLocal
from app.services.support_files import cleanup_expired
from app.services.support_notifications import deliver_event, due_events
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="research_radar.send_support_event", soft_time_limit=120, time_limit=150)
def send_support_event(event_id: str) -> dict[str, Any]:
    result = deliver_event(SessionLocal, get_settings(), event_id)
    if result["status"] == "disabled":
        return result
    with SessionLocal() as session:
        next_attempt = session.scalar(
            select(func.min(SupportNotificationDelivery.next_attempt_at)).where(
                or_(
                    SupportNotificationDelivery.entry_id == event_id,
                    SupportNotificationDelivery.id == event_id,
                ),
                SupportNotificationDelivery.status == "retry_wait",
            )
        )
    if next_attempt:
        delay = max(1, math.ceil((next_attempt - datetime.now(UTC)).total_seconds()))
        try:
            send_support_event.apply_async(args=[event_id], countdown=delay)
        except Exception as exc:
            logger.warning("Feedback retry remains in durable outbox: %s", type(exc).__name__)
    return result


@celery_app.task(
    name="research_radar.reconcile_support_notifications", soft_time_limit=30, time_limit=60
)
def reconcile_support_notifications() -> dict[str, Any]:
    if not get_settings().support_tickets_enabled:
        return {"status": "disabled"}
    with SessionLocal() as session:
        identities = due_events(session)
    for identity in identities:
        send_support_event.delay(identity)
    return {"enqueued": len(identities)}


@celery_app.task(name="research_radar.cleanup_support_uploads", soft_time_limit=60, time_limit=90)
def cleanup_support_uploads() -> dict[str, Any]:
    settings = get_settings()
    if not settings.support_tickets_enabled:
        return {"status": "disabled"}
    with SessionLocal() as session:
        return cleanup_expired(session, settings)
