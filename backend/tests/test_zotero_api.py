from datetime import UTC, datetime
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.router import build_api_router
from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.db.models import (
    JobRun,
    MemberBookmark,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperSummary,
)
from app.db.models_zotero import ZoteroExport, ZoteroSetting
from app.db.session import get_db
from app.services import radar_scan, zotero_export
from app.services.zotero_client import ZoteroClient
from app.workers.radar_tasks import run_zotero_export
from tests.test_zotero_service import Library, config, http_client


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (
        MemberProfile,
        MemberRecommendation,
        MemberBookmark,
        Paper,
        PaperSummary,
        ZoteroSetting,
        ZoteroExport,
    ):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for name in ("member_digest_runs", "job_runs", "paper_reviews"):
        Table(name, meta, Column("id", Integer, primary_key=True))
    Table("feishu_chats", meta, Column("chat_id", Integer, primary_key=True))
    meta.create_all(engine)
    with Session(engine, autoflush=False) as session:
        session.add_all(
            [MemberProfile(id=1, open_id="reader"), MemberProfile(id=2, open_id="other")]
        )
        for i in range(1, 9):
            session.add(
                Paper(
                    id=i,
                    external_id=str(i),
                    title=str(i),
                    abstract="",
                    url=f"https://example.org/{i}",
                    published_at=datetime.now(UTC),
                )
            )
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def settings():
    return config("web")


@pytest.fixture
def library(settings, monkeypatch):
    remote = Library(settings.zotero_mode)
    with http_client(remote) as http:
        monkeypatch.setattr(
            zotero_export,
            "ZoteroClient",
            lambda settings, **kw: ZoteroClient(settings, http_client=http, **kw),
        )
        yield remote


@pytest.fixture
def api(db, settings, library):
    app = FastAPI()
    app.include_router(build_api_router(single_user_mode=True))
    app.dependency_overrides.update(
        {
            get_db: lambda: db,
            get_settings: lambda: settings,
            require_member: lambda: MemberPrincipal(
                account_id=1, username="reader", open_id="reader"
            ),
        }
    )
    with TestClient(app) as client:
        yield client


def recommendation(
    paper=1,
    member=1,
    *,
    tier="must_read",
    deliverable=True,
    critic=True,
    status="pushed",
    job="scan",
):
    return MemberRecommendation(
        member_profile_id=member,
        paper_id=paper,
        status=status,
        job_id=job,
        score=90,
        reason="reason",
        rank=1,
        chat_id="chat",
        combined_evidence={
            "decision_snapshot": {
                "deliverable": deliverable,
                "decision": {"tier": tier, "critic_passed": critic},
            }
        },
    )


BASE = "/api/member/zotero"
EXPORT = "/api/member/papers/1/zotero"


def test_reading_note_belongs_to_pushed_recommendation(api, db):
    mine, other = recommendation(), recommendation(paper=2, member=2)
    pending = recommendation(paper=3, status="selected")
    for rec in (mine, other, pending):
        rec.combined_evidence = {"decision_snapshot": {"decision": {"tier": "must_read"},
                                "local_note_html": "<h1>Verified reading</h1>"}}
    db.add_all([mine, other, pending])
    db.commit()
    url = "/api/member/radar/readings/"
    result = api.get(f"{url}{mine.id}/note")
    assert result.status_code == 200 and "Verified reading" in result.text
    assert "sandbox" in result.headers["content-security-policy"]
    assert api.get(f"{url}{other.id}/note").status_code == 404
    assert api.get(f"{url}{pending.id}/note").status_code == 404


def test_regenerate_reading_note_endpoint(api, db, monkeypatch):
    from app.api.routes import radar as radar_route

    mine = recommendation()
    mine.combined_evidence = {
        "decision_snapshot": {
            "decision": {"tier": "must_read", "summary_zh": "旧摘要", "topic_fit": ["记忆管理"]},
            "local_note_html": "<h1>Old</h1><h2>质检理由与模型版本</h2>",
        }
    }
    digest = recommendation(paper=2)
    digest.combined_evidence = {"decision_snapshot": {"decision": {"tier": "daily_digest"}}}
    db.add_all([mine, digest])
    db.commit()

    monkeypatch.setattr(radar_route, "probe_ollama_readiness", lambda _s: None)
    monkeypatch.setattr(radar_route, "check_llm_config", lambda _s: None)
    monkeypatch.setattr(radar_route, "LlmService", lambda _s: object())
    monkeypatch.setattr(radar_route, "direction_contexts_for_open_id", lambda _s, _o: [])
    monkeypatch.setattr(
        radar_route,
        "regenerate_deep_reading_note",
        lambda _llm, **_kw: {
            "decision": {"tier": "must_read"},
            "deep_note": {"one_liner": "新定位"},
            "local_note_html": "<h1>Refreshed</h1><h2>一、一句话定位与核心痛点</h2>",
            "note_version": "abcdef1234567890",
        },
    )

    resp = api.post(f"/api/member/radar/readings/{mine.id}/note/regenerate")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["has_deep_note"] is True
    note_resp = api.get(f"/api/member/radar/readings/{mine.id}/note")
    assert note_resp.status_code == 200
    assert "一、一句话定位与核心痛点" in note_resp.text
    assert "质检理由与模型版本" not in note_resp.text
    assert api.post(f"/api/member/radar/readings/{digest.id}/note/regenerate").status_code == 404


def test_automatic_destination_is_scoped_to_selected_library(api, settings):
    result = api.put(BASE + "/settings", json={"default_collection_key": "B",
                                               "auto_export_must_read": True})
    assert result.status_code == 200
    settings.zotero_library_id = "456"
    new_library = api.get(BASE + "/settings").json()
    assert not new_library["auto_export_must_read"] and not new_library["default_collection_key"]


def test_collections_and_settings(api, library):
    response = api.get(BASE + "/collections", params={"page": 2, "page_size": 1})
    assert response.status_code == 200
    page = response.json()
    assert page["total"] == 2 and [i["path"] for i in page["items"]] == ["AI / Read"]
    assert api.get(BASE + "/settings").json()["default_collection_key"] == "AI"
    update = {"default_collection_key": "B", "auto_export_must_read": True}
    saved = api.put(BASE + "/settings", json=update)
    assert saved.status_code == 200 and "web-secret" not in saved.text
    assert api.get(BASE + "/settings").json().items() >= update.items()
    invalid = api.put(BASE + "/settings", json={"default_collection_key": "missing"})
    assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "collection_not_found"
    library.write_access = False
    denied = api.put(BASE + "/settings", json={"default_collection_key": "AI"})
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "no_write_permission"
    assert api.get(BASE + "/collections").json()["reason_code"] == "no_write_permission"


@pytest.mark.parametrize("code", ["desktop_offline", "unauthorized", "zotero_disabled"])
def test_diagnostics(api, settings, monkeypatch, code):
    if code == "desktop_offline":
        settings.zotero_mode = "local"

        def offline(req):
            raise httpx.ConnectError("local-secret")

        monkeypatch.setattr(
            zotero_export,
            "_client",
            lambda *_: ZoteroClient(settings, http_client=http_client(offline)),
        )
    elif code == "unauthorized":
        settings.zotero_library_id = ""
    else:
        settings.zotero_mode = "disabled"
    response = api.get(BASE + "/collections")
    assert response.status_code == 200 and "secret" not in response.text
    data = response.json()
    assert data["reason_code"] == code and not data["authorized"] and not data["can_write"]
    assert data["items"] == [] and data["total"] == 0


def test_local_authorization(api, settings, library, db):
    settings.zotero_mode = library.mode = "local"
    response = api.post(BASE + "/authorize-local")
    assert response.status_code == 200 and response.json()["local_authorized"]
    assert "local-secret" not in response.text and "local_api_key" not in response.json()
    assert db.scalar(select(ZoteroSetting.local_api_key)) == "local-secret"
    assert api.get(BASE + "/settings").json()["local_authorized"]


@pytest.mark.parametrize("bookmarked", [True, False])
def test_manual_and_visibility(api, db, monkeypatch, bookmarked):
    db.add(MemberBookmark(member_profile_id=1, paper_id=1) if bookmarked else recommendation())
    db.add(recommendation(paper=2, member=2))
    db.commit()
    dispatch = Mock()
    monkeypatch.setattr(run_zotero_export, "apply_async", dispatch)
    headers = {"Idempotency-Key": "save"}
    response = api.post(EXPORT, headers=headers)
    assert response.status_code == 202
    receipt = response.json()
    assert receipt["trigger"] == "manual" and receipt["status"] == "queued"
    export_id = receipt["export_id"]
    assert api.post(EXPORT, headers=headers).json()["export_id"] == export_id
    assert api.post("/api/member/papers/2/zotero").status_code == 404
    dispatch.assert_called_once_with(args=[export_id], task_id=export_id, retry=False)
    assert api.get(BASE + "/exports/" + export_id).json() == receipt
    assert api.get(BASE + "/exports?paper_id=1&limit=1").json()["items"] == [receipt]
    assert api.get(BASE + "/exports?paper_id=2").json()["items"] == []
    db.add(MemberBookmark(member_profile_id=2, paper_id=1))
    db.commit()
    api.app.dependency_overrides[require_member] = lambda: MemberPrincipal(
        account_id=2, username="other", open_id="other"
    )
    assert api.get(BASE + "/exports/" + export_id).status_code == 404
    assert api.get(BASE + "/exports").json()["items"] == []


def test_card_export_keeps_the_selected_recommendation(api, db, monkeypatch):
    first = recommendation()
    first.reason = "这篇工作与你的外部记忆方向有关。"
    second = recommendation()
    second.chat_id = "different-chat"
    second.reason = "另一张推荐卡的理由。"
    db.add_all([first, second])
    db.commit()
    monkeypatch.setattr(run_zotero_export, "apply_async", Mock())

    response = api.post(EXPORT, json={"recommendation_id": first.id})
    assert response.status_code == 202
    receipt = response.json()
    assert receipt["notes_expected"] == 2
    row = db.get(ZoteroExport, receipt["export_id"])
    assert row.note_context["recommendation_id"] == first.id
    assert first.reason in row.recommendation_note_html
    assert second.reason not in row.recommendation_note_html
    assert api.post(EXPORT, json={"recommendation_id": 123456}).status_code == 404


def test_export_failures(api, db, settings, monkeypatch):
    db.add(recommendation())
    db.commit()
    settings.zotero_default_collection_key = ""
    assert api.post(EXPORT).status_code == 422
    monkeypatch.setattr(run_zotero_export, "apply_async", Mock(side_effect=OSError("secret")))
    failed = api.post(EXPORT, json={"collection_key": "B"})
    assert failed.status_code == 503 and "secret" not in failed.text
    (receipt,) = api.get(BASE + "/exports").json()["items"]
    assert receipt["status"] == "failed" and receipt["error_code"] == "queue_unavailable"
    assert receipt["retryable"] and receipt["collection_key"] == "B"


def test_auto_eligibility(db, settings, library):
    settings.zotero_auto_export_must_read = True
    db.add_all(
        [
            recommendation(),
            recommendation(paper=2, tier="daily_digest"),
            recommendation(paper=3, critic=False),
            recommendation(paper=4, deliverable=False),
            recommendation(paper=5, status="selected"),
            recommendation(paper=6, job="other"),
            recommendation(member=2),
            ZoteroSetting(member_profile_id=2, auto_export_must_read=False),
        ]
    )
    db.commit()
    enqueue = zotero_export.enqueue_auto_must_read_exports
    library.write_access = False
    assert enqueue(db, settings, job_id="scan") == []
    library.write_access = True
    (eid,) = enqueue(db, settings, job_id="scan")
    row = db.get(ZoteroExport, eid)
    assert (row.paper_id, row.member_profile_id, row.trigger) == (1, 1, "auto")
    assert enqueue(db, settings, job_id="scan") == []


def test_scan_dispatch_continues_after_broker_failure(db, settings, library, monkeypatch, caplog):
    db.add(ZoteroSetting(member_profile_id=1, auto_export_must_read=True))
    db.commit()
    pipeline = Mock()
    pipeline.prepare.return_value = {"candidates": 2}

    def push(job, prepared):
        db.add_all([recommendation(), recommendation(paper=2)])
        db.commit()
        return {"candidates": 2}

    pipeline.push.side_effect = push
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=pipeline))
    monkeypatch.setattr(radar_scan, "get_redis", Mock())
    dispatch = Mock(side_effect=[OSError(), None])
    monkeypatch.setattr(run_zotero_export, "apply_async", dispatch)
    result = radar_scan._scan_papers(db, settings, JobRun(id="scan"))
    ids = db.scalars(select(ZoteroExport.id).order_by(ZoteroExport.paper_id)).all()
    assert len(ids) == 2 and result["status"] == "completed"
    assert [call.kwargs for call in dispatch.call_args_list] == [
        {"args": [eid], "task_id": eid, "retry": False} for eid in ids
    ]
    assert ids[0] in caplog.text
