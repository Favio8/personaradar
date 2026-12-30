"""Daily desktop scans use the same persisted jobs as scans started by hand."""

import logging
from datetime import UTC, datetime, time, timedelta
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
    build_profile_input_snapshot,
    find_in_flight_scan,
    finish_cancelled_scan,
    lock_workspace_scans,
    request_scan,
    scan_profile_ready,
    scan_status,
)
from app.services.single_user import LOCAL_SCHOLAR

logger = logging.getLogger(__name__)
SECTION = "daily_scan"
RETRY_DELAY = timedelta(minutes=15)
PAPER_PREPARE_LEAD = timedelta(minutes=30)


class DailyScanInput(BaseModel):
    enabled: bool = False
    time_of_day: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    include_news: bool = False


class DailyScanPreferences(DailyScanInput):
    enabled_since: AwareDatetime | None = None


def read_preferences(settings: Settings) -> DailyScanPreferences:
    from app.core.workspace_settings import read_workspace_preferences

    raw = read_workspace_preferences(settings, SECTION)
    if not raw:
        return DailyScanPreferences()
    try:
        return DailyScanPreferences.model_validate(raw)
    except ValidationError:
        logger.warning("Daily scan preferences could not be validated; schedule is inactive")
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
    if not values.enabled or (
        previous.enabled and previous.time_of_day != values.time_of_day
        and local_occurrence(now, settings, prefs) <= now
    ):
        prepared = select(JobRun).where(
            JobRun.kind == "radar_scan", JobRun.scheduled_for.is_not(None),
            JobRun.status == JobStatus.RUNNING,
            JobRun.result["papers"]["status"].as_string() == "prepared",
        ).with_for_update().execution_options(populate_existing=True)
        for scan in session.scalars(prepared):
            finish_cancelled_scan(session, scan)
            # Both the daily key and (chat, kind, scheduled_for) reserve the slot.
            # Keep the original timestamp for history without blocking re-enablement.
            assert scan.scheduled_for is not None
            scan.result = {**scan.result, "cancelled_slot": scan.scheduled_for.isoformat()}
            scan.scheduled_for = None
            scan.dedupe_key = None
            scan.finished_at = now
    write_workspace_preferences(settings, SECTION, prefs.model_dump(mode="json"))
    session.commit()


def local_occurrence(now: datetime, settings: Settings, prefs: DailyScanPreferences) -> datetime:
    zone = ZoneInfo(settings.schedule_timezone)
    day = now.astimezone(zone).date()
    return datetime.combine(day, time.fromisoformat(prefs.time_of_day), zone)


def preparation_slot(
    now: datetime, settings: Settings, prefs: DailyScanPreferences
) -> datetime:
    """The slot a scan prepared now is for.

    Normally today's slot. For an early time such as 00:10, preparation starts
    before local midnight, so tomorrow's slot is used once its lead has begun.
    """
    today = local_occurrence(now, settings, prefs)
    tomorrow = datetime.combine(
        today.date() + timedelta(days=1), time.fromisoformat(prefs.time_of_day), today.tzinfo
    )
    lead = PAPER_PREPARE_LEAD if settings.desktop_managed else timedelta()
    return tomorrow if tomorrow.astimezone(UTC) - lead <= now.astimezone(UTC) else today

def slot_key(account_id: int, scheduled_for: datetime) -> str:
    return f"daily-radar-scan:{account_id}:{scheduled_for.date().isoformat()}"


def slot_job(session: Session, account_id: int, scheduled_for: datetime) -> JobRun | None:
    return session.scalar(
        select(JobRun).where(JobRun.dedupe_key == slot_key(account_id, scheduled_for))
    )


def retry_at(job: JobRun | None) -> datetime | None:
    if (
        job is not None and job.status == JobStatus.FAILED
        and job.finished_at and not job.parameters.get("scheduled_retried")
    ):
        return job.finished_at + RETRY_DELAY
    return None


def preferences_payload(
    session: Session, settings: Settings, account_id: int, now: datetime
) -> dict[str, object]:
    prefs = read_preferences(settings)
    slot = preparation_slot(now, settings, prefs)
    job = slot_job(session, account_id, slot) if prefs.enabled else None
    prepared = bool(job and scan_status(job) == "prepared")
    retry = retry_at(job)
    eligible = prefs.enabled_since is None or slot >= prefs.enabled_since
    available = eligible and (job is None or job.status == JobStatus.PENDING)
    lead = PAPER_PREPARE_LEAD if settings.desktop_managed else timedelta()
    retry_due = False
    if eligible and retry is not None and retry.astimezone(slot.tzinfo).date() <= slot.date():
        next_run = max(retry.astimezone(UTC), slot.astimezone(UTC) - lead).astimezone(slot.tzinfo)
        retry_due = next_run.astimezone(UTC) <= now.astimezone(UTC)
    elif available or (eligible and prepared):
        next_run = slot
    else:
        next_run = slot + timedelta(days=1)
    return {
        "enabled": prefs.enabled,
        "time_of_day": prefs.time_of_day,
        "include_news": prefs.include_news,
        "timezone": settings.schedule_timezone,
        "next_run_at": next_run if prefs.enabled else None,
        "due": prefs.enabled and ((available and slot <= now) or retry_due),
        "prepared": prepared,
        "last_error": job.error if job is not None and job.status == JobStatus.FAILED else None,
    }


def claim_due_scan(session: Session, settings: Settings, now: datetime) -> str | None:
    if not settings.desktop_managed or not settings.single_user_mode:
        return None
    initial_prefs = read_preferences(settings)
    if not initial_prefs.enabled:
        return None
    initial_slot = preparation_slot(now, settings, initial_prefs)
    lead = PAPER_PREPARE_LEAD if settings.desktop_managed else timedelta()
    now_utc = now.astimezone(UTC)
    if (
        initial_slot.astimezone(UTC) - lead > now_utc
        or (initial_prefs.enabled_since and initial_slot < initial_prefs.enabled_since)
    ):
        return None
    preflight_account = session.scalar(
        select(MemberAccount).where(
            MemberAccount.open_id == LOCAL_SCHOLAR, MemberAccount.enabled.is_(True)
        )
    )
    if preflight_account is None:
        return None
    preflight_existing = slot_job(session, preflight_account.id, initial_slot)
    preflight_prepared = bool(
        preflight_existing and scan_status(preflight_existing) == "prepared"
    )
    # Probe model readiness BEFORE acquiring the global scan advisory lock, except when
    # delivery only needs to push an already-prepared batch.
    if not preflight_prepared:
        try:
            if settings.llm_provider == "ollama":
                probe_ollama_readiness(settings)
            else:
                check_llm_config(settings)
        except (LlmConfigurationError, LlmUnavailableError):
            return None

    lock_workspace_scans(session)
    prefs = read_preferences(settings)
    slot = preparation_slot(now, settings, prefs)
    if (
        not prefs.enabled or slot.astimezone(UTC) - lead > now_utc
        or (prefs.enabled_since and slot < prefs.enabled_since)
    ):
        return None
    account = session.scalar(
        select(MemberAccount).where(
            MemberAccount.open_id == LOCAL_SCHOLAR, MemberAccount.enabled.is_(True)
        )
    )
    if account is None:
        return None

    existing = slot_job(session, account.id, slot)
    if existing and scan_status(existing) == "prepared":
        if existing.scheduled_for != slot:
            existing.scheduled_for = slot
        if slot > now:
            return None
        if find_in_flight_scan(session, account.id, exclude_id=existing.id) is not None:
            return None
        return existing.id
    retry = retry_at(existing)
    retry_due = retry is not None and retry <= now
    if existing is not None and existing.status != JobStatus.PENDING and not retry_due:
        return None
    if find_in_flight_scan(
        session, account.id, exclude_id=existing.id if existing is not None else None
    ) is not None:
        return None
    snapshot = build_profile_input_snapshot(session, account.open_id)
    if not scan_profile_ready(snapshot):
        return None

    if existing is None:
        existing, _created = request_scan(
            session,
            account.id,
            include_news=False,
            profile_snapshot=snapshot,
            scheduled_for=slot,
            dedupe_key=slot_key(account.id, slot),
        )
        existing.parameters = {
            **(existing.parameters or {}), "schedule_timezone": settings.schedule_timezone,
        }
    else:
        # Recover the same slot if the worker exited before actually starting it.
        existing.scheduled_for = slot
        if retry_due:
            existing.status = JobStatus.PENDING
            existing.started_at = existing.finished_at = None
            existing.error = None
            existing.result = {}
            existing.parameters = {**existing.parameters, "scheduled_retried": True}
        existing.created_at = now
        existing.parameters = {
            **existing.parameters,
            "include_news": False,
            "profile_snapshot": snapshot,
        }
        session.flush()
    # The caller starts the job in this transaction before releasing the scan lock.
    return existing.id
