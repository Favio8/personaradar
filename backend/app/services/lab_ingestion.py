"""PDF and URL ingestion for shared lab materials."""

from __future__ import annotations

import hashlib
import io
import re
from contextlib import suppress
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from uuid import uuid4

from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models_lab_directions import (
    AI_PENDING,
    PROCESSING_FAILED,
    PROCESSING_READY,
    SOURCE_PDF_UPLOAD,
    SOURCE_URL,
    LabDirectionMaterial,
    LabMaterialFile,
)
from app.services.direction_papers import normalize_doi
from app.services.lab_materials import (
    arxiv_id_from_url,
    arxiv_key,
    doi_key,
    find_duplicate,
    infer_kind_from_html,
    infer_kind_from_pdf_text,
    infer_kind_from_values,
    normalize_arxiv,
    promote_dedupe_key,
    remove_storage_key,
)
from app.services.web_fetch import FetchedPage, FetchError, fetch_page

MAX_EXCERPT_CHARS = 6000

# arXiv PDFs often open with a license/attribution banner, which is not a title.
_PDF_TITLE_NOISE = re.compile(
    r"^(provided proper attribution|all rights reserved|copyright\b|arxiv:"
    r"|https?://|doi:|abstract\b|keywords\b|introduction\b|permissions\.)",
    re.IGNORECASE,
)


def pick_pdf_title(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    for line in lines[:12]:
        if len(line) >= 12 and not _PDF_TITLE_NOISE.match(line):
            return line[:300]
    return lines[0][:300]


def _apply_arxiv_identity(
    session: Session, material: LabDirectionMaterial, meta: dict[str, Any]
) -> None:
    if material.arxiv_id:
        return
    candidate = normalize_arxiv(str(meta.get("citation_arxiv_id") or "")) or arxiv_id_from_url(
        material.url
    )
    if candidate:
        material.arxiv_id = candidate
        promote_dedupe_key(session, material, arxiv_key(candidate))


def _settings() -> Settings:
    return get_settings()


def _now() -> datetime:
    return datetime.now(UTC)


def _storage_root(settings: Settings | None = None) -> Path:
    root = Path((settings or _settings()).lab_upload_dir)
    if not root.is_absolute():
        root = Path.cwd() / root
    return root


def _save_pdf(direction_id: int, data: bytes, settings: Settings) -> tuple[str, str]:
    digest = hashlib.sha256(data).hexdigest()
    root = _storage_root(settings) / str(direction_id)
    root.mkdir(parents=True, exist_ok=True)
    key = f"{direction_id}/{uuid4().hex}.pdf"
    (root.parent / key).write_bytes(data)
    return key, digest


def parse_pdf(data: bytes, *, settings: Settings | None = None) -> dict[str, object]:
    settings = settings or _settings()
    if data[:4] != b"%PDF":
        raise ValueError("不是有效的 PDF 文件")
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ValueError("PDF 已加密，无法读取")
    pages: list[str] = []
    for index, page in enumerate(reader.pages):
        if index >= settings.lab_max_pdf_pages:
            break
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            continue
    text = "\n".join(pages).strip()
    if not text:
        raise ValueError("PDF 没有可提取文本（可能是扫描件）")
    info: Any = reader.metadata or {}
    title = str(info.get("/Title") or "").strip()
    if not title:
        title = pick_pdf_title(text)
    doi = normalize_doi(text[:20000])
    abstract = None
    match = re.search(
        r"abstract[\s:：]*(.{80,2000}?)(?:\n\s*(?:1\s+)?introduction|\n\s*keywords|\Z)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        abstract = re.sub(r"\s+", " ", match.group(1)).strip()[:1500]
    year: int | None = None
    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", text[:12000])
    if year_match:
        candidate = int(year_match.group(1))
        if 1900 <= candidate <= 2100:
            year = candidate
    arxiv_match = re.search(r"arxiv[:\s]*([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", text, re.I)
    return {
        "title": title,
        "authors": [],
        "year": year,
        "doi": doi,
        "arxiv_id": normalize_arxiv(arxiv_match.group(1)) if arxiv_match else None,
        "abstract": abstract or text[:1200],
        "excerpt": text[:MAX_EXCERPT_CHARS],
        "page_count": len(pages),
    }


def apply_pdf(
    session: Session, material: LabDirectionMaterial, data: bytes
) -> LabDirectionMaterial:
    try:
        parsed = parse_pdf(data)
    except ValueError as exc:
        material.processing_status = PROCESSING_FAILED
        material.error_message = str(exc)[:500]
        material.updated_at = _now()
        return material
    title = str(parsed.get("title") or "").strip()
    if title and (
        not material.title.strip()
        or material.title.casefold().endswith(".pdf")
        or material.title.startswith(("http://", "https://"))
    ):
        material.title = title[:1000]
    parsed_authors = parsed.get("authors")
    if not material.authors and isinstance(parsed_authors, list):
        material.authors = [str(item) for item in parsed_authors][:20]
    parsed_year = parsed.get("year")
    if material.year is None and isinstance(parsed_year, int):
        material.year = parsed_year
    if not material.doi and parsed.get("doi"):
        material.doi = str(parsed["doi"])
    if not material.arxiv_id and parsed.get("arxiv_id"):
        material.arxiv_id = str(parsed["arxiv_id"])
    if not material.abstract:
        material.abstract = str(parsed.get("abstract") or "")
    material.excerpt = str(parsed.get("excerpt") or "")[:MAX_EXCERPT_CHARS]
    payload = dict(material.extracted_payload or {})
    payload.update(
        {
            "parser": "pypdf",
            "page_count": parsed.get("page_count"),
            "material_level": "fulltext_excerpt",
        }
    )
    if payload.get("kind_source") not in {"user", "ai"}:
        material.kind = infer_kind_from_pdf_text(
            str(parsed.get("excerpt") or parsed.get("abstract") or ""),
            doi=material.doi,
            arxiv_id=material.arxiv_id,
        )
        payload["kind_source"] = "auto"
    material.extracted_payload = payload
    material.processing_status = PROCESSING_READY
    material.ai_status = AI_PENDING
    material.error_message = None
    material.updated_at = _now()
    if material.doi:
        promote_dedupe_key(session, material, f"doi:{material.doi.casefold()}")
    elif material.arxiv_id:
        promote_dedupe_key(session, material, f"arxiv:{material.arxiv_id.casefold()}")
    if material.file_id is not None:
        file_row = session.get(LabMaterialFile, material.file_id)
        page_count = parsed.get("page_count")
        if file_row is not None and isinstance(page_count, int):
            file_row.page_count = page_count
    session.flush()
    return material


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._title_parts: list[str] = []
        self._h1_parts: list[str] = []
        self._in_h1 = False
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
        elif tag == "meta":
            values = {key.casefold(): value for key, value in attrs if value}
            name = (values.get("property") or values.get("name") or "").casefold()
            content = values.get("content")
            if name and content:
                self.meta.setdefault(name, content.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._in_h1:
            self._h1_parts.append(data)

    @property
    def title(self) -> str:
        candidates = [
            self.meta.get("og:title", ""),
            self.meta.get("twitter:title", ""),
            self.meta.get("citation_title", ""),
            "".join(self._title_parts).strip(),
            "".join(self._h1_parts).strip(),
        ]
        return next((value.strip() for value in candidates if value.strip()), "")


def parse_html(text: str) -> dict[str, object]:
    parser = _PageParser()
    with suppress(Exception):
        parser.feed(text)
    description = (
        parser.meta.get("og:description")
        or parser.meta.get("description")
        or parser.meta.get("twitter:description")
        or ""
    )
    authors = (
        parser.meta.get("citation_author")
        or parser.meta.get("author")
        or parser.meta.get("article:author")
        or ""
    )
    published = (
        parser.meta.get("citation_publication_date")
        or parser.meta.get("citation_date")
        or parser.meta.get("article:published_time")
        or parser.meta.get("article:published")
        or parser.meta.get("date")
        or ""
    )
    year_match = re.search(r"(19\d{2}|20\d{2})", published)
    doi_value = parser.meta.get("citation_doi")
    meta = dict(parser.meta)
    json_ld_type = re.search(
        r'"@type"\s*:\s*"(NewsArticle|BlogPosting|ScholarlyArticle|Report)"',
        text,
        re.IGNORECASE,
    )
    if json_ld_type:
        meta["schema:type"] = json_ld_type.group(1)
    return {
        "title": parser.title,
        "description": description.strip(),
        "author": authors.strip(),
        "year": int(year_match.group(1)) if year_match else None,
        "doi": normalize_doi(doi_value) if doi_value else None,
        "meta": meta,
    }


def apply_html(
    session: Session,
    material: LabDirectionMaterial,
    text: str,
    *,
    body_text: str | None = None,
    fetch_meta: dict[str, object] | None = None,
) -> LabDirectionMaterial:
    parsed = parse_html(text)
    if body_text:
        material.excerpt = body_text[:MAX_EXCERPT_CHARS]
    title = str(parsed.get("title") or "").strip()
    if title:
        material.title = title[:1000]
    description = str(parsed.get("description") or "").strip()
    if description and not material.abstract:
        material.abstract = description[:4000]
    author = str(parsed.get("author") or "").strip()
    if author and not material.authors:
        material.authors = [author[:160]]
    parsed_year = parsed.get("year")
    if material.year is None and isinstance(parsed_year, int):
        material.year = parsed_year
    parsed_doi = parsed.get("doi")
    if not material.doi and isinstance(parsed_doi, str) and parsed_doi.strip():
        normalized = normalize_doi(parsed_doi)
        if normalized:
            material.doi = normalized
            promote_dedupe_key(session, material, doi_key(normalized))
    meta = parsed.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    _apply_arxiv_identity(session, material, meta)
    payload = dict(material.extracted_payload or {})
    payload.update({"parser": "html-meta", "url": material.url})
    if fetch_meta:
        payload.update(fetch_meta)
    if payload.get("kind_source") not in {"user", "ai"}:
        material.kind = infer_kind_from_html(meta, material.url, material.title)
        payload["kind_source"] = "auto"
    material.extracted_payload = payload
    material.processing_status = PROCESSING_READY
    material.ai_status = AI_PENDING
    material.error_message = None
    material.updated_at = _now()
    session.flush()
    return material


def apply_markdown(
    session: Session,
    material: LabDirectionMaterial,
    page: FetchedPage,
    fetch_meta: dict[str, object],
) -> LabDirectionMaterial:
    title = page.title.strip()
    if not title:
        for line in page.text.splitlines():
            candidate = line.strip()
            if candidate.startswith("# "):
                title = candidate[2:].strip()
                break
    if title:
        material.title = title[:1000]
    if page.description and not material.abstract:
        material.abstract = page.description[:4000]
    if page.author and not material.authors:
        material.authors = [page.author[:160]]
    if material.year is None and page.published:
        year_match = re.search(r"(19\d{2}|20\d{2})", page.published)
        if year_match:
            material.year = int(year_match.group(1))
    if not material.doi:
        doi_value = page.metadata.get("citation_doi") or page.metadata.get("doi")
        normalized = normalize_doi(doi_value) if doi_value else None
        if normalized:
            material.doi = normalized
            promote_dedupe_key(session, material, doi_key(normalized))
    _apply_arxiv_identity(session, material, page.metadata)
    material.excerpt = page.text[:MAX_EXCERPT_CHARS]
    payload = dict(material.extracted_payload or {})
    payload.update(
        {
            "parser": "firecrawl-markdown",
            "url": material.url,
            "material_level": "web_text",
        }
    )
    payload.update(fetch_meta)
    if payload.get("kind_source") not in {"user", "ai"}:
        kind = infer_kind_from_html(page.metadata, material.url, material.title)
        if kind == "other":
            kind = infer_kind_from_values(
                material.title, material.url, material.doi, material.arxiv_id, None
            )
        material.kind = kind
        payload["kind_source"] = "auto"
    material.extracted_payload = payload
    material.processing_status = PROCESSING_READY
    material.ai_status = AI_PENDING
    material.error_message = None
    material.updated_at = _now()
    session.flush()
    return material


def fetch_url(session: Session, material: LabDirectionMaterial) -> LabDirectionMaterial:
    if not material.url:
        material.processing_status = PROCESSING_FAILED
        material.error_message = "链接为空"
        return material
    try:
        page = fetch_page(material.url)
    except FetchError as exc:
        material.processing_status = PROCESSING_FAILED
        material.error_message = exc.message[:500]
        material.updated_at = _now()
        return material
    fetch_meta: dict[str, object] = {
        "fetch_provider": page.provider,
        "fetch_fallback": page.fallback_reason,
        "fetch_status": page.status_code,
        "fetch_body_chars": page.body_chars,
        "fetch_final_url": page.final_url,
        "fetch_duration_ms": page.duration_ms,
    }
    if page.kind == "pdf" and page.body is not None:
        return _ingest_pdf_page(session, material, page.body, fetch_meta)
    if page.kind == "markdown":
        return apply_markdown(session, material, page, fetch_meta)
    html_text = page.html or (
        page.body.decode("utf-8", "replace") if page.body else page.text
    )
    return apply_html(
        session,
        material,
        html_text,
        body_text=page.text,
        fetch_meta=fetch_meta,
    )


def _ingest_pdf_page(
    session: Session,
    material: LabDirectionMaterial,
    data: bytes,
    fetch_meta: dict[str, object],
) -> LabDirectionMaterial:
    from sqlalchemy.exc import IntegrityError

    settings = _settings()
    if material.file_id is None:
        storage_key, digest = _save_pdf(material.direction_id, data, settings)
        existing = find_duplicate(session, material.direction_id, [f"file:{digest}"])
        active_file = (
            session.scalar(
                select(LabMaterialFile).where(
                    LabMaterialFile.direction_id == material.direction_id,
                    LabMaterialFile.sha256 == digest,
                    LabMaterialFile.deleted_at.is_(None),
                )
            )
            if existing is None
            else None
        )
        if existing is not None:
            remove_storage_key(storage_key, settings)
            material.duplicate_of_material_id = existing.id
        elif active_file is not None:
            remove_storage_key(storage_key, settings)
            if active_file.material_id and active_file.material_id != material.id:
                material.duplicate_of_material_id = active_file.material_id
            else:
                material.file_id = active_file.id
        else:
            file_row = LabMaterialFile(
                direction_id=material.direction_id,
                sha256=digest,
                size_bytes=len(data),
                mime="application/pdf",
                storage_key=storage_key,
                original_name=material.title[:255],
                uploaded_by_account_id=material.contributed_by_account_id,
                material_id=material.id,
            )
            try:
                with session.begin_nested():
                    session.add(file_row)
                    session.flush()
                material.file_id = file_row.id
            except IntegrityError:
                remove_storage_key(storage_key, settings)
                conflict = session.scalar(
                    select(LabMaterialFile).where(
                        LabMaterialFile.direction_id == material.direction_id,
                        LabMaterialFile.sha256 == digest,
                        LabMaterialFile.deleted_at.is_(None),
                    )
                )
                if conflict is not None and conflict.material_id != material.id:
                    material.duplicate_of_material_id = conflict.material_id
                elif conflict is not None:
                    material.file_id = conflict.id
    payload = dict(material.extracted_payload or {})
    payload.update(fetch_meta)
    material.extracted_payload = payload
    material.updated_at = _now()
    return apply_pdf(session, material, data)


def process_material(session: Session, material_id: int) -> dict[str, object]:
    material = session.get(LabDirectionMaterial, material_id)
    if material is None or material.removed_at is not None:
        return {"ok": False, "reason": "not_found"}
    if material.source_kind == SOURCE_PDF_UPLOAD:
        if material.file_id is None:
            material.processing_status = PROCESSING_FAILED
            material.error_message = "上传文件缺失"
            session.flush()
            return {"ok": False, "reason": "file_missing"}
        file_row = session.get(LabMaterialFile, material.file_id)
        if file_row is None or file_row.deleted_at is not None:
            material.processing_status = PROCESSING_FAILED
            material.error_message = "上传文件已被清理"
            session.flush()
            return {"ok": False, "reason": "file_missing"}
        root = _storage_root()
        path = (root / file_row.storage_key).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            material.processing_status = PROCESSING_FAILED
            material.error_message = "上传文件不存在"
            session.flush()
            return {"ok": False, "reason": "file_missing"}
        apply_pdf(session, material, path.read_bytes())
    elif material.source_kind == SOURCE_URL:
        fetch_url(session, material)
    else:
        material.processing_status = PROCESSING_READY
        session.flush()
    return {
        "ok": material.processing_status == PROCESSING_READY,
        "material_id": material.id,
        "processing_status": material.processing_status,
        "ai_status": material.ai_status,
    }
