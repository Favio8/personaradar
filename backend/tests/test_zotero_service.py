import hashlib
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    FeishuChat,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperSummary,
    ProfileEvent,
)
from app.db.models_zotero import ZoteroExport, ZoteroSetting
from app.services import zotero_attachment
from app.services.paper_documents import FulltextUnavailable
from app.services.zotero_client import (
    PDF_TITLE,
    ZoteroClient,
    ZoteroClientError,
    build_collection_tree,
    build_parent_item_payload,
    normalize_paper_identifiers,
    render_child_note_html,
)
from app.services.zotero_export import (
    enqueue_paper_export,
    execute_zotero_export,
    export_payload,
    get_collections_payload,
    get_settings_payload,
    update_settings_payload,
)


@pytest.fixture(autouse=True)
def no_public_pdf(monkeypatch):
    def missing(*_args):
        raise FulltextUnavailable("no_fulltext", "Fixture has no public PDF")

    monkeypatch.setattr(zotero_attachment, "resolve_export_pdf", missing)


def config(mode):
    return Settings(
        _env_file=None,
        zotero_mode=mode,
        zotero_library_id="123",
        zotero_api_key=SecretStr("web-secret"),
        zotero_default_collection_key="AI",
    )


def http_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def collection(key, name, parent=False):
    return {"key": key, "data": {"name": name, "parentCollection": parent}}


@pytest.fixture
def paper():
    return Paper(
        source="arxiv",
        external_id="2501.12345v2",
        title="<script>Study</script>",
        abstract="Abstract",
        authors=["Ada Lovelace", "Wang, Li"],
        categories=["ML"],
        published_at=datetime(2026, 10, 1, tzinfo=UTC),
        doi="https://doi.org/10.1234/ABC",
        url="https://arxiv.org/pdf/2501.12345v2.pdf",
    )


def test_collections():
    rows = [
        collection("C", "Must-Read", "B"),
        collection("B", "Multimodal", "A"),
        collection("A", "AI"),
        collection("X", "Cycle", "Y"),
        collection("Y", "Loop", "X"),
    ]
    tree = build_collection_tree(rows, can_write=True)
    assert tree[2] == {
        "key": "C",
        "name": "Must-Read",
        "parent_key": "B",
        "path": "AI / Multimodal / Must-Read",
        "can_write": True,
    }
    assert [r["path"] for r in tree[3:]] == ["Cycle / Loop", "Loop / Cycle"]


def test_metadata_and_escaped_note(paper):
    ids = normalize_paper_identifiers(paper)
    assert ids == {
        "arxiv_id": "2501.12345",
        "doi": "10.1234/abc",
        "source_key": "arxiv:2501.12345v2",
        "canonical_url": "https://arxiv.org/abs/2501.12345",
    }
    parent = build_parent_item_payload(paper, "AI")
    assert parent["itemType"] == "preprint" and parent["DOI"] == ids["doi"]
    assert parent["date"] == "2026-10-01" and parent["tags"] == [{"tag": "ML"}]
    assert parent["creators"] == [
        {"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"},
        {"creatorType": "author", "firstName": "Li", "lastName": "Wang"},
    ]
    paper.source, paper.url = "crossref", "https://doi.org/10.1234/ABC"
    assert build_parent_item_payload(paper, "AI")["itemType"] == "journalArticle"
    for kind in ("webpage", "document", "report"):
        item = build_parent_item_payload(paper, "AI", item_type=kind)
        assert "DOI" not in item and "DOI: 10.1234/abc" in item["extra"]
        assert item["url"] == "https://doi.org/10.1234/abc"
    injected = "<script>alert('X')</script>"
    decision = dict(
        summary_zh=injected,
        core_method=injected,
        key_results=[injected],
        must_read_reason=injected,
        topic_fit=[injected],
        critic_reason=injected,
        evidence=[dict(source_id="doc", page=2, locator=injected, observed=injected)],
    )
    note, version = render_child_note_html(
        paper, None, {"decision": decision, "text_model": injected}
    )
    assert "<script>" not in note and note.count("&lt;script&gt;") == 6
    assert "原文定位证据" not in note and "质检理由与模型版本" not in note
    assert "text_model" not in note and "来源 doc" not in note
    assert "一、一句话定位与核心痛点" in note
    assert version == hashlib.sha256(note.encode()).hexdigest()[:16]


class Library:
    def __init__(self, mode):
        self.mode = mode
        self.items = {}
        self.writes = []
        self.fail_note = False
        self.write_access = True
        self.patch_status = 204

    def __call__(self, req):
        path = req.url.path
        assert req.headers["Zotero-API-Version"] == "3"
        if self.mode == "local":
            assert req.url.host == "127.0.0.1"
            if path == "/api/":
                return httpx.Response(200, headers={"Zotero-Server-ID": "server"})
            if path == "/connector/ping":
                return httpx.Response(200)
            if req.method != "GET":
                assert req.headers["Zotero-Server-ID"] == "server"
            if path == "/api/local/authorize":
                assert json.loads(req.content) == {"appName": "PersonaRadar"}
                return httpx.Response(200, json={"key": "local-secret", "remember": True})
            if req.method != "GET":
                assert req.headers["Zotero-API-Key"] == "local-secret"
            prefix = "/api/users/0"
        else:
            assert (
                req.url.host == "api.zotero.org" and req.headers["Zotero-API-Key"] == "web-secret"
            )
            if path == "/keys/current":
                return httpx.Response(
                    200,
                    json={
                        "userID": 123,
                        "key": "web-secret",
                        "access": {"user": {"library": True, "write": self.write_access}},
                    },
                )
            prefix = "/users/123"
        if path == prefix + "/collections":
            return httpx.Response(200, json=[collection("AI", "AI"), collection("B", "Read", "AI")])
        if path == prefix + "/items/top":
            return httpx.Response(200, json=list(self.items.values()))
        if path.startswith(prefix + "/items/") and path.endswith("/children"):
            parent = path.split("/")[-2]
            return httpx.Response(200, json=[
                item for item in self.items.values() if item["data"].get("parentItem") == parent
            ])
        if req.method == "POST" and path == prefix + "/items":
            (data,) = json.loads(req.content)
            key = "PARENT"
            if data["itemType"] == "note":
                key = "REASON" if data["note"].startswith("<h1>推荐理由</h1>") else "NOTE"
            self.writes.append((key, req.headers["Zotero-Write-Token"]))
            if key == "NOTE" and self.fail_note:
                return httpx.Response(
                    200,
                    json={
                        "successful": {},
                        "failed": {"0": {"code": 503, "message": "local-secret web-secret"}},
                    },
                )
            self.items[key] = {"key": key, "version": 3, "data": data}
            return httpx.Response(200, json={"successful": {"0": self.items[key]}, "failed": {}})
        assert path.startswith(prefix + "/items/")
        key = path.rsplit("/", 1)[1]
        if req.method == "PATCH":
            assert req.headers["If-Unmodified-Since-Version"] == "3"
            if self.patch_status == 204:
                self.items[key]["data"].update(json.loads(req.content))
            return httpx.Response(self.patch_status)
        return (
            httpx.Response(200, json=self.items[key]) if key in self.items else httpx.Response(404)
        )


@pytest.mark.parametrize("mode", ["local", "web"])
def test_client_write_and_verify(mode, paper):
    library = Library(mode)
    client = ZoteroClient(config(mode), http_client=http_client(library))
    if mode == "local":
        payload = client.list_collections()
        assert not payload["authorized"] and payload["reason_code"] == "unauthorized"
        assert not payload["items"][0]["can_write"]
        assert client.probe_connector_capability() == {
            "explicit_collection_supported": False,
            "reason_code": "unsupported_local_write",
        }
        assert client.authorize_local() == ("local-secret", "server")
    assert client.list_collections()["can_write"]
    key = client.ensure_parent_in_collection(paper=paper, collection_key="AI", write_token="p")
    note = client.create_child_note(parent_item_key=key, note_html="note", write_token="n")
    client.verify_readback(item_key=key, collection_key="AI", note_key=note)
    assert library.writes == [("PARENT", "p"), ("NOTE", "n")]
    library.patch_status = 412
    with pytest.raises(ZoteroClientError) as conflict:
        client.ensure_parent_in_collection(paper=paper, collection_key="B", write_token="x")
    assert conflict.value.code == "version_conflict"
    library.patch_status = 204
    assert (
        client.ensure_parent_in_collection(paper=paper, collection_key="B", write_token="x") == key
    )
    assert library.items[key]["data"]["collections"] == ["AI", "B"]
    for target, child in [("missing", note), ("AI", "missing"), ("AI", key)]:
        with pytest.raises(ZoteroClientError) as err:
            client.verify_readback(item_key=key, collection_key=target, note_key=child)
        assert err.value.code == "readback_mismatch" and err.value.retryable


@pytest.mark.parametrize("exc", [httpx.ConnectError, httpx.ReadTimeout])
def test_local_offline(exc):
    def offline(req):
        assert req.url.host == "127.0.0.1"
        raise exc("local-secret")

    client = ZoteroClient(config("local"), http_client=http_client(offline))
    with pytest.raises(ZoteroClientError) as err:
        client.list_collections()
    assert err.value.retryable and err.value.code == "desktop_offline"
    assert "secret" not in str(err.value)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "unauthorized"),
        (403, "no_write_permission"),
        (404, "unsupported_local_write"),
        (405, "unsupported_local_write"),
    ],
)
def test_authorization_errors(status, code):
    client = ZoteroClient(
        config("local"),
        local_server_id="server",
        http_client=http_client(lambda req: httpx.Response(status, text="local-secret")),
    )
    with pytest.raises(ZoteroClientError) as err:
        client.authorize_local()
    assert err.value.code == code and "secret" not in err.value.message


def test_one_use_authorization_is_not_retained_for_background_exports():
    client = ZoteroClient(
        config("local"),
        local_server_id="server",
        http_client=http_client(
            lambda req: httpx.Response(200, json={"key": "one-use-key", "remember": False})
        ),
    )
    with pytest.raises(ZoteroClientError, match="只覆盖一次写入") as err:
        client.authorize_local()
    assert err.value.code == "unauthorized"
    assert not client.key


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    metadata = MetaData()
    for model in (
        MemberProfile,
        FeishuChat,
        Paper,
        PaperSummary,
        MemberRecommendation,
        ProfileEvent,
        ZoteroSetting,
        ZoteroExport,
    ):
        table = model.__table__.to_metadata(metadata)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for name in ("member_digest_runs", "job_runs", "paper_reviews"):
        Table(name, metadata, Column("id", Integer, primary_key=True))
    metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        yield db


def test_idempotency_key_cannot_change_collection(session, paper):
    settings = config("web")
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    options = dict(
        member_profile_id=member.id, paper=paper, decision_snapshot=None,
        idempotency_key="same-request", client=ZoteroClient(
            settings, http_client=http_client(Library("web"))
        ),
    )
    row, _ = enqueue_paper_export(session, settings, collection_key="AI", **options)
    session.commit()
    with pytest.raises(ZoteroClientError) as conflict:
        enqueue_paper_export(session, settings, collection_key="B", **options)
    assert conflict.value.code == "version_conflict"
    assert row.collection_key == "AI" and row.status == "queued"


@pytest.mark.parametrize("trigger", ["auto", "manual"])
def test_partial_resume_and_feedback(session, paper, trigger, record_property):
    settings = config("web")
    library = Library("web")
    client = ZoteroClient(settings, http_client=http_client(library))
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    options = dict(
        member_profile_id=member.id,
        paper=paper,
        decision_snapshot=None,
        client=client,
        trigger=trigger,
    )
    row, queued = enqueue_paper_export(session, settings, **options, idempotency_key="first")
    assert queued and row.status == "queued"
    assert enqueue_paper_export(session, settings, **options, idempotency_key="first") == (
        row,
        False,
    )
    assert enqueue_paper_export(session, settings, **options) == (row, False)
    session.commit()
    library.fail_note = True
    execute_zotero_export(session, settings, row.id, client=client)
    assert row.status == "partial" and row.item_key == "PARENT" and row.note_key is None
    assert row.recommendation_note_key == "REASON"
    assert row.retryable and row.error_code == "upstream_error"
    assert "secret" not in str(export_payload(row))
    assert not session.scalars(select(ProfileEvent)).all()
    library.fail_note = False
    assert enqueue_paper_export(session, settings, **options, idempotency_key="first") == (
        row, True
    )
    assert row.status == "queued" and row.error_code is None
    execute_zotero_export(session, settings, row.id, client=client)
    execute_zotero_export(session, settings, row.id, client=client)
    assert row.status == "succeeded" and row.note_key == "NOTE"
    assert [key for key, _ in library.writes] == ["PARENT", "REASON", "NOTE", "NOTE"]
    assert library.writes[2] == library.writes[3]
    assert library.writes[0][1] != library.writes[1][1]
    events = session.scalars(select(ProfileEvent)).all()
    if trigger == "auto":
        assert events == [] and not row.feedback_recorded
    else:
        assert len(events) == 1 and events[0].event_type == "zotero_saved"
        assert member.profile_data["inferred"]["directions"] == [{"name": "ML", "weight": 0.4}]
        assert row.feedback_recorded
        record_property(
            "export",
            dict(
                destination=settings.zotero_default_collection_key,
                writes=[key for key, _ in library.writes],
                status=row.status,
                parent=row.item_key,
                note=row.note_key,
                event=events[0].event_type,
                event_count=len(events),
                weight=member.profile_data["inferred"]["directions"][0]["weight"],
            ),
        )


def test_settings_and_destination(session):
    settings = config("web")
    library = Library("web")
    client = ZoteroClient(settings, http_client=http_client(library))
    member = MemberProfile(open_id="reader")
    session.add(member)
    session.flush()

    def save(**kwargs):
        return update_settings_payload(session, settings, member.id, client=client, **kwargs)

    library.write_access = False
    with pytest.raises(ZoteroClientError) as denied:
        save(auto_export_must_read=True)
    assert denied.value.code == "no_write_permission"
    library.write_access = True
    with pytest.raises(ZoteroClientError) as invalid:
        save(default_collection_key="missing")
    assert invalid.value.code == "collection_not_found"
    saved = save(default_collection_key="B", auto_export_must_read=True)
    assert saved["default_collection_key"] == "B" and saved["auto_export_must_read"]
    payload = get_collections_payload(
        session, settings, member.id, page=2, page_size=1, client=client
    )
    assert payload["total"] == 2 and payload["items"][0]["path"] == "AI / Read"
    assert "secret" not in str([saved, payload, get_settings_payload(session, settings, member.id)])
    disabled = ZoteroClient(config("disabled")).list_collections()
    assert disabled == {
        "mode": "disabled",
        "library_id": "",
        "authorized": False,
        "can_write": False,
        "reason_code": "zotero_disabled",
        "items": [],
    }


def test_lost_child_receipt_reconciles_without_second_note():
    stored = {}

    def transport(req):
        if req.method == "POST":
            (data,) = json.loads(req.content)
            assert data["version"] == 0 and len(data["key"]) == 8
            if stored:
                assert stored == data
                return httpx.Response(412)
            stored.update(data)
            raise httpx.ReadTimeout("response lost")
        assert req.url.path.endswith("/items/" + stored["key"])
        return httpx.Response(200, json={"data": stored})

    client = ZoteroClient(config("web"), http_client=http_client(transport))
    args = dict(parent_item_key="PARENT", note_html="<p>Note</p>", write_token="repeat")
    with pytest.raises(ZoteroClientError) as error:
        client.create_child_note(**args)
    assert error.value.code == "upstream_error" and error.value.retryable
    assert client.create_child_note(**args) == stored["key"]


def test_readback_retry_preserves_both_receipts(session, paper):
    settings = config("web")
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    library = Library("web")
    missing = True

    def transport(req):
        if missing and req.method == "GET" and req.url.path.endswith("/items/NOTE"):
            return httpx.Response(404)
        return library(req)

    client = ZoteroClient(settings, http_client=http_client(transport))
    row, _ = enqueue_paper_export(
        session,
        settings,
        member_profile_id=member.id,
        paper=paper,
        decision_snapshot=None,
        client=client,
    )
    execute_zotero_export(session, settings, row.id, client=client)
    assert (row.status, row.item_key, row.note_key) == ("partial", "PARENT", "NOTE")
    assert row.error_code == "readback_mismatch" and not row.feedback_recorded
    assert not session.scalars(select(ProfileEvent)).all()
    missing = False
    execute_zotero_export(session, settings, row.id, client=client)
    assert row.status == "succeeded" and row.feedback_recorded
    assert len(library.writes) == 3


def test_paired_notes_reuse_parent_and_edited_note_in_another_collection(session, paper):
    settings = config("web")
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    library = Library("web")
    client = ZoteroClient(settings, http_client=http_client(library))
    options = dict(member_profile_id=member.id, paper=paper, decision_snapshot=None, client=client)
    first, _ = enqueue_paper_export(session, settings, **options, collection_key="AI")
    execute_zotero_export(session, settings, first.id, client=client)
    assert first.status == "succeeded"
    library.items["NOTE"]["data"]["note"] = "<p>手工补充的阅读心得</p>"
    second, _ = enqueue_paper_export(session, settings, **options, collection_key="B")
    execute_zotero_export(session, settings, second.id, client=client)
    assert second.status == "succeeded"
    assert (second.item_key, second.note_key, second.recommendation_note_key) == (
        "PARENT", "NOTE", "REASON",
    )
    assert len(library.writes) == 3
    assert library.items["PARENT"]["data"]["collections"] == ["AI", "B"]
    assert library.items["NOTE"]["data"]["note"] == "<p>手工补充的阅读心得</p>"


class PdfLibrary(Library):
    def __init__(self, mode):
        super().__init__(mode)
        self.uploads = 0
        self.md5 = ""
        self.fail_transfer = False
        self.replace_url = ""

    def __call__(self, req):
        path = req.url.path
        if path.endswith("/upload-test"):
            self.uploads += 1
            assert not req.headers.get("Zotero-API-Key")
            assert not req.headers.get("Zotero-Server-ID")
            if self.fail_transfer:
                return httpx.Response(503)
            body = req.content
            if self.mode == "web":
                body = body.removeprefix(b"prefix").removesuffix(b"suffix")
            assert hashlib.md5(body, usedforsecurity=False).hexdigest() == self.md5
            return httpx.Response(201)
        if req.method == "POST" and path.endswith("/file"):
            assert req.headers["If-None-Match"] == "*"
            assert req.headers["Zotero-API-Key"] == (
                "local-secret" if self.mode == "local" else "web-secret"
            )
            data = parse_qs(req.content.decode())
            if data.get("upload"):
                assert data["upload"] == ["upload-test"]
                self.items["PDF"]["data"]["md5"] = self.md5
                return httpx.Response(204)
            self.md5 = data["md5"][0]
            target = (
                "http://127.0.0.1:23119/api/local/uploads/upload-test"
                if self.mode == "local" else "https://s3.amazonaws.com/zotero/upload-test"
            )
            return httpx.Response(200, json={
                "url": self.replace_url or target, "uploadKey": "upload-test",
                "contentType": "application/octet-stream",
                "prefix": "" if self.mode == "local" else "prefix",
                "suffix": "" if self.mode == "local" else "suffix",
            })
        if req.method == "POST" and path.endswith("/items"):
            (data,) = json.loads(req.content)
            if data["itemType"] == "attachment":
                self.writes.append(("PDF", req.headers["Zotero-Write-Token"]))
                self.items["PDF"] = {"key": "PDF", "version": 4, "data": data}
                return httpx.Response(200, json={"successful": {"0": self.items["PDF"]}})
        return super().__call__(req)


@pytest.mark.parametrize("mode", ["local", "web"])
def test_pdf_upload_is_a_stored_child_and_checks_remote_hash(mode):
    target = PdfLibrary(mode)
    client = ZoteroClient(
        config(mode), local_api_key="local-secret", local_server_id="server",
        http_client=http_client(target),
    )
    body = b"%PDF-1.7\nsynthetic"
    checksum = hashlib.md5(body, usedforsecurity=False).hexdigest()
    source_url = "https://arxiv.org/pdf/2401.00001"
    item = client.ensure_pdf_attachment(
        parent_item_key="PARENT", source_url=source_url, write_token="pdf",
    )
    assert target.items[item]["data"]["linkMode"] == "imported_url"
    assert target.items[item]["data"]["title"] == PDF_TITLE
    client.upload_pdf(key=item, parent_item_key="PARENT", body=body, checksum=checksum)
    client.upload_pdf(key=item, parent_item_key="PARENT", body=body, checksum=checksum)
    assert target.uploads == 1
    assert client.find_stored_pdf("PARENT", source_urls={source_url}) == (item, checksum)


def test_pdf_upload_rejects_an_unrelated_target():
    target = PdfLibrary("local")
    target.replace_url = "http://example.invalid/api/local/uploads/upload-test"
    client = ZoteroClient(
        config("local"), local_api_key="local-secret", local_server_id="server",
        http_client=http_client(target),
    )
    body = b"%PDF-1.7\nsynthetic"
    checksum = hashlib.md5(body, usedforsecurity=False).hexdigest()
    key = client.ensure_pdf_attachment(
        parent_item_key="PARENT", source_url="", write_token="pdf",
    )
    with pytest.raises(ZoteroClientError, match="有效的 PDF 上传地址"):
        client.upload_pdf(key=key, parent_item_key="PARENT", body=body, checksum=checksum)
    assert target.uploads == 0


def test_pdf_upload_accepts_zotero_attachment_proxy_and_exists_response():
    # Official Zotero CN attachment proxy host (files.zotero.net) must be accepted in web mode.
    target = PdfLibrary("web")
    target.replace_url = "https://files.zotero.net/eyJleHBpcmVzIjoxfQ/deadbeef/upload-test"
    client = ZoteroClient(config("web"), http_client=http_client(target))
    body = b"%PDF-1.7\nsynthetic"
    checksum = hashlib.md5(body, usedforsecurity=False).hexdigest()
    key = client.ensure_pdf_attachment(
        parent_item_key="PARENT",
        source_url="https://arxiv.org/pdf/2612.12493.pdf",
        write_token="p1",
    )
    client.upload_pdf(key=key, parent_item_key="PARENT", body=body, checksum=checksum)
    assert target.uploads == 1

    # Server returning {"exists": 1} skips binary upload and passes readback.
    exists_calls = 0

    def exists_handler(req: httpx.Request) -> httpx.Response:
        nonlocal exists_calls
        if req.method == "POST" and req.url.path.endswith("/file"):
            exists_calls += 1
            return httpx.Response(200, json={"exists": 1})
        if req.method == "GET" and req.url.path.endswith("/items/EXISTPDF"):
            return httpx.Response(
                200,
                json={
                    "key": "EXISTPDF",
                    "version": 5,
                    "data": {
                        "itemType": "attachment",
                        "parentItem": "PARENT",
                        "linkMode": "imported_url",
                        "contentType": "application/pdf",
                        "md5": checksum if exists_calls > 0 else "",
                    },
                },
            )
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    exists_client = ZoteroClient(config("web"), http_client=http_client(exists_handler))
    exists_client.upload_pdf(key="EXISTPDF", parent_item_key="PARENT", body=body, checksum=checksum)
    assert exists_calls == 1

    # Arbitrary non-Zotero hosts and non-HTTPS schemes must still be rejected.
    for bad in (
        "https://evil.example/upload-test",
        "http://files.zotero.net/payload/sig/upload-test",
        "https://files.zotero.net:8443/payload/sig/upload-test",
        "https://user:pass@files.zotero.net/payload/sig/upload-test",
    ):
        bad_target = PdfLibrary("web")
        bad_target.replace_url = bad
        bad_client = ZoteroClient(config("web"), http_client=http_client(bad_target))
        bad_key = bad_client.ensure_pdf_attachment(
            parent_item_key="PARENT", source_url="", write_token="bad",
        )
        with pytest.raises(ZoteroClientError, match="有效的 PDF 上传地址"):
            bad_client.upload_pdf(
                key=bad_key, parent_item_key="PARENT", body=body, checksum=checksum,
            )
        assert bad_target.uploads == 0



def test_pdf_only_retry_preserves_already_written_notes(session, paper, monkeypatch):
    settings = config("web")
    remote = PdfLibrary("web")
    client = ZoteroClient(settings, http_client=http_client(remote))
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    monkeypatch.setattr(
        zotero_attachment, "resolve_export_pdf",
        lambda *_: (b"%PDF-1.7\nsynthetic", "https://arxiv.org/pdf/2401.00001"),
    )
    options = dict(member_profile_id=member.id, paper=paper, decision_snapshot=None, client=client)
    export, _ = enqueue_paper_export(session, settings, **options)
    remote.fail_transfer = True
    execute_zotero_export(session, settings, export.id, client=client)
    assert (export.status, export.note_key, export.recommendation_note_key, export.pdf_status) == (
        "partial", "NOTE", "REASON", "failed"
    )
    assert export.feedback_recorded
    remote.fail_transfer = False
    assert enqueue_paper_export(session, settings, **options) == (export, True)
    execute_zotero_export(session, settings, export.id, client=client)
    assert export.status == "succeeded" and export.pdf_status == "saved"
    assert [key for key, _ in remote.writes] == ["PARENT", "PDF", "REASON", "NOTE"]
    assert enqueue_paper_export(session, settings, **options) == (export, False)


def test_expired_zotero_job_requeues_the_same_receipt(session, paper):
    settings = config("web")
    client = ZoteroClient(settings, http_client=http_client(Library("web")))
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    options = dict(member_profile_id=member.id, paper=paper, decision_snapshot=None, client=client)
    export, _ = enqueue_paper_export(session, settings, **options)
    export.status = "running"
    export.updated_at = datetime.now(UTC) - timedelta(hours=1)
    session.commit()
    assert export_payload(export)["status"] == "failed"
    assert export_payload(export)["retryable"]
    assert enqueue_paper_export(session, settings, **options) == (export, True)
    assert export.status == "queued"
    assert enqueue_paper_export(session, settings, **options) == (export, False)


@pytest.mark.parametrize(("has_pdf", "user_edited"), [(False, False), (True, False), (True, True)])
def test_legacy_export_upgrades_notes_and_reuses_pdf(
    session, paper, monkeypatch, has_pdf, user_edited,
):
    settings = config("web")
    remote = PdfLibrary("web")
    client = ZoteroClient(settings, http_client=http_client(remote))
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    old_html = "<p>Old generated note: exact_match</p>"
    zotero_html = "<p>My original note.</p>" if user_edited else old_html
    body = b"%PDF-1.7\nsynthetic"
    checksum = hashlib.md5(body, usedforsecurity=False).hexdigest()
    remote.items.update({
        "PARENT": {"key": "PARENT", "version": 3, "data": {"collections": ["AI"]}},
        "LEGACY": {"key": "LEGACY", "version": 3, "data": {
            "itemType": "note", "parentItem": "PARENT", "note": zotero_html,
        }},
    })
    if has_pdf:
        remote.items["PDF"] = {"key": "PDF", "version": 3, "data": {
            "itemType": "attachment", "parentItem": "PARENT", "linkMode": "imported_url",
            "contentType": "application/pdf", "md5": checksum,
        }}
    old = ZoteroExport(
        member_profile_id=member.id, paper_id=paper.id, mode="web", library_id="123",
        collection_key="AI", dedupe_key="legacy", item_key="PARENT", note_key="LEGACY",
        status="succeeded", note_html=old_html,
        pdf_status="saved" if has_pdf else None,
        pdf_attachment_key="PDF" if has_pdf else None, pdf_md5=checksum if has_pdf else None,
    )
    session.add(old)
    session.commit()
    monkeypatch.setattr(
        zotero_attachment, "resolve_export_pdf",
        lambda *_: (body, "https://arxiv.org/pdf/2401.00001"),
    )
    options = dict(member_profile_id=member.id, paper=paper, decision_snapshot=None, client=client)
    queued, created = enqueue_paper_export(session, settings, **options)
    assert queued.id == old.id and created
    execute_zotero_export(session, settings, queued.id, client=client)
    assert queued.status == "succeeded" and queued.pdf_status == "saved"
    assert queued.pdf_attachment_key == "PDF" and queued.recommendation_note_key == "REASON"
    assert export_payload(queued)["notes_expected"] == 2
    reading_key = "NOTE" if user_edited else "LEGACY"
    assert queued.note_key == reading_key
    reading = remote.items[reading_key]["data"]["note"]
    assert reading.startswith("<h1>阅读笔记</h1>") and "论文摘要" in reading
    assert "待全文核对" not in reading
    assert "exact_match" not in reading
    assert queued.note_context["legacy_note"]["html"] == old_html
    if user_edited:
        assert remote.items["LEGACY"]["data"]["note"] == zotero_html
    expected_writes = ([] if has_pdf else ["PDF"]) + ["REASON"] + (["NOTE"] if user_edited else [])
    assert [key for key, _ in remote.writes] == expected_writes
    assert remote.uploads == (0 if has_pdf else 1)
    assert enqueue_paper_export(session, settings, **options) == (queued, False)


def test_retried_note_upgrade_recognizes_zotero_serialization():
    library = Library("web")
    library.items["LEGACY"] = {"version": 3, "data": {
        "itemType": "note", "parentItem": "PARENT",
        "note": '<div data-schema-version="9"><h2>Motivation &amp; Gap</h2>\n'
                '<p><a href="https://example.org" rel="noopener noreferrer nofollow">Paper</a></p>'
                "\n</div>",
    }}
    library.patch_status = 412
    client = ZoteroClient(config("web"), http_client=http_client(library))
    assert client.update_generated_child_note(
        key="LEGACY", parent_item_key="PARENT", original_html="<p>Old note</p>",
        note_html='<h2>Motivation & Gap</h2><p><a href="https://example.org">Paper</a></p>',
    )


def test_direction_rule_only_archives_the_matching_confirmed_version(paper, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.core.workspace_settings import write_workspace_preferences
    from app.services import zotero_export

    settings = config("web").model_copy(update={
        "single_user_mode": True, "desktop_managed": True, "workspace_settings_dir": tmp_path,
    })
    write_workspace_preferences(settings, "desktop_delivery", {"archive_rule": {
        "direction_id": 7, "mode": "web", "library_id": "123", "collection_key": "B",
    }})
    snapshots = {"decision_snapshot": {"deliverable": True, "decision": {
        "tier": "must_read", "critic_passed": True,
    }}}
    matching = SimpleNamespace(
        id=1, member_profile_id=1, combined_evidence=snapshots,
        direction_evidence=[{"direction_id": 7, "version_id": 11, "score": 88}],
    )
    outdated = SimpleNamespace(
        id=2, member_profile_id=1, combined_evidence=snapshots,
        direction_evidence=[{"direction_id": 7, "version_id": 9, "score": 91}],
    )
    db = Mock()
    db.get.return_value = SimpleNamespace(archived_at=None, active_version_id=11)
    db.execute.return_value = [(matching, paper), (outdated, paper)]
    client = ZoteroClient(settings, http_client=http_client(Library("web")))
    persist = Mock(return_value=(SimpleNamespace(id="selected"), True))
    queue = Mock(return_value=persist)
    monkeypatch.setattr(zotero_export, "_prepare_paper_export", queue)
    assert zotero_export.enqueue_auto_must_read_exports(
        db, settings, job_id="scan", client=client,
    ) == ["selected"]
    assert queue.call_count == 1
    persist.assert_called_once_with()
    assert queue.call_args.kwargs["collection_key"] == "B"
    assert queue.call_args.kwargs["recommendation"] is matching

def test_pdf_upload_checks_the_peer_before_the_connection_closes(monkeypatch):
    # Regression: reading the peer address after httpx.Client closed raised
    # WinError 10038 and interrupted every real Web-mode PDF upload.
    class Stream:
        def __init__(self) -> None:
            self.closed = False

        def get_extra_info(self, name: str):
            if self.closed:
                raise OSError(10038, "operation on a closed socket")
            return ("52.217.115.50", 443) if name == "server_addr" else None

    stream = Stream()

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            stream.closed = True

        def post(self, url, content, headers):
            request = httpx.Request("POST", url)
            return httpx.Response(201, request=request, extensions={"network_stream": stream})

    monkeypatch.setattr("app.services.zotero_client.httpx.Client", FakeClient)
    client = ZoteroClient(config("web"))
    client._post_pdf_bytes(
        "https://zotero-uploads.s3.amazonaws.com/upload-test", b"%PDF-1.7", "application/pdf"
    )
    assert stream.closed


def test_pdf_upload_tolerates_peer_socket_closed_after_204_empty_response(monkeypatch):
    class AlreadyClosedStream:
        def get_extra_info(self, name: str):
            raise OSError(10038, "socket already closed by server after 204")

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            pass

        def post(self, url, content, headers):
            request = httpx.Request("POST", url)
            return httpx.Response(
                204, request=request, extensions={"network_stream": AlreadyClosedStream()}
            )

    monkeypatch.setattr("app.services.zotero_client.httpx.Client", FakeClient)
    client = ZoteroClient(config("web"))
    client._post_pdf_bytes(
        "https://files.zotero.net/payload/upload-test", b"%PDF-1.7", "application/pdf"
    )


def test_non_retryable_pdf_upload_cleans_up_orphan_and_marks_partial(session, paper, monkeypatch):
    settings = config("web")
    deleted_keys: list[str] = []

    class QuotaLibrary(PdfLibrary):
        def __call__(self, req):
            if req.method == "DELETE" and "/items/" in req.url.path:
                key = req.url.path.rsplit("/", 1)[-1]
                deleted_keys.append(key)
                self.items.pop(key, None)
                return httpx.Response(204)
            if req.method == "POST" and req.url.path.endswith("/file"):
                return httpx.Response(413)
            return super().__call__(req)

    remote = QuotaLibrary("web")
    client = ZoteroClient(settings, http_client=http_client(remote))
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    monkeypatch.setattr(
        zotero_attachment,
        "resolve_export_pdf",
        lambda *_: (b"%PDF-1.7\nsynthetic", "https://arxiv.org/pdf/2401.00001"),
    )
    export, _ = enqueue_paper_export(
        session,
        settings,
        member_profile_id=member.id,
        paper=paper,
        decision_snapshot=None,
        client=client,
    )
    session.commit()
    execute_zotero_export(session, settings, export.id, client=client)
    assert export.status == "partial"
    assert export.retryable is True
    assert export.pdf_status == "failed"
    assert export.pdf_attachment_key is None
    assert deleted_keys == ["PDF"]
    assert "PDF" not in remote.items


def test_web_pdf_strategies_linked_url_and_skip(session, paper):
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()

    # Strategy: linked_url creates a clickable linked_url attachment without uploading bytes.
    remote = PdfLibrary("web")
    linked_settings = config("web").model_copy(update={"zotero_web_pdf_strategy": "linked_url"})
    client = ZoteroClient(linked_settings, http_client=http_client(remote))
    export, _ = enqueue_paper_export(
        session,
        linked_settings,
        member_profile_id=member.id,
        paper=paper,
        decision_snapshot=None,
        client=client,
    )
    session.commit()
    execute_zotero_export(session, linked_settings, export.id, client=client)
    assert export.status == "succeeded"
    assert export.pdf_status == "saved"
    assert export.pdf_attachment_key == "PDF"
    assert remote.items["PDF"]["data"]["linkMode"] == "linked_url"
    assert remote.uploads == 0

    # Strategy: skip records pdf_status="skipped" and writes no attachment at all.
    paper2 = Paper(
        source="arxiv",
        external_id="2501.99999v1",
        title="Skip PDF Study",
        abstract="Abstract 2",
        authors=["Bob"],
        categories=["ML"],
        published_at=datetime(2026, 10, 2, tzinfo=UTC),
        url="https://arxiv.org/abs/2501.99999",
    )
    session.add(paper2)
    session.flush()
    skip_remote = PdfLibrary("web")
    skip_settings = config("web").model_copy(update={"zotero_web_pdf_strategy": "skip"})
    skip_client = ZoteroClient(skip_settings, http_client=http_client(skip_remote))
    export2, _ = enqueue_paper_export(
        session,
        skip_settings,
        member_profile_id=member.id,
        paper=paper2,
        decision_snapshot=None,
        client=skip_client,
    )
    session.commit()
    execute_zotero_export(session, skip_settings, export2.id, client=skip_client)
    assert export2.status == "succeeded"
    assert export2.pdf_status == "skipped"
    assert export2.pdf_attachment_key is None
    assert "PDF" not in skip_remote.items


def test_outdated_reading_v2_empty_note_upgrades_in_place_on_manual_reexport(session, paper):
    settings = config("web")
    remote = Library("web")
    client = ZoteroClient(settings, http_client=http_client(remote))
    member = MemberProfile(open_id="reader")
    session.add_all([paper, member])
    session.flush()
    old_v2_html = "<h1>阅读笔记</h1><p>待全文核对</p>"
    remote.items.update(
        {
            "PARENT": {"key": "PARENT", "version": 2, "data": {"collections": ["AI"]}},
            "OLDNOTE": {
                "key": "OLDNOTE",
                "version": 3,
                "data": {"itemType": "note", "parentItem": "PARENT", "note": old_v2_html},
            },
            "REASON": {
                "key": "REASON",
                "version": 2,
                "data": {
                    "itemType": "note",
                    "parentItem": "PARENT",
                    "note": "<h1>推荐理由</h1><p>该次推荐暂无可用理由。</p>",
                },
            },
        }
    )
    old = ZoteroExport(
        member_profile_id=member.id,
        paper_id=paper.id,
        mode="web",
        library_id="123",
        collection_key="AI",
        dedupe_key="old-v2-dedupe",
        note_version="reading-v2-deadbeef",
        note_context={"title": paper.title, "has_fulltext": False},
        item_key="PARENT",
        note_key="OLDNOTE",
        recommendation_note_key="REASON",
        note_html=old_v2_html,
        status="succeeded",
        pdf_status="unavailable",
    )
    session.add(old)
    session.commit()
    assert export_payload(old)["note_upgrade_available"] is True

    queued, created = enqueue_paper_export(
        session,
        settings,
        member_profile_id=member.id,
        paper=paper,
        decision_snapshot={"decision": {"summary_zh": "新的中文核心摘要。"}},
        client=client,
    )
    assert queued.id == old.id and created
    execute_zotero_export(session, settings, queued.id, client=client)
    assert queued.status == "succeeded"
    assert queued.note_key == "OLDNOTE"
    assert export_payload(queued)["note_upgrade_available"] is False
    updated_note = remote.items["OLDNOTE"]["data"]["note"]
    assert "新的中文核心摘要。" in updated_note
    assert "待全文核对" not in updated_note


def test_collections_cache_and_status_endpoint(session, monkeypatch):
    from app.services.zotero_export import clear_collections_cache, get_status_payload

    clear_collections_cache()
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        if req.url.path == "/keys/current":
            calls += 1
            return httpx.Response(
                200,
                json={"userID": 123, "access": {"user": {"library": True, "write": True}}},
            )
        if req.url.path == "/users/123/collections":
            return httpx.Response(200, json=[collection("AI", "AI")])
        raise AssertionError(f"Unexpected {req.method} {req.url}")

    settings = config("web")
    member = MemberProfile(open_id="reader")
    session.add(member)
    session.flush()
    with http_client(handler) as http:
        monkeypatch.setattr(
            "app.services.zotero_export.ZoteroClient",
            lambda s, **kw: ZoteroClient(s, http_client=http, **kw),
        )
        first = get_status_payload(session, settings, member.id)
        second = get_status_payload(session, settings, member.id)
        assert first["can_write"] and second["can_write"] and first["total"] == 1
        assert calls == 1  # Second status check hits TTL cache instead of api.zotero.org!
        refreshed = get_status_payload(session, settings, member.id, refresh=True)
        assert refreshed["can_write"] and calls == 2
    clear_collections_cache()


def test_collections_cache_isolates_different_api_keys_and_strategy_fallback(session, monkeypatch):
    from app.services.zotero_export import clear_collections_cache, get_collections_payload

    clear_collections_cache()
    seen_keys: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        key = req.headers.get("Zotero-API-Key", "")
        if req.url.path == "/keys/current":
            seen_keys.append(key)
            return httpx.Response(
                200,
                json={"userID": 123, "access": {"user": {"library": True, "write": True}}},
            )
        if req.url.path == "/users/123/collections":
            return httpx.Response(200, json=[collection(key[:4].upper(), f"Col-{key}")])
        raise AssertionError(f"Unexpected {req.method} {req.url}")

    member = MemberProfile(open_id="reader-keys")
    session.add(member)
    session.flush()
    settings_a = config("web").model_copy(update={"zotero_api_key": SecretStr("key-alpha-111")})
    settings_b = config("web").model_copy(update={"zotero_api_key": SecretStr("key-bravo-222")})
    with http_client(handler) as http:
        monkeypatch.setattr(
            "app.services.zotero_export.ZoteroClient",
            lambda s, **kw: ZoteroClient(s, http_client=http, **kw),
        )
        res_a = get_collections_payload(session, settings_a, member.id)
        res_b = get_collections_payload(session, settings_b, member.id)
        assert res_a["items"][0]["name"] == "Col-key-alpha-111"
        assert res_b["items"][0]["name"] == "Col-key-bravo-222"
        assert seen_keys == ["key-alpha-111", "key-bravo-222"]

    # Defensive fallback: unexpected strategy never raises KeyError.
    corrupt_settings = config("web").model_copy(
        update={"zotero_web_pdf_strategy": "unexpected_value"}
    )
    payload = get_settings_payload(session, corrupt_settings, member.id)
    assert payload["external_transfer_notice"]
    clear_collections_cache()


def test_zotero_for_update_never_holds_outbound_http_calls(session, paper, monkeypatch):
    from sqlalchemy import event

    from app.services import zotero_export

    member = MemberProfile(open_id="reader-lock-order")
    session.add_all([member, paper])
    session.flush()

    events: list[str] = []
    bind = session.get_bind()

    def before_cursor_execute(_conn, _cursor, statement, _params, _ctx, _executemany):
        if "member_profiles" in statement and "FOR UPDATE" in statement.upper():
            events.append("for_update")

    # SQLite omits FOR UPDATE in SQL, so also wrap session.execute to detect with_for_update().
    real_execute = session.execute

    def tracked_execute(stmt, *args, **kwargs):
        if getattr(stmt, "_for_update_arg", None) is not None:
            events.append("for_update")
        return real_execute(stmt, *args, **kwargs)

    monkeypatch.setattr(session, "execute", tracked_execute)
    event.listen(bind, "before_cursor_execute", before_cursor_execute)

    settings = config("web")
    remote = Library("web")
    with http_client(remote) as http:
        client = ZoteroClient(settings, http_client=http)
        real_dest = zotero_export._destination

        def tracked_dest(c, k):
            events.append("http_destination")
            return real_dest(c, k)

        monkeypatch.setattr(zotero_export, "_destination", tracked_dest)

        # 1. update_settings_payload runs _destination BEFORE FOR UPDATE.
        events.clear()
        update_settings_payload(
            session,
            settings,
            member.id,
            default_collection_key="AI",
            auto_export_must_read=True,
            client=client,
        )
        assert events.index("http_destination") < events.index("for_update")

        # 2. enqueue_paper_export runs _destination BEFORE FOR UPDATE.
        events.clear()
        row, created = enqueue_paper_export(
            session,
            settings,
            member_profile_id=member.id,
            paper=paper,
            decision_snapshot=None,
            client=client,
        )
        assert created
        assert events.index("http_destination") < events.index("for_update")

        # 3. Re-enqueueing a succeeded export probes remote PDF BEFORE FOR UPDATE.
        row.status = "succeeded"
        row.item_key = "PARENT"
        row.note_key = "NOTE"
        row.recommendation_note_key = "REASON"
        row.pdf_status = "saved"
        row.pdf_attachment_key = "PDFKEY"
        row.pdf_md5 = "deadbeef"
        session.flush()

        def tracked_stored_pdf(*_args, **_kwargs) -> bool:
            events.append("http_pdf_probe")
            return True

        monkeypatch.setattr(client, "stored_pdf_matches", tracked_stored_pdf)
        events.clear()
        again, created_again = enqueue_paper_export(
            session,
            settings,
            member_profile_id=member.id,
            paper=paper,
            decision_snapshot=None,
            client=client,
        )
        assert again.id == row.id and not created_again
        assert events.index("http_destination") < events.index("for_update")
        assert events.index("http_pdf_probe") < events.index("for_update")

    event.remove(bind, "before_cursor_execute", before_cursor_execute)


def test_ensure_parent_in_collection_uses_deterministic_key_and_recovers_on_412(paper):
    from app.services.zotero_client import _client_item_key

    # 1. Live matching parent at client key -> PATCHes collection without duplicate POST.
    token_live = "parent-live-token"
    live_key = _client_item_key(token_live)
    patched: list[tuple[str, dict]] = []
    live_item = {
        "key": live_key,
        "version": 7,
        "data": {
            "itemType": "preprint",
            "DOI": "10.1234/abc",
            "collections": ["OLD"],
        },
    }

    def live_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/items/top"):
            return httpx.Response(200, json=[])
        if req.method == "POST" and req.url.path.endswith("/items"):
            (body,) = json.loads(req.content)
            assert body["key"] == live_key and body["version"] == 0
            return httpx.Response(412)
        if req.method == "GET" and req.url.path.endswith("/items/" + live_key):
            return httpx.Response(200, json=live_item)
        if req.method == "PATCH" and req.url.path.endswith("/items/" + live_key):
            assert req.headers["If-Unmodified-Since-Version"] == "7"
            patched.append((live_key, json.loads(req.content)))
            return httpx.Response(204)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    client = ZoteroClient(config("web"), http_client=http_client(live_handler))
    assert (
        client.ensure_parent_in_collection(paper=paper, collection_key="AI", write_token=token_live)
        == live_key
    )
    assert patched == [(live_key, {"collections": ["OLD", "AI"]})]

    # 2. Tombstoned/404 client key -> falls back to fresh write token without key/version.
    token_dead = "parent-dead-token"
    dead_key = _client_item_key(token_dead)
    posts: list[tuple[dict, str]] = []

    def tombstone_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/items/top"):
            return httpx.Response(200, json=[])
        if req.method == "POST" and req.url.path.endswith("/items"):
            (body,) = json.loads(req.content)
            posts.append((body, req.headers["Zotero-Write-Token"]))
            if len(posts) == 1:
                assert body["key"] == dead_key and body["version"] == 0
                return httpx.Response(412)
            assert "key" not in body and "version" not in body
            return httpx.Response(
                200, json={"successful": {"0": {"key": "SRVPARENT", "data": body}}, "failed": {}}
            )
        if req.method == "GET" and req.url.path.endswith("/items/" + dead_key):
            return httpx.Response(404)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    tombstone_client = ZoteroClient(config("web"), http_client=http_client(tombstone_handler))
    assert (
        tombstone_client.ensure_parent_in_collection(
            paper=paper, collection_key="AI", write_token=token_dead
        )
        == "SRVPARENT"
    )
    assert len(posts) == 2 and posts[0][1] != posts[1][1]


def test_find_existing_parent_probes_all_three_identifiers(paper):
    queries: list[str] = []
    match_item = {
        "key": "FOUND3",
        "version": 1,
        "data": {"itemType": "preprint", "DOI": "10.1234/abc", "collections": ["AI"]},
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/items/top"):
            q = req.url.params.get("q")
            if q is not None:
                queries.append(q)
                return httpx.Response(200, json=[match_item] if len(queries) == 3 else [])
            return httpx.Response(200, json=[])
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    client = ZoteroClient(config("web"), http_client=http_client(handler))
    found = client.find_existing_parent(normalize_paper_identifiers(paper), title=paper.title)
    assert found is not None and found["key"] == "FOUND3"
    assert queries == ["10.1234/abc", "2501.12345", paper.title]


def test_manual_upgrade_rewrites_recommendation_note_when_reason_changes(session, paper):
    settings = config("web")
    remote = Library("web")
    client = ZoteroClient(settings, http_client=http_client(remote))
    member = MemberProfile(open_id="reader-upgrade-reason")
    session.add_all([paper, member])
    session.flush()

    old_reading = "<h1>阅读笔记</h1><p>旧版阅读笔记</p>"
    old_reason = "<h1>推荐理由</h1><p>旧版推荐理由</p>"
    remote.items.update(
        {
            "PARENT": {"key": "PARENT", "version": 3, "data": {"collections": ["AI"]}},
            "OLDNOTE": {
                "key": "OLDNOTE",
                "version": 3,
                "data": {"itemType": "note", "parentItem": "PARENT", "note": old_reading},
            },
            "REASON": {
                "key": "REASON",
                "version": 3,
                "data": {"itemType": "note", "parentItem": "PARENT", "note": old_reason},
            },
        }
    )
    old = ZoteroExport(
        member_profile_id=member.id,
        paper_id=paper.id,
        mode="web",
        library_id="123",
        collection_key="AI",
        dedupe_key="old-reason-dedupe",
        note_version="reading-v2-old",
        note_context={"title": paper.title, "has_fulltext": False},
        item_key="PARENT",
        note_key="OLDNOTE",
        note_html=old_reading,
        recommendation_note_key="REASON",
        recommendation_note_html=old_reason,
        status="succeeded",
        pdf_status="unavailable",
    )
    session.add(old)
    session.commit()

    queued, created = enqueue_paper_export(
        session,
        settings,
        member_profile_id=member.id,
        paper=paper,
        decision_snapshot={
            "decision": {"must_read_reason": "新版强相关理由：提出关键稀疏注意力机制。"}
        },
        client=client,
    )
    assert queued.id == old.id and created
    assert queued.recommendation_note_key is None
    execute_zotero_export(session, settings, queued.id, client=client)
    assert queued.status == "succeeded"
    assert queued.recommendation_note_key == "REASON"
    assert "新版强相关理由" in remote.items["REASON"]["data"]["note"]


