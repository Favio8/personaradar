"""Authenticated export paths use real isolated PostgreSQL and Redis."""

from __future__ import annotations

import io
from copy import deepcopy
from uuid import uuid4

import pytest
from docx import Document
from fastapi import HTTPException

from app.db.models import TopicDelivery, TopicReport
from app.services import topic_export as export
from app.services.source_notices import record_source_notice
from tests.test_library_memberships_integration import client as _client
from tests.test_library_memberships_integration import lab_db as _lab_db
from tests.test_library_memberships_integration import seeded as _seeded
from tests.test_library_memberships_integration import settings as _settings
from tests.test_topic_export import sample_report

client, lab_db, seeded, settings = _client, _lab_db, _seeded, _settings
pytestmark = pytest.mark.integration


@pytest.fixture
def export_ready(lab_db, seeded, settings, monkeypatch):
    monkeypatch.setattr(export, "get_settings", lambda: settings)
    with lab_db() as session:
        report = session.get(TopicReport, seeded["report"])
        sample = sample_report()
        report.report, report.sources = sample["report"], sample["sources"]
        session.commit()
    return seeded["report"]


def test_download_permissions_shared_access_and_no_report_mutation(
    client, lab_db, seeded, export_ready
):
    path = f"/api/admin/topics/{export_ready}/export?format=docx"
    with lab_db() as session:
        before = deepcopy(session.get(TopicReport, export_ready).report)
    response = client.get(path)
    assert response.status_code == 200, response.text[:300]
    assert response.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert response.headers["cache-control"] == "private, no-store"
    assert "filename*=UTF-8" in response.headers["content-disposition"]
    doc = Document(io.BytesIO(response.content))
    assert len(doc.tables) == 1 and doc.tables[0].cell(4, 0).text == "方法3"
    member = path.replace("/api/admin/", "/api/member/")
    assert client.get(member).status_code == 404
    with lab_db() as session:
        session.add(
            TopicDelivery(
                report_id=export_ready,
                target_type="user",
                target_id="member",
                target_name="同学",
                status="success",
            )
        )
        session.commit()
    assert client.get(member).status_code == 200
    with lab_db() as session:
        assert session.get(TopicReport, export_ready).report == before


def test_incomplete_invalid_format_and_withdrawn_sources_refuse(client, lab_db, export_ready):
    path = f"/api/admin/topics/{export_ready}/export"
    assert client.get(path + "?format=txt").status_code == 422
    with lab_db() as session:
        r = session.get(TopicReport, export_ready)
        r.status = "running"
        session.commit()
    assert client.get(path + "?format=docx").status_code == 409
    with lab_db() as session:
        r = session.get(TopicReport, export_ready)
        r.status = "completed"
        r.sources = [
            {**s, "provider": "synthetic", "provider_item_id": "export-notice"} for s in r.sources
        ]
        record_source_notice(
            session,
            provider="synthetic",
            external_kind="item",
            external_id="export-notice",
            action="withdrawn",
            reason="test",
            reference_url=None,
            actor_key="admin:test",
        )
        session.commit()
    assert client.get(path + "?format=docx").status_code == 409


def test_version_change_while_rendering_invalidates_download(
    client, lab_db, export_ready, monkeypatch
):
    original = export.generate

    def render(doc, kind):
        content = original(doc, kind)
        with lab_db() as session:
            session.get(TopicReport, export_ready).generation += 1
            session.commit()
        return content

    monkeypatch.setattr(export, "generate", render)
    assert client.get(f"/api/admin/topics/{export_ready}/export?format=docx").status_code == 409


def test_rate_limit_is_shared_across_formats(export_ready):
    actor = "export-test:" + uuid4().hex
    for _ in range(10):
        export.limit_export(actor)
    with pytest.raises(HTTPException) as e:
        export.limit_export(actor)
    assert e.value.status_code == 429
