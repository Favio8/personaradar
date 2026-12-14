"""Regression tests for P1-13 Zotero tombstoned PDF attachment recovery."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Paper
from app.db.models_zotero import ZoteroExport
from app.services import zotero_attachment
from app.services.zotero_attempt import ExportAttempt
from app.services.zotero_client import PDF_TITLE, ZoteroClient, ZoteroClientError


def _web_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "zotero_mode": "web",
        "zotero_library_id": "123",
        "zotero_api_key": SecretStr("web-secret"),
        "zotero_default_collection_key": "AI",
        "zotero_web_pdf_strategy": "zotero_storage",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)  # type: ignore[arg-type]


@pytest.fixture
def db_session():
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (Paper, ZoteroExport):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    Table("member_profiles", meta, Column("id", Integer, primary_key=True))
    meta.create_all(engine)
    try:
        with Session(engine, autoflush=False) as session:
            yield session
    finally:
        engine.dispose()


def _make_paper() -> Paper:
    return Paper(
        source="arxiv",
        external_id="2601.12345",
        title="Tombstone Recovery Study",
        abstract="Abstract",
        authors=["Ada Lovelace"],
        categories=["cs.AI"],
        published_at=datetime(2026, 1, 15, tzinfo=UTC),
        url="https://arxiv.org/abs/2601.12345",
    )


class _TombstoneZoteroServer:
    """Simulates Zotero's real behavior: deleted keys stay tombstoned and 412 on recreate."""

    def __init__(self, *, fail_upload_once: bool = True) -> None:
        self.items: dict[str, dict[str, object]] = {
            "PARENT": {"key": "PARENT", "version": 1, "data": {"collections": ["AI"]}}
        }
        self.tombstones: set[str] = set()
        self.fail_upload = fail_upload_once
        self.created_keys: list[str] = []
        self.write_tokens: list[str] = []
        self._server_seq = 0
        self._md5 = ""

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if req.method == "GET" and path.endswith("/children"):
            parent = path.split("/")[-2]
            children = [
                item
                for item in self.items.values()
                if isinstance(item.get("data"), dict)
                and item["data"].get("parentItem") == parent
            ]
            return httpx.Response(200, json=children)
        if req.method == "POST" and path.endswith("/items"):
            (data,) = json.loads(req.content)
            token = req.headers["Zotero-Write-Token"]
            self.write_tokens.append(token)
            key = data.get("key")
            if key is not None:
                if key in self.tombstones or key in self.items:
                    return httpx.Response(412)
            else:
                self._server_seq += 1
                key = f"SRV{self._server_seq:05d}"
            self.created_keys.append(key)
            self.items[key] = {"key": key, "version": 2, "data": data}
            return httpx.Response(200, json={"successful": {"0": self.items[key]}, "failed": {}})
        if req.method == "DELETE" and "/items/" in path:
            key = path.rsplit("/", 1)[-1]
            self.items.pop(key, None)
            self.tombstones.add(key)
            return httpx.Response(204)
        if req.method == "POST" and path.endswith("/file"):
            if self.fail_upload:
                return httpx.Response(413)
            key = path.split("/")[-2]
            from urllib.parse import parse_qs

            form = parse_qs(req.content.decode())
            if form.get("upload"):
                item_data = self.items[key]["data"]
                assert isinstance(item_data, dict)
                item_data["md5"] = self._md5
                return httpx.Response(204)
            self._md5 = form["md5"][0]
            return httpx.Response(
                200,
                json={
                    "url": "https://files.zotero.net/upload-test",
                    "uploadKey": "upload-test",
                    "contentType": "application/octet-stream",
                    "prefix": "",
                    "suffix": "",
                },
            )
        if req.method == "POST" and path.endswith("/upload-test"):
            return httpx.Response(201)
        if req.method == "GET" and "/items/" in path:
            key = path.rsplit("/", 1)[-1]
            if key in self.items:
                return httpx.Response(200, json=self.items[key])
            return httpx.Response(404)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")


def test_retry_after_quota_cleanup_bumps_nonce_and_avoids_412_wedge(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _make_paper()
    db_session.add(paper)
    db_session.flush()
    row = ZoteroExport(
        member_profile_id=1,
        paper_id=paper.id,
        mode="web",
        library_id="123",
        collection_key="AI",
        dedupe_key="tombstone-test",
        item_key="PARENT",
        note_context={"title": paper.title},
        pdf_status="pending",
        status="running",
    )
    db_session.add(row)
    db_session.commit()

    body = b"%PDF-1.7\nrecovered-bytes"
    monkeypatch.setattr(
        zotero_attachment,
        "resolve_export_pdf",
        lambda *_args: (body, "https://arxiv.org/pdf/2601.12345"),
    )

    server = _TombstoneZoteroServer(fail_upload_once=True)
    settings = _web_settings()
    with httpx.Client(transport=httpx.MockTransport(server)) as http:
        client = ZoteroClient(settings, http_client=http)

        # First attempt hits 413 quota error -> deletes orphan attachment and bumps nonce.
        with pytest.raises(ZoteroClientError):
            zotero_attachment.write_pdf_attachment(
                db_session, settings, client, paper, row, ExportAttempt(row.id, row.updated_at)
            )
        db_session.commit()

        assert row.pdf_status == "failed"
        assert row.pdf_attachment_key is None
        assert row.note_context is not None
        assert row.note_context["pdf_attempt_nonce"] == 1
        assert len(server.tombstones) == 1

        # User frees quota and retries -> nonce generates a fresh key/token and succeeds!
        server.fail_upload = False
        row = zotero_attachment.write_pdf_attachment(
            db_session, settings, client, paper, row, ExportAttempt(row.id, row.updated_at)
        )
        db_session.commit()

        assert row.pdf_status == "saved"
        assert row.pdf_attachment_key is not None
        assert row.pdf_attachment_key not in server.tombstones
        assert len(server.created_keys) == 2
        assert server.created_keys[0] != server.created_keys[1]
        assert server.write_tokens[0] != server.write_tokens[1]


def test_ensure_pdf_attachment_recovers_from_preexisting_tombstone_via_server_key() -> None:
    server = _TombstoneZoteroServer(fail_upload_once=False)
    # Pre-tombstone the deterministic client key before ensure_pdf_attachment runs.
    from app.services.zotero_client import _client_item_key

    tombstoned_key = _client_item_key("same-token")
    server.tombstones.add(tombstoned_key)

    with httpx.Client(transport=httpx.MockTransport(server)) as http:
        client = ZoteroClient(_web_settings(), http_client=http)
        assigned_key = client.ensure_pdf_attachment(
            parent_item_key="PARENT",
            source_url="https://arxiv.org/pdf/2601.12345",
            write_token="same-token",
        )
        assert assigned_key == "SRV00001"
        assert assigned_key != tombstoned_key
        assert server.items[assigned_key]["data"]["title"] == PDF_TITLE  # type: ignore[index]


def test_ensure_pdf_attachment_reuses_live_item_and_raises_on_unrelated_conflict() -> None:
    from app.services.zotero_client import _client_item_key

    existing_key = _client_item_key("tok-1")
    unrelated_key = _client_item_key("tok-2")
    body_md5 = hashlib.md5(b"%PDF-1.7", usedforsecurity=False).hexdigest()
    items = {
        existing_key: {
            "key": existing_key,
            "version": 2,
            "data": {
                "itemType": "attachment",
                "parentItem": "PARENT",
                "linkMode": "imported_url",
                "contentType": "application/pdf",
                "title": PDF_TITLE,
                "md5": body_md5,
            },
        },
        unrelated_key: {
            "key": unrelated_key,
            "version": 2,
            "data": {
                "itemType": "note",
                "parentItem": "OTHER",
                "note": "<p>Unrelated</p>",
            },
        },
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(412)
        key = req.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=items[key]) if key in items else httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = ZoteroClient(_web_settings(), http_client=http)
        assert (
            client.ensure_pdf_attachment(
                parent_item_key="PARENT",
                source_url="https://arxiv.org/pdf/2601.12345",
                write_token="tok-1",
            )
            == existing_key
        )
        with pytest.raises(ZoteroClientError) as err:
            client.ensure_pdf_attachment(
                parent_item_key="PARENT",
                source_url="https://arxiv.org/pdf/2601.12345",
                write_token="tok-2",
            )
        assert err.value.code == "version_conflict"


@pytest.mark.parametrize("limit_code", ["page_limit", "text_limit", "ocr_required"])
def test_resolve_export_pdf_falls_back_to_raw_pdf_on_review_limits(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, limit_code: str
) -> None:
    from app.services.paper_documents import FulltextUnavailable

    paper = _make_paper()
    paper.pdf_url = "https://arxiv.org/pdf/2601.12345.pdf"
    db_session.add(paper)
    db_session.flush()
    row = ZoteroExport(
        member_profile_id=1,
        paper_id=paper.id,
        mode="web",
        library_id="123",
        collection_key="AI",
        dedupe_key=f"limit-{limit_code}",
        item_key="PARENT",
        note_context={"title": paper.title},
        pdf_status="pending",
        status="running",
    )
    db_session.add(row)
    db_session.commit()

    def raise_limit(*_args, **_kwargs):
        raise FulltextUnavailable(limit_code, "exceeds review budget")

    monkeypatch.setattr(zotero_attachment, "latest_paper_pdf_document", lambda *_a, **_kw: None)
    monkeypatch.setattr(zotero_attachment, "personal_pdf", raise_limit)
    monkeypatch.setattr(
        zotero_attachment,
        "fetch_bytes",
        lambda url, *_a, **_kw: (b"%PDF-1.7\nlong-survey-bytes", "application/pdf", url),
    )

    body, source = zotero_attachment.resolve_export_pdf(db_session, _web_settings(), paper, row)
    assert body == b"%PDF-1.7\nlong-survey-bytes"
    assert source == "https://arxiv.org/pdf/2601.12345.pdf"


@pytest.mark.parametrize("fatal_code", ["closed_access", "encrypted"])
def test_resolve_export_pdf_does_not_bypass_non_review_errors(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, fatal_code: str
) -> None:
    from app.services.paper_documents import FulltextUnavailable

    paper = _make_paper()
    db_session.add(paper)
    db_session.flush()
    row = ZoteroExport(
        member_profile_id=1,
        paper_id=paper.id,
        mode="web",
        library_id="123",
        collection_key="AI",
        dedupe_key=f"fatal-{fatal_code}",
        item_key="PARENT",
        note_context={"title": paper.title},
        pdf_status="pending",
        status="running",
    )
    db_session.add(row)
    db_session.commit()

    def raise_fatal(*_args, **_kwargs):
        raise FulltextUnavailable(fatal_code, "cannot attach")

    fetch_called = False

    def fail_if_fetched(*_args, **_kwargs):
        nonlocal fetch_called
        fetch_called = True
        return (b"%PDF-1.7", "application/pdf", "https://example.org/a.pdf")

    monkeypatch.setattr(zotero_attachment, "latest_paper_pdf_document", lambda *_a, **_kw: None)
    monkeypatch.setattr(zotero_attachment, "personal_pdf", raise_fatal)
    monkeypatch.setattr(zotero_attachment, "fetch_bytes", fail_if_fetched)

    with pytest.raises(FulltextUnavailable) as exc_info:
        zotero_attachment.resolve_export_pdf(db_session, _web_settings(), paper, row)
    assert exc_info.value.code == fatal_code
    assert not fetch_called

