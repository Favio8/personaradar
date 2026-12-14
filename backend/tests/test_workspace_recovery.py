"""Regression tests using only the disposable PostgreSQL fixture."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import FeishuChat, JobRun, JobStatus, MemberProfile, Paper, ProfileEvent
from app.db.models_zotero import ZoteroExport
from app.services import daily_scan, radar_scan
from app.services.jobs import create_job
from app.services.profile_learning import record_search_event, update_inferred_profile
from app.services.single_user import LOCAL_CHAT
from app.services.zotero_client import ZoteroClient, ZoteroClientError
from app.services.zotero_export import enqueue_paper_export, execute_zotero_export
from tests.test_zotero_service import Library, config, http_client

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("late_failure", [True, False])
def test_zotero_late_worker_cannot_overwrite_newer_receipt(aihot_db, late_failure):
    settings = config("web")
    settings.zotero_web_pdf_strategy = "skip"
    with aihot_db() as db, http_client(Library("web")) as http:
        client = ZoteroClient(settings, http_client=http)
        member = MemberProfile(open_id="reader")
        paper = Paper(source="arxiv", external_id="2501.12345", title="Study", abstract="Test",
                      url="https://arxiv.org/abs/2501.12345", published_at=datetime.now(UTC))
        db.add_all([paper, member])
        db.flush()
        row, _ = enqueue_paper_export(
            db, settings, member_profile_id=member.id, paper=paper,
            decision_snapshot=None, client=client,
        )
        db.commit()
        export_id = row.id

        def takeover(**kwargs):
            with aihot_db() as other:
                newer = other.get(ZoteroExport, export_id, with_for_update={"nowait": True})
                newer.status = "succeeded"
                newer.item_key = "NEWER"
                newer.updated_at = datetime.now(UTC) + timedelta(minutes=8)
                other.commit()
            if late_failure:
                raise ZoteroClientError("upstream_error", "late failure", True)
            return "OLDER"

        client.ensure_parent_in_collection = takeover
        result = execute_zotero_export(db, settings, export_id, client=client)
        assert (result.status, result.item_key, result.error_code) == ("succeeded", "NEWER", None)
        assert not db.scalars(select(ProfileEvent)).all()


def test_zotero_remote_writes_do_not_block_other_row_writers(aihot_db):
    settings = config("web")
    settings.zotero_web_pdf_strategy = "skip"
    remote = Library("web")
    probes = []

    def transport(request):
        if request.method == "POST":
            # A second connection must be able to lock both rows during remote I/O.
            with aihot_db() as reader:
                for model in (Paper, ZoteroExport):
                    reader.execute(select(model.id).with_for_update(nowait=True)).scalar_one()
            probes.append(request.url.path)
        return remote(request)

    with aihot_db() as db, http_client(transport) as http:
        client = ZoteroClient(settings, http_client=http)
        member = MemberProfile(open_id="reader")
        paper = Paper(source="arxiv", external_id="2501.12345", title="Study", abstract="Test",
                      url="https://arxiv.org/abs/2501.12345", published_at=datetime.now(UTC))
        db.add_all([paper, member])
        db.flush()
        row, _ = enqueue_paper_export(
            db, settings, member_profile_id=member.id, paper=paper,
            decision_snapshot=None, client=client,
        )
        db.commit()
        execute_zotero_export(db, settings, row.id, client=client)
        assert row.status == "succeeded" and row.feedback_recorded
        assert len(probes) == 3
        assert db.scalars(select(ProfileEvent.event_type)).all() == ["zotero_saved"]


def test_disabling_prepared_delivery_releases_both_unique_keys(aihot_db, tmp_path):
    settings = Settings(
        _env_file=None, single_user_mode=True, desktop_managed=True,
        workspace_settings_dir=tmp_path, schedule_timezone="Asia/Shanghai",
    )
    now = datetime.now(UTC)
    slot = now + timedelta(minutes=20)
    key = daily_scan.slot_key(1, slot)
    with aihot_db() as db:
        db.add(FeishuChat(chat_id=LOCAL_CHAT))
        db.flush()
        scan = create_job(db, "radar_scan", LOCAL_CHAT, scheduled_for=slot, dedupe_key=key)
        child = create_job(db, "manual_digest", LOCAL_CHAT, parameters={"scan_id": scan.id})
        scan.status = child.status = JobStatus.RUNNING
        scan.result = {"papers": {"status": "prepared", "prepared_job_id": child.id}}
        db.commit()
        daily_scan.save_preferences(db, settings, daily_scan.DailyScanInput(), now)
        db.expire_all()
        assert scan.status == child.status == JobStatus.CANCELLED
        assert datetime.fromisoformat(radar_scan.scan_payload(scan)["scheduled_for"]) == slot
        daily_scan.save_preferences(
            db, settings, daily_scan.DailyScanInput(enabled=True), now
        )
        replacement = create_job(db, "radar_scan", LOCAL_CHAT, scheduled_for=slot, dedupe_key=key)
        db.commit()
        assert db.get(JobRun, replacement.id).status == JobStatus.PENDING


def test_stale_profile_cannot_overwrite_newer_search_or_explicit_edits(aihot_db):
    aihot_db.configure(autoflush=False)
    with aihot_db() as old, aihot_db() as other:
        profile = MemberProfile(open_id="reader", profile_data={})
        old.add(profile)
        old.commit()
        fresh = other.get(MemberProfile, profile.id)
        fresh.profile_data = {"explicit": {"directions": [{"name": "confirmed", "weight": 1}]}}
        record_search_event(other, profile.id, "first")
        other.commit()
        record_search_event(old, profile.id, "second")
        old.flush()
        update_inferred_profile(old, profile.id)
        old.commit()
        old.refresh(profile)
        assert profile.profile_data["explicit"]["directions"][0]["name"] == "confirmed"
        assert [item["name"] for item in profile.profile_data["temporary"]["directions"]] == [
            "first", "second",
        ]
