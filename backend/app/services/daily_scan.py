"""Daily desktop scans use the same persisted jobs as scans started by hand."""

import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.workspace_settings import write_workspace_preferences
from app.db.models import JobRun, JobStatus, MemberAccount
from app.services.llm_service import (
    LlmConfigurationError,
    LlmUnavailableError,
    check_llm_config,
    probe_ollama_readiness,
)
from app.services.radar_scan import (
    ACTIVE_SCAN_STATES,
    build_profile_input_snapshot,
    find_scan,
    lock_workspace_scans,
    request_scan,
    scan_profile_ready,
    scan_status,
)
from app.services.single_user import LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
SECTION = "daily_scan"


class DailyScanInput(BaseModel):
    enabled: bool = False
    time_of_day: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    include_news: bool = False


class DailyScanPreferences(DailyScanInput):
    enabled_since: AwareDatetime | None = None


def read_preferences(settings: Settings) -> DailyScanPreferences:
    try:
        data = (settings.workspace_settings_dir / f"{SECTION}.json").read_text(encoding="utf-8")
        return DailyScanPreferences.model_validate_json(data)
    except FileNotFoundError:
        return DailyScanPreferences()
    except (OSError, ValidationError):
        logger.warning("Daily scan preferences could not be read; schedule is inactive")
        return DailyScanPreferences()


def save_preferences(
    session: Session, settings: Settings, values: DailyScanInput, now: datetime
) -> None:
    lock_workspace_scans(session)
    previous = read_preferences(settings)
    enabled_since = previous.enabled_since
    if not values.enabled:
        enabled_since = None
    elif not previous.enabled or previous.time_of_day != values.time_of_day:
        enabled_since = now
    prefs = DailyScanPreferences(**values.model_dump(), enabled_since=enabled_since)
    write_workspace_preferences(settings, SECTION, prefs.model_dump(mode="json"))
    session.commit()


def local_occurrence(now: datetime, settings: Settings, prefs: DailyScanPreferences) -> datetime:
    zone = ZoneInfo(settings.schedule_timezone)
    day = now.astimezone(zone).date()
    return datetime.combine(day, time.fromisoformat(prefs.time_of_day), zone)


def slot_key(account_id: int, scheduled_for: datetime) -> str:
    return f"daily-radar-scan:{account_id}:{scheduled_for.date().isoformat()}"


def slot_job(session: Session, account_id: int, scheduled_for: datetime) -> JobRun | None:
    return session.scalar(
        select(JobRun).where(JobRun.dedupe_key == slot_key(account_id, scheduled_for))
    )


def preferences_payload(
    session: Session, settings: Settings, account_id: int, now: datetime
) -> dict[str, object]:
    prefs = read_preferences(settings)
    slot = local_occurrence(now, settings, prefs)
    job = slot_job(session, account_id, slot) if prefs.enabled else None
    available = (job is None or job.status == JobStatus.PENDING) and (
        prefs.enabled_since is None or slot >= prefs.enabled_since
    )
    next_run = slot if available else slot + timedelta(days=1)
    return {
        "enabled": prefs.enabled,
        "time_of_day": prefs.time_of_day,
        "include_news": prefs.include_news,
        "timezone": settings.schedule_timezone,
        "next_run_at": next_run if prefs.enabled else None,
        "due": prefs.enabled and available and slot <= now,
    }


def claim_due_scan(session: Session, settings: Settings, now: datetime) -> str | None:
    if not settings.desktop_managed or not settings.single_user_mode:
        return None
    if not read_preferences(settings).enabled:
        return None
    lock_workspace_scans(session)
    prefs = read_preferences(settings)
    slot = local_occurrence(now, settings, prefs)
    if not prefs.enabled or slot > now or (prefs.enabled_since and slot < prefs.enabled_since):
        return None
    account = session.scalar(
        select(MemberAccount).where(
            MemberAccount.open_id == LOCAL_SCHOLAR, MemberAccount.enabled.is_(True)
        )
    )
    if account is None:
        return None

    existing = slot_job(session, account.id, slot)
    if existing is not None and existing.status != JobStatus.PENDING:
        return None
    latest = find_scan(session, account.id)
    if latest and latest is not existing and scan_status(latest) in ACTIVE_SCAN_STATES:
        return None
    snapshot = build_profile_input_snapshot(session, account.open_id)
    if not scan_profile_ready(snapshot):
        return None
    try:
        if settings.llm_provider == "ollama":
            probe_ollama_readiness(settings)
        else:
            check_llm_config(settings)
    except (LlmConfigurationError, LlmUnavailableError):
        return None

    if existing is None:
        existing, _created = request_scan(
            session,
            account.id,
            include_news=prefs.include_news,
            profile_snapshot=snapshot,
            scheduled_for=slot,
            dedupe_key=slot_key(account.id, slot),
        )
    else:
        # Recover the same slot if the worker exited before actually starting it.
        existing.created_at = now
        existing.parameters = {
            **existing.parameters,
            "include_news": prefs.include_news,
            "profile_snapshot": snapshot,
        }
        session.flush()
    # The caller starts the job in this transaction before releasing the scan lock.
    return existing.id
