from app.core.config import get_settings
from app.db.session import SessionLocal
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
    name="research_radar.run_zotero_export",
    soft_time_limit=120,
    time_limit=180,
)
def run_zotero_export(export_id: str) -> None:
    with SessionLocal() as session:
        execute_zotero_export(session, get_settings(), export_id)
