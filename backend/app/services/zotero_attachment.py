"""Resolve verified PDF bytes and write a Zotero attachment with its own receipt."""

import hashlib

from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberRecommendation, Paper
from app.db.models_zotero import ZoteroExport
from app.services.paper_documents import FulltextUnavailable, personal_pdf, read_document
from app.services.safe_http import safe_article_url
from app.services.zotero_client import ZoteroClient, ZoteroClientError, normalize_paper_identifiers
from app.services.zotero_notes import recommendation_material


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
            if known and known.mime == "application/pdf":
                try:
                    body = read_document(known.storage_key, settings)
                except (OSError, ValueError):
                    pass
                else:
                    if body.startswith(b"%PDF") and (
                        hashlib.sha256(body).hexdigest() == known.content_hash
                    ):
                        return body, known.source_url
    document, body = personal_pdf(session, paper, settings)
    return body, document.source_url


def _missing_pdf(row: ZoteroExport, exc: FulltextUnavailable) -> None:
    row.pdf_status = "unavailable"
    row.pdf_detail = {
        "no_fulltext": "暂未找到可下载的公开 PDF。",
        "fetch_failed": "公开 PDF 本次未获取成功，可重新保存补传。",
        "access_restricted": "论文 PDF 受访问限制。",
        "document_identity": "未能确认下载文件与论文对应。",
        "document_too_large": "PDF 超过工作台允许的文件大小。",
        "encrypted": "PDF 需要解密后保存。",
    }.get(exc.code, "暂未取得可核验的 PDF，可查看论文原文。")


def write_pdf_attachment(
    session: Session,
    settings: Settings,
    client: ZoteroClient,
    paper: Paper,
    row: ZoteroExport,
    locked_query: Select[tuple[ZoteroExport]],
) -> ZoteroExport:
    if row.pdf_status == "saved":
        return row
    parent = str(row.item_key)
    known_urls = source_urls(paper)
    try:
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
                token = hashlib.sha256(
                    f"{row.mode}/{row.library_id}/{parent}/pdf/{md5}".encode()
                ).hexdigest()[:32]
                key = row.pdf_attachment_key if row.pdf_md5 == md5 else None
                if not key:
                    key = client.ensure_pdf_attachment(
                        parent_item_key=parent,
                        source_url=source,
                        write_token=token,
                    )
                row.pdf_attachment_key, row.pdf_md5 = key, md5
                row.pdf_status, row.pdf_detail = "pending", None
                session.commit()
                row = session.execute(locked_query).scalar_one()
                client.upload_pdf(key=key, parent_item_key=parent, body=body, checksum=md5)
                existing = key, md5
        row.pdf_attachment_key, row.pdf_md5 = existing
        row.pdf_status, row.pdf_detail = "saved", None
    except ZoteroClientError as exc:
        row.pdf_status, row.pdf_detail = "failed", exc.message
        raise
    return row
