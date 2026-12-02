from datetime import UTC, datetime

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.abstract_translation import ABSTRACT_RUN_TIMEOUT, run_translation
from app.services.daily_scan import claim_due_scan
from app.services.radar_scan import SCAN_TIMEOUT, execute_scan
from app.services.zotero_export import execute_zotero_export
from app.workers.celery_app import celery_app


@celery_app.task(
    name="research_radar.run_workspace_scan",
    soft_time_limit=SCAN_TIMEOUT - 60,
    time_limit=SCAN_TIMEOUT,
)
def run_workspace_scan(scan_id: str) -> None:
    with SessionLocal() as session:
        execute_scan(session, get_settings(), scan_id)


@celery_app.task(
    name="research_radar.run_scheduled_workspace_scan",
    soft_time_limit=SCAN_TIMEOUT - 60,
    time_limit=SCAN_TIMEOUT,
)
def run_scheduled_workspace_scan() -> None:
    settings = get_settings()
    with SessionLocal() as session:
        if job_id := claim_due_scan(session, settings, datetime.now(UTC)):
            execute_scan(session, settings, job_id)


@celery_app.task(
    name="research_radar.run_paper_abstract_translation",
    soft_time_limit=ABSTRACT_RUN_TIMEOUT - 30,
    time_limit=ABSTRACT_RUN_TIMEOUT,
)
def run_paper_abstract_translation(job_id: str, attempt: str) -> None:
    settings = get_settings()
    if settings.single_user_mode:
        with SessionLocal() as session:
            run_translation(session, settings, job_id, attempt)


@celery_app.task(
    name="research_radar.run_zotero_export",
    soft_time_limit=290,
    time_limit=330,
)
def run_zotero_export(export_id: str) -> None:
    with SessionLocal() as session:
        execute_zotero_export(session, get_settings(), export_id)
