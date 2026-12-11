"""Resolve verified PDF bytes and write a Zotero attachment with its own receipt."""

from __future__ import annotations

import hashlib
import logging

from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberRecommendation, Paper
from app.db.models_paper_insights import PaperDocument
from app.db.models_zotero import ZoteroExport
from app.services.paper_documents import FulltextUnavailable, personal_pdf, read_document
from app.services.safe_http import safe_article_url
from app.services.zotero_client import (
    ZoteroClient,
    ZoteroClientError,
    normalize_paper_identifiers,
    pdf_filename_for_paper,
)
from app.services.zotero_notes import latest_paper_pdf_document, recommendation_material
from app.services.zotero_webdav import ZoteroWebDAVClient

logger = logging.getLogger(__name__)


def _public_url(value: str) -> str:
    try:
        return safe_article_url(value) or ""
    except ValueError:
        return ""


def source_urls(paper: Paper) -> set[str]:
    arxiv = normalize_paper_identifiers(paper)["arxiv_id"]
    return {
        value
        for raw in (paper.pdf_url or "", f"https://arxiv.org/pdf/{arxiv}" if arxiv else "")
        if (value := _public_url(raw))
    }


def _verified_document_bytes(
    document: PaperDocument | None, settings: Settings
) -> tuple[bytes, str] | None:
    if document is None or document.mime != "application/pdf":
        return None
    try:
        body = read_document(document.storage_key, settings)
    except (OSError, ValueError):
        return None
    if body.startswith(b"%PDF") and hashlib.sha256(body).hexdigest() == document.content_hash:
        return body, document.source_url
    return None


def resolve_export_pdf(
    session: Session, settings: Settings, paper: Paper, row: ZoteroExport
) -> tuple[bytes, str]:
    rec_id = (row.note_context or {}).get("recommendation_id")
    if isinstance(rec_id, int):
        rec = session.get(MemberRecommendation, rec_id)
        if rec and rec.paper_id == paper.id and rec.member_profile_id == row.member_profile_id:
            snapshot = (rec.combined_evidence or {}).get("decision_snapshot", {})
            snapshot = snapshot if isinstance(snapshot, dict) else {}
            known, _review = recommendation_material(session, paper, rec, snapshot)
            hit = _verified_document_bytes(known, settings)
            if hit is not None:
                return hit
    # Reuse any verified PDF already cached for this paper before hitting external hosts.
    cached = latest_paper_pdf_document(session, paper.id)
    hit = _verified_document_bytes(cached, settings)
    if hit is not None:
        return hit
    document, body = personal_pdf(session, paper, settings)
    return body, document.source_url


def _missing_pdf(row: ZoteroExport, exc: FulltextUnavailable) -> None:
    row.pdf_status = "unavailable"
    row.pdf_detail = {
        "no_fulltext": "暂未找到可下载的公开 PDF。",
        "closed_access": "出版方未提供公开获取 PDF（闭源或需订阅访问）。",
        "fetch_failed": "公开 PDF 本次未获取成功，可重新保存补传。",
        "access_restricted": "论文 PDF 受访问限制。",
        "document_identity": "未能确认下载文件与论文对应。",
        "document_too_large": "PDF 超过工作台允许的文件大小。",
        "encrypted": "PDF 需要解密后保存。",
    }.get(exc.code, "暂未取得可核验的 PDF，可查看论文原文。")


def _cleanup_orphan_attachment(
    client: ZoteroClient,
    row: ZoteroExport,
    key: str,
    *,
    webdav: ZoteroWebDAVClient | None = None,
) -> None:
    """Remove an empty attachment item after a non-retryable upload failure."""
    logger.warning(
        "Cleaning up orphan Zotero PDF attachment key=%s export_id=%s", key, row.id
    )
    client.delete_item(key)
    if webdav is not None:
        webdav.delete_attachment(key)
    if row.pdf_attachment_key == key:
        row.pdf_attachment_key = None
        row.pdf_md5 = None


def _write_linked_pdf(
    session: Session,
    settings: Settings,
    client: ZoteroClient,
    paper: Paper,
    row: ZoteroExport,
    known_urls: set[str],
) -> ZoteroExport:
    parent = str(row.item_key)
    existing_key = client.find_linked_pdf(parent, source_urls=known_urls)
    if existing_key:
        row.pdf_attachment_key = existing_key
        row.pdf_md5 = None
        row.pdf_status = "saved"
        row.pdf_detail = "已关联公开 PDF 链接（不占 Zotero 云空间）。"
        return row
    target_url = next(iter(sorted(known_urls)), "")
    if not target_url:
        try:
            _body, resolved_url = resolve_export_pdf(session, settings, paper, row)
            target_url = _public_url(resolved_url)
        except FulltextUnavailable as exc:
            _missing_pdf(row, exc)
            return row
    if not target_url:
        row.pdf_status = "unavailable"
        row.pdf_detail = "暂未找到可访问的公开 PDF 链接。"
        return row
    token = hashlib.sha256(
        f"{row.mode}/{row.library_id}/{parent}/linked-pdf/{target_url}".encode()
    ).hexdigest()[:32]
    key = client.ensure_linked_pdf_attachment(
        parent_item_key=parent, source_url=target_url, write_token=token
    )
    row.pdf_attachment_key = key
    row.pdf_md5 = None
    row.pdf_status = "saved"
    row.pdf_detail = "已关联公开 PDF 链接（不占 Zotero 云空间）。"
    return row


def _write_webdav_pdf(
    session: Session,
    settings: Settings,
    client: ZoteroClient,
    paper: Paper,
    row: ZoteroExport,
    locked_query: Select[tuple[ZoteroExport]],
    known_urls: set[str],
) -> ZoteroExport:
    parent = str(row.item_key)
    try:
        body, source = resolve_export_pdf(session, settings, paper, row)
    except FulltextUnavailable as exc:
        _missing_pdf(row, exc)
        return row
    md5 = hashlib.md5(body, usedforsecurity=False).hexdigest()
    if url := _public_url(source):
        known_urls.add(url)
    webdav = ZoteroWebDAVClient(settings)
    filename = pdf_filename_for_paper(paper)

    existing = client.find_webdav_pdf_attachment(parent, source_urls=known_urls)
    if existing is not None and webdav.attachment_matches(existing[0], md5):
        row.pdf_attachment_key, row.pdf_md5 = existing[0], md5
        row.pdf_status = "saved"
        row.pdf_detail = "已通过 WebDAV 同步 PDF 附件。"
        return row

    token = hashlib.sha256(
        f"{row.mode}/{row.library_id}/{parent}/webdav-pdf/{md5}".encode()
    ).hexdigest()[:32]
    created_fresh = False
    key = row.pdf_attachment_key if row.pdf_md5 == md5 else None
    if not key and existing is not None:
        key, filename = existing[0], existing[1] or filename
    if not key:
        key = client.ensure_pdf_attachment(
            parent_item_key=parent,
            source_url=source,
            write_token=token,
            filename=filename,
        )
        created_fresh = True
    row.pdf_attachment_key, row.pdf_md5 = key, md5
    row.pdf_status, row.pdf_detail = "pending", None
    session.commit()
    row = session.execute(locked_query).scalar_one()
    try:
        webdav.upload_attachment(key=key, filename=filename, body=body, checksum=md5)
    except ZoteroClientError as exc:
        if created_fresh and not exc.retryable:
            _cleanup_orphan_attachment(client, row, key, webdav=webdav)
        raise
    row.pdf_attachment_key, row.pdf_md5 = key, md5
    row.pdf_status = "saved"
    row.pdf_detail = "已通过 WebDAV 同步 PDF 附件。"
    return row


def write_pdf_attachment(
    session: Session,
    settings: Settings,
    client: ZoteroClient,
    paper: Paper,
    row: ZoteroExport,
    locked_query: Select[tuple[ZoteroExport]],
) -> ZoteroExport:
    if row.pdf_status in {"saved", "skipped"}:
        return row
    parent = str(row.item_key)
    known_urls = source_urls(paper)
    strategy = settings.zotero_web_pdf_strategy if row.mode == "web" else "zotero_storage"
    try:
        if strategy == "skip":
            row.pdf_status = "skipped"
            row.pdf_detail = "已按设置跳过 PDF 附件上传。"
            return row
        if strategy == "linked_url":
            return _write_linked_pdf(session, settings, client, paper, row, known_urls)
        if strategy == "webdav":
            return _write_webdav_pdf(
                session, settings, client, paper, row, locked_query, known_urls
            )

        existing = client.find_stored_pdf(parent, source_urls=known_urls)
        if existing is None:
            try:
                body, source = resolve_export_pdf(session, settings, paper, row)
            except FulltextUnavailable as exc:
                _missing_pdf(row, exc)
                return row
            md5 = hashlib.md5(body, usedforsecurity=False).hexdigest()
            if url := _public_url(source):
                known_urls.add(url)
            existing = client.find_stored_pdf(parent, source_urls=known_urls, checksum=md5)
            if existing is None:
                filename = pdf_filename_for_paper(paper)
                token = hashlib.sha256(
                    f"{row.mode}/{row.library_id}/{parent}/pdf/{md5}".encode()
                ).hexdigest()[:32]
                created_fresh = False
                key = row.pdf_attachment_key if row.pdf_md5 == md5 else None
                if not key:
                    key = client.ensure_pdf_attachment(
                        parent_item_key=parent,
                        source_url=source,
                        write_token=token,
                        filename=filename,
                    )
                    created_fresh = True
                row.pdf_attachment_key, row.pdf_md5 = key, md5
                row.pdf_status, row.pdf_detail = "pending", None
                session.commit()
                row = session.execute(locked_query).scalar_one()
                try:
                    client.upload_pdf(
                        key=key,
                        parent_item_key=parent,
                        body=body,
                        checksum=md5,
                        filename=filename,
                    )
                except ZoteroClientError as exc:
                    if created_fresh and not exc.retryable:
                        _cleanup_orphan_attachment(client, row, key)
                    raise
                existing = key, md5
        row.pdf_attachment_key, row.pdf_md5 = existing
        row.pdf_status, row.pdf_detail = "saved", None
    except ZoteroClientError as exc:
        row.pdf_status, row.pdf_detail = "failed", exc.message
        raise
    return row
