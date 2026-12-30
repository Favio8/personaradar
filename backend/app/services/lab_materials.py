"""Shared lab materials: creation, dedupe, serialization and secure storage."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import uuid4

from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import MemberAccount, Paper, PaperSummary
from app.db.models_lab_directions import (
    ACTOR_ADMIN,
    ACTOR_MEMBER,
    AI_FAILED,
    AI_PENDING,
    AI_SKIPPED,
    AI_SUCCEEDED,
    DIRECTION_ACTIVE,
    DIRECTION_ARCHIVED,
    KIND_BLOG,
    KIND_NEWS,
    KIND_OTHER,
    KIND_PAPER,
    KIND_REPORT,
    PROCESSING_EXTRACTING,
    PROCESSING_FAILED,
    PROCESSING_READY,
    PROCESSING_UPLOADED,
    SOURCE_LIBRARY,
    SOURCE_MANUAL,
    SOURCE_PDF_UPLOAD,
    SOURCE_URL,
    LabDirection,
    LabDirectionMaterial,
    LabMaterialFile,
)
from app.schemas.lab_directions import LabMaterialCreate, LabMaterialPatch
from app.services.lab_directions import (
    LabDirectionError,
    add_event,
)
from app.services.member_names import resolve_account_names
from app.services.safe_http import assert_public_http_shape

PDF_MAGIC = b"%PDF"
MAX_PAGE_SIZE = 50


def _settings() -> Settings:
    return get_settings()


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_doi(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip().casefold()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
    ):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    text = text.strip().strip(".")
    return text or None


def normalize_arxiv(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip().casefold()
    if text.startswith("arxiv:"):
        text = text[len("arxiv:") :]
    text = re.sub(r"v\d+$", "", text)
    return text or None


def normalize_url(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip()
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw
    query = [
        (key, val)
        for key, val in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.casefold().startswith("utm_")
        and key.casefold() not in {"fbclid", "gclid", "spm"}
    ]
    path = parsed.path.rstrip("/") or "/"
    normalized = urlunparse(
        (
            parsed.scheme.casefold(),
            parsed.netloc.casefold(),
            path,
            "",
            urlencode(sorted(query)),
            "",
        )
    )
    return normalized


def _bounded(prefix: str, value: str) -> str:
    if len(value) <= 280:
        return f"{prefix}:{value}"
    digest = hashlib.sha1(value.encode("utf-8")).hexdigest()
    return f"{prefix}:sha1:{digest}"


def doi_key(doi: str | None) -> str | None:
    normalized = normalize_doi(doi)
    return _bounded("doi", normalized) if normalized else None


def arxiv_key(arxiv_id: str | None) -> str | None:
    normalized = normalize_arxiv(arxiv_id)
    return _bounded("arxiv", normalized) if normalized else None


def url_key(url: str | None) -> str | None:
    normalized = normalize_url(url)
    return _bounded("url", normalized) if normalized else None


_ARXIV_LINK_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/([^?#]+)", re.IGNORECASE)
_ARXIV_ID_RE = re.compile(
    r"^(?:[a-z][a-z\-]*(?:\.[a-z]{2,3})?/)?\d{4}\.\d{4,5}$"
    r"|^[a-z][a-z\-]*(?:\.[a-z]{2,3})?/\d{7}$"
)


def arxiv_id_from_url(url: str | None) -> str | None:
    """Read the arXiv identifier out of an arxiv.org link (new and old styles)."""
    if not url:
        return None
    match = _ARXIV_LINK_RE.search(url)
    if not match:
        return None
    candidate = normalize_arxiv(match.group(1).strip("/").removesuffix(".pdf"))
    if candidate and _ARXIV_ID_RE.match(candidate):
        return candidate
    return None


def doi_from_url(url: str | None) -> str | None:
    if not url:
        return None
    match = re.search(r"doi\.org/(10\.\d{4,9}/[^?#\s]+)", url, re.IGNORECASE)
    return normalize_doi(match.group(1)) if match else None


def file_key(sha256: str) -> str:
    return f"file:{sha256}"


def paper_key(paper_id: int) -> str:
    return f"paper:{paper_id}"


def manual_key(title: str, year: int | None, first_author: str | None) -> str:
    normalized_title = re.sub(r"\s+", " ", (title or "").strip().casefold())
    author = (first_author or "").strip().casefold()
    raw = f"{normalized_title}|{year or ''}|{author}"
    return f"manual:{hashlib.sha1(raw.encode('utf-8')).hexdigest()}"


def best_dedupe_key(
    *,
    doi: str | None = None,
    arxiv_id: str | None = None,
    paper_id: int | None = None,
    sha256: str | None = None,
    url: str | None = None,
    title: str = "",
    year: int | None = None,
    authors: list[str] | None = None,
) -> str:
    first_author = authors[0] if authors else None
    return (
        doi_key(doi)
        or arxiv_key(arxiv_id)
        or (paper_key(paper_id) if paper_id else None)
        or (file_key(sha256) if sha256 else None)
        or url_key(url)
        or manual_key(title, year, first_author)
    )


ALLOWED_KINDS = {KIND_PAPER, KIND_BLOG, KIND_NEWS, KIND_REPORT, KIND_OTHER}

_PAPER_HOSTS = (
    "arxiv.org",
    "doi.org",
    "dx.doi.org",
    "openreview.net",
    "aclanthology.org",
    "ieeexplore.ieee.org",
    "dl.acm.org",
    "link.springer.com",
    "sciencedirect.com",
    "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
    "semanticscholar.org",
    "paperswithcode.com",
    "proceedings.mlr.press",
    "proceedings.neurips.cc",
    "openaccess.thecvf.com",
)
_REPORT_HOSTS = (
    "mckinsey.com",
    "gartner.com",
    "weforum.org",
    "aiindex.stanford.edu",
    "who.int",
    "oecd.org",
    "worldbank.org",
    "imf.org",
    "rand.org",
    "brookings.edu",
)
_NEWS_HOSTS = (
    "reuters.com",
    "apnews.com",
    "xinhuanet.com",
    "news.cn",
    "people.com.cn",
    "chinadaily.com.cn",
    "thepaper.cn",
    "36kr.com",
    "techcrunch.com",
    "theverge.com",
    "venturebeat.com",
    "news.mit.edu",
)
_BLOG_HOSTS = ("medium.com", "substack.com", "dev.to", "juejin.cn", "csdn.net")
_PAPER_PATH_RE = re.compile(r"(?:/abs/|/pdf/|/doi/|/paper/)|\.pdf$", re.IGNORECASE)
_REPORT_PATH_RE = re.compile(r"/(?:reports?|whitepapers?|white-papers?)/", re.IGNORECASE)
_NEWS_PATH_RE = re.compile(r"/(?:news|press|story)/", re.IGNORECASE)
_BLOG_PATH_RE = re.compile(r"/(?:blog|posts?)/", re.IGNORECASE)


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def infer_kind_from_url(url: str | None) -> str:
    if not url:
        return KIND_OTHER
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    path = (parsed.path or "").casefold()
    if _host_matches(host, _PAPER_HOSTS) or _PAPER_PATH_RE.search(path):
        return KIND_PAPER
    if _host_matches(host, _REPORT_HOSTS) or _REPORT_PATH_RE.search(path):
        return KIND_REPORT
    if _host_matches(host, _NEWS_HOSTS) or _NEWS_PATH_RE.search(path):
        return KIND_NEWS
    if (
        _host_matches(host, _BLOG_HOSTS)
        or host.endswith(".github.io")
        or ".blog." in host
        or _BLOG_PATH_RE.search(path)
    ):
        return KIND_BLOG
    return KIND_OTHER


def infer_kind_from_title(title: str | None) -> str | None:
    text = (title or "").casefold()
    if not text:
        return None
    if any(
        keyword in text
        for keyword in ("白皮书", "研究报告", "行业报告", "technical report", "white paper")
    ):
        return KIND_REPORT
    if any(keyword in text for keyword in ("新闻", "快讯", "news", "press release")):
        return KIND_NEWS
    if any(keyword in text for keyword in ("博客", "blog")):
        return KIND_BLOG
    if any(
        keyword in text
        for keyword in ("论文", "paper", "journal", "conference", "proceedings")
    ):
        return KIND_PAPER
    return None


def infer_kind_from_html(
    meta: Mapping[str, object], url: str | None, title: str | None
) -> str:
    values = {str(key).casefold(): str(value) for key, value in meta.items()}
    if values.get("citation_doi") or values.get("citation_title"):
        return KIND_PAPER
    combined = " ".join(
        values.get(key, "")
        for key in (
            "og:type",
            "article:section",
            "citation_title",
            "citation_doi",
            "schema:type",
        )
    ).casefold()
    og_type = values.get("og:type", "").casefold()
    if "newsarticle" in combined or og_type == "news":
        return KIND_NEWS
    if "blogposting" in combined or og_type == "blog":
        return KIND_BLOG
    if "scholarlyarticle" in combined or "citation_" in combined:
        return KIND_PAPER
    if "report" in combined:
        return KIND_REPORT
    kind = infer_kind_from_url(url)
    if kind != KIND_OTHER:
        return kind
    return infer_kind_from_title(title) or KIND_OTHER


def infer_kind_from_pdf_text(
    text: str, *, doi: str | None, arxiv_id: str | None
) -> str:
    if doi or arxiv_id:
        return KIND_PAPER
    sample = (text or "")[:5000].casefold()
    if any(
        keyword in sample
        for keyword in ("白皮书", "研究报告", "行业报告", "technical report", "white paper")
    ):
        return KIND_REPORT
    return KIND_PAPER


def infer_kind_from_values(
    title: str | None,
    url: str | None,
    doi: str | None,
    arxiv_id: str | None,
    venue: str | None,
) -> str:
    if doi or arxiv_id:
        return KIND_PAPER
    kind = infer_kind_from_url(url)
    if kind != KIND_OTHER:
        return kind
    venue_text = (venue or "").casefold()
    if any(
        keyword in venue_text
        for keyword in ("journal", "conference", "proceedings", "transactions", "arxiv")
    ):
        return KIND_PAPER
    if "blog" in venue_text:
        return KIND_BLOG
    if "news" in venue_text:
        return KIND_NEWS
    if "report" in venue_text:
        return KIND_REPORT
    return infer_kind_from_title(title) or KIND_OTHER


def infer_kind_from_filename(filename: str | None) -> str:
    name = (filename or "").casefold()
    if any(
        keyword in name for keyword in ("whitepaper", "white-paper", "report", "报告", "白皮书")
    ):
        return KIND_REPORT
    if any(keyword in name for keyword in ("news", "新闻")):
        return KIND_NEWS
    if any(keyword in name for keyword in ("blog", "博客")):
        return KIND_BLOG
    return KIND_PAPER


def find_duplicate(
    session: Session,
    direction_id: int,
    keys: list[str],
    *,
    exclude_id: int | None = None,
) -> LabDirectionMaterial | None:
    clean = [key for key in keys if key]
    if not clean:
        return None
    query = select(LabDirectionMaterial).where(
        LabDirectionMaterial.direction_id == direction_id,
        LabDirectionMaterial.removed_at.is_(None),
        LabDirectionMaterial.dedupe_key.in_(clean),
    )
    if exclude_id is not None:
        query = query.where(LabDirectionMaterial.id != exclude_id)
    return session.scalar(query.order_by(LabDirectionMaterial.id.asc()).limit(1))


def promote_dedupe_key(
    session: Session, material: LabDirectionMaterial, candidate: str | None
) -> None:
    if not candidate or candidate == material.dedupe_key:
        return
    existing = find_duplicate(
        session, material.direction_id, [candidate], exclude_id=material.id
    )
    if existing is not None:
        material.duplicate_of_material_id = existing.id
        return
    material.dedupe_key = candidate
    material.duplicate_of_material_id = None


def _material_count(session: Session, direction_id: int) -> int:
    return (
        session.scalar(
            select(func.count(LabDirectionMaterial.id)).where(
                LabDirectionMaterial.direction_id == direction_id,
                LabDirectionMaterial.removed_at.is_(None),
            )
        )
        or 0
    )


def _ensure_capacity(session: Session, direction: LabDirection) -> None:
    session.refresh(direction, with_for_update=True)
    if direction.status == DIRECTION_ARCHIVED:
        raise LabDirectionError("archived", "已归档方向不能新增资料", 409)
    if direction.status != DIRECTION_ACTIVE:
        raise LabDirectionError("not_active", "仅进行中的方向可以投稿", 409)
    if _material_count(session, direction.id) >= _settings().lab_max_materials_per_direction:
        raise LabDirectionError("direction_full", "该方向资料数量已达上限，请联系管理员", 422)


def _storage_root(settings: Settings | None = None) -> Path:
    root = Path((settings or _settings()).lab_upload_dir)
    if not root.is_absolute():
        root = Path.cwd() / root
    return root


def _save_bytes(direction_id: int, data: bytes, settings: Settings | None = None) -> str:
    root = _storage_root(settings) / str(direction_id)
    root.mkdir(parents=True, exist_ok=True)
    key = f"{direction_id}/{uuid4().hex}.pdf"
    (root.parent / key).write_bytes(data)
    return key


def remove_storage_key(storage_key: str, settings: Settings | None = None) -> None:
    root = _storage_root(settings)
    path = (root / storage_key).resolve()
    if not path.is_relative_to(root.resolve()):
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # A failed unlink leaves an orphan that the daily cleanup retries.
        return


def resolve_material_file(
    session: Session, material: LabDirectionMaterial, settings: Settings | None = None
) -> tuple[LabMaterialFile, Path]:
    if material.file_id is None or material.removed_at is not None:
        raise LabDirectionError("file_not_found", "该资料没有可下载的 PDF", 404)
    file_row = session.get(LabMaterialFile, material.file_id, populate_existing=True)
    if file_row is None or file_row.deleted_at is not None:
        raise LabDirectionError("file_not_found", "文件不存在或已清理", 404)
    root = _storage_root(settings)
    path = (root / file_row.storage_key).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise LabDirectionError("file_not_found", "文件不存在或已清理", 404)
    return file_row, path


def read_file_bytes(
    session: Session, material: LabDirectionMaterial, settings: Settings | None = None
) -> bytes:
    _, path = resolve_material_file(session, material, settings)
    return path.read_bytes()


def create_upload(
    session: Session,
    direction: LabDirection,
    account_id: int | None,
    *,
    filename: str | None,
    content_type: str | None,
    data: bytes,
    kind: str | None = None,
    actor_kind: str = ACTOR_MEMBER,
    actor_admin_id: int | None = None,
) -> tuple[LabDirectionMaterial, bool]:
    selected_kind = kind if kind in ALLOWED_KINDS else None
    material_kind = selected_kind or infer_kind_from_filename(filename)
    kind_source = "user" if selected_kind else "auto"
    settings = _settings()
    _ensure_capacity(session, direction)
    if filename and not filename.casefold().endswith(".pdf"):
        raise LabDirectionError("bad_extension", "请选择扩展名为 .pdf 的文件", 422)
    if not data:
        raise LabDirectionError("empty_file", "上传文件为空", 422)
    limit = settings.lab_max_upload_mb * 1024 * 1024
    if len(data) > limit:
        raise LabDirectionError(
            "file_too_large", f"PDF 不能超过 {settings.lab_max_upload_mb} MiB", 413
        )
    if data[:4] != PDF_MAGIC:
        raise LabDirectionError("not_pdf", "文件不是有效的 PDF（文件头校验失败）", 422)
    if content_type and "pdf" not in content_type.casefold():
        raise LabDirectionError("bad_mime", "文件类型不是 PDF", 422)
    digest = hashlib.sha256(data).hexdigest()
    existing = find_duplicate(session, direction.id, [file_key(digest)])
    if existing is not None:
        return existing, True
    storage_key = _save_bytes(direction.id, data, settings)
    file_row = LabMaterialFile(
        direction_id=direction.id,
        sha256=digest,
        size_bytes=len(data),
        mime="application/pdf",
        storage_key=storage_key,
        original_name=clean_filename(filename),
        uploaded_by_account_id=account_id,
    )
    session.add(file_row)
    try:
        session.flush()
        material = LabDirectionMaterial(
            direction_id=direction.id,
            kind=material_kind,
            title=clean_filename(filename) or "未命名 PDF",
            source_kind=SOURCE_PDF_UPLOAD,
            processing_status="uploaded",
            ai_status=AI_PENDING,
            dedupe_key=file_key(digest),
            file_id=file_row.id,
            contributed_by_account_id=account_id,
            extracted_payload={"kind_source": kind_source},
        )
        session.add(material)
        session.flush()
        file_row.material_id = material.id
        add_event(
            session,
            direction.id,
            "material_added",
            actor_kind=actor_kind,
            actor_account_id=account_id,
            actor_admin_id=actor_admin_id,
            material_id=material.id,
            payload={"source_kind": SOURCE_PDF_UPLOAD, "title": material.title},
        )
        direction.updated_at = _now()
        session.flush()
        return material, False
    except IntegrityError:
        session.rollback()
        remove_storage_key(storage_key, settings)
        existing = find_duplicate(session, direction.id, [file_key(digest)])
        if existing is not None:
            return existing, True
        raise LabDirectionError("duplicate", "该资料已存在，请刷新后查看", 409) from None


def create_manual(
    session: Session,
    direction: LabDirection,
    account_id: int | None,
    payload: LabMaterialCreate,
    *,
    actor_kind: str = ACTOR_MEMBER,
    actor_admin_id: int | None = None,
) -> tuple[LabDirectionMaterial, bool]:
    _ensure_capacity(session, direction)
    title = (payload.title or "").strip()
    if not title:
        raise LabDirectionError("title_required", "手动录入必须填写标题", 422)
    selected_kind = payload.kind if payload.kind in ALLOWED_KINDS else None
    kind = selected_kind or infer_kind_from_values(
        title,
        payload.url,
        payload.doi,
        payload.arxiv_id,
        payload.venue,
    )
    kind_source = "user" if selected_kind else "auto"
    key = best_dedupe_key(
        doi=payload.doi,
        arxiv_id=payload.arxiv_id,
        url=payload.url,
        title=title,
        year=payload.year,
        authors=payload.authors,
    )
    existing = find_duplicate(session, direction.id, [key])
    if existing is not None:
        return existing, True
    material = LabDirectionMaterial(
        direction_id=direction.id,
        kind=kind,
        title=title,
        authors=payload.authors,
        year=payload.year,
        venue=payload.venue,
        doi=normalize_doi(payload.doi),
        arxiv_id=normalize_arxiv(payload.arxiv_id),
        url=payload.url,
        abstract=payload.abstract,
        excerpt=payload.excerpt,
        summary_zh=payload.summary_zh,
        tags=payload.tags,
        source_kind=SOURCE_MANUAL,
        processing_status=PROCESSING_READY,
        ai_status=AI_PENDING,
        dedupe_key=key,
        contributed_by_account_id=account_id,
        extracted_payload={"kind_source": kind_source},
        ai_meta={
            **({"summary_source": "manual"} if payload.summary_zh else {}),
            **({"tags_source": "manual"} if payload.tags else {}),
        },
    )
    session.add(material)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        existing = find_duplicate(session, direction.id, [key])
        if existing is not None:
            return existing, True
        raise LabDirectionError("duplicate", "该资料已存在，请刷新后查看", 409) from None
    add_event(
        session,
        direction.id,
        "material_added",
        actor_kind=actor_kind,
        actor_account_id=account_id,
        actor_admin_id=actor_admin_id,
        material_id=material.id,
        payload={"source_kind": SOURCE_MANUAL, "title": material.title},
    )
    direction.updated_at = _now()
    return material, False


def create_url(
    session: Session,
    direction: LabDirection,
    account_id: int | None,
    *,
    url: str,
    kind: str | None = None,
    actor_kind: str = ACTOR_MEMBER,
    actor_admin_id: int | None = None,
) -> tuple[LabDirectionMaterial, bool]:
    _ensure_capacity(session, direction)
    try:
        # Shape-only here: a public hostname may resolve to an internal proxy
        # locally (split-horizon DNS); the fetcher decides whether to fall back.
        assert_public_http_shape(url)
    except ValueError as exc:
        raise LabDirectionError("unsafe_url", str(exc), 422) from exc
    link_key = url_key(url)
    if link_key is None:
        raise LabDirectionError("bad_url", "请输入有效的链接", 422)
    # arXiv/DOI links must share the strong dedupe key with PDF uploads and manual
    # entries, otherwise the same paper can be added twice through different doors.
    arxiv_id = arxiv_id_from_url(url)
    doi = doi_from_url(url)
    keys = [key for key in (doi_key(doi), arxiv_key(arxiv_id), link_key) if key]
    existing = find_duplicate(session, direction.id, keys)
    if existing is not None:
        return existing, True
    selected_kind = kind if kind in ALLOWED_KINDS else None
    material_kind = selected_kind or infer_kind_from_url(url)
    kind_source = "user" if selected_kind else "auto"
    material = LabDirectionMaterial(
        direction_id=direction.id,
        kind=material_kind,
        title=url.strip()[:1000],
        url=url.strip(),
        doi=doi,
        arxiv_id=arxiv_id,
        source_kind=SOURCE_URL,
        processing_status=PROCESSING_EXTRACTING,
        ai_status=AI_PENDING,
        dedupe_key=keys[0],
        contributed_by_account_id=account_id,
        extracted_payload={"kind_source": kind_source},
    )
    session.add(material)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        existing = find_duplicate(session, direction.id, keys)
        if existing is not None:
            return existing, True
        raise LabDirectionError("duplicate", "该链接已存在，请刷新后查看", 409) from None
    add_event(
        session,
        direction.id,
        "material_added",
        actor_kind=actor_kind,
        actor_account_id=account_id,
        actor_admin_id=actor_admin_id,
        material_id=material.id,
        payload={"source_kind": SOURCE_URL, "url": material.url},
    )
    direction.updated_at = _now()
    return material, False


def create_from_library(
    session: Session,
    direction: LabDirection,
    account_id: int | None,
    *,
    paper_ids: list[int],
    kind: str | None = None,
    actor_kind: str = ACTOR_MEMBER,
    actor_admin_id: int | None = None,
    entry_point: str = "library",
) -> dict[str, list[dict[str, object]]]:
    session.refresh(direction, with_for_update=True)
    if direction.status != DIRECTION_ACTIVE:
        _ensure_capacity(session, direction)
    unique_ids = list(dict.fromkeys(paper_ids))[:20]
    from app.services.material_candidates import readable_papers_filter, review_source_visible

    paper_query = (
        select(Paper, PaperSummary)
        .outerjoin(PaperSummary, PaperSummary.paper_id == Paper.id)
        .where(Paper.id.in_(unique_ids))
    )
    if actor_kind != ACTOR_ADMIN and account_id is not None:
        paper_query = paper_query.where(readable_papers_filter(account_id))
    rows = session.execute(paper_query).all()
    papers = {paper.id: (paper, summary) for paper, summary in rows}
    created: list[dict[str, object]] = []
    skipped: list[dict[str, object]] = []
    capacity = _settings().lab_max_materials_per_direction
    current = _material_count(session, direction.id)
    for paper_id in unique_ids:
        pair = papers.get(paper_id)
        if pair is None:
            skipped.append({"paper_id": paper_id, "reason": "not_found"})
            continue
        paper, summary = pair
        keys = [
            doi_key(paper.doi),
            arxiv_key(paper.external_id if paper.source == "arxiv" else None),
            paper_key(paper.id),
        ]
        existing = find_duplicate(session, direction.id, [key for key in keys if key])
        if existing is not None:
            skipped.append(
                {"paper_id": paper_id, "reason": "duplicate", "material_id": existing.id}
            )
            continue
        if current >= capacity:
            raise LabDirectionError("direction_full", "该方向资料数量已达上限，请联系管理员", 422)
        key = best_dedupe_key(
            doi=paper.doi,
            arxiv_id=paper.external_id if paper.source == "arxiv" else None,
            paper_id=paper.id,
        )
        from app.db.models import MemberProfile, MemberRecommendation
        from app.services.paper_reviews import current_review

        review = current_review(session, paper, _settings())
        if (
            review is not None
            and actor_kind != ACTOR_ADMIN
            and account_id is not None
            and not review_source_visible(session, review.usage or {}, account_id)
        ):
            review = None
        recommendation = (
            session.scalar(
                select(MemberRecommendation)
                .join(
                    MemberProfile,
                    MemberProfile.id == MemberRecommendation.member_profile_id,
                )
                .join(MemberAccount, MemberAccount.open_id == MemberProfile.open_id)
                .where(
                    MemberAccount.id == account_id,
                    MemberRecommendation.paper_id == paper.id,
                )
                .order_by(MemberRecommendation.recommended_at.desc())
                .limit(1)
            )
            if account_id
            else None
        )
        material = LabDirectionMaterial(
            direction_id=direction.id,
            kind=kind or KIND_PAPER,
            title=paper.title,
            authors=list(paper.authors or []),
            year=paper.published_at.year if paper.published_at else None,
            doi=normalize_doi(paper.doi),
            arxiv_id=normalize_arxiv(paper.external_id if paper.source == "arxiv" else None),
            url=paper.url,
            abstract=paper.abstract,
            summary_zh=summary.summary_zh if summary is not None else None,
            tags=list(summary.keywords or [])[:5] if summary is not None else [],
            source_kind=SOURCE_LIBRARY,
            processing_status=PROCESSING_READY,
            ai_status=AI_SKIPPED if summary is not None else AI_PENDING,
            dedupe_key=key,
            paper_id=paper.id,
            contributed_by_account_id=account_id,
            extracted_payload={
                "library_source": paper.source,
                "kind_source": "library",
                "entry_point": entry_point,
                "recommendation_id": recommendation.id if recommendation else None,
                "recommendation_chat_id": recommendation.chat_id if recommendation else None,
                "paper_review_id": review.id if review else None,
                "paper_quality_score": review.quality_score if review else None,
                "paper_assets": review.result.get("assets", []) if review else [],
            },
        )
        try:
            with session.begin_nested():
                session.add(material)
                session.flush()
        except IntegrityError:
            duplicate = find_duplicate(session, direction.id, [key for key in keys if key])
            if duplicate is None:
                raise
            skipped.append(
                {"paper_id": paper_id, "reason": "duplicate", "material_id": duplicate.id}
            )
            continue
        add_event(
            session,
            direction.id,
            "material_added",
            actor_kind=actor_kind,
            actor_account_id=account_id,
            actor_admin_id=actor_admin_id,
            material_id=material.id,
            payload={
                "source_kind": SOURCE_LIBRARY,
                "paper_id": paper.id,
                "entry_point": entry_point,
                "review_id": review.id if review else None,
                "recommendation_id": recommendation.id if recommendation else None,
            },
        )
        created.append(serialize_material(material, contributor=None))
        current += 1
    if created:
        direction.updated_at = _now()
        direction.profile_status = "pending"
        direction.profile_input_hash = ""
    return {"created": created, "skipped": skipped}


def clean_filename(filename: str | None) -> str | None:
    if not filename:
        return None
    text = Path(filename).name
    text = re.sub(r"[\x00-\x1f\x7f]+", "", text).strip()
    return text[:255] or None


def load_material(
    session: Session, direction_id: int, material_id: int, *, include_removed: bool = False
) -> LabDirectionMaterial:
    material = session.get(LabDirectionMaterial, material_id)
    if material is None or material.direction_id != direction_id:
        raise LabDirectionError("not_found", "资料不存在", 404)
    if material.removed_at is not None and not include_removed:
        raise LabDirectionError("not_found", "资料不存在", 404)
    return material


def can_manage_material(
    material: LabDirectionMaterial,
    direction: LabDirection,
    account_id: int,
    *,
    is_admin: bool,
) -> bool:
    if direction.status == DIRECTION_ARCHIVED:
        return False
    if is_admin:
        return True
    if direction.owner_account_id == account_id:
        return True
    return material.contributed_by_account_id == account_id


def serialize_material(
    material: LabDirectionMaterial,
    *,
    contributor: MemberAccount | None = None,
    names: dict[str, str] | None = None,
    viewer_account_id: int | None = None,
    is_admin: bool = False,
    direction: LabDirection | None = None,
) -> dict[str, object]:
    can_edit = False
    if direction is not None:
        can_edit = can_manage_material(
            material, direction, viewer_account_id or 0, is_admin=is_admin
        )
    return {
        "id": material.id,
        "direction_id": material.direction_id,
        "kind": material.kind,
        "kind_source": (material.extracted_payload or {}).get("kind_source")
        or ("library" if material.source_kind == SOURCE_LIBRARY else "auto"),
        "fetch_provider": (material.extracted_payload or {}).get("fetch_provider"),
        "fetch_fallback": (material.extracted_payload or {}).get("fetch_fallback"),
        "fetch_body_chars": (material.extracted_payload or {}).get("fetch_body_chars"),
        "title": material.title,
        "authors": material.authors,
        "year": material.year,
        "venue": material.venue,
        "doi": material.doi,
        "arxiv_id": material.arxiv_id,
        "url": material.url,
        "abstract": material.abstract,
        "excerpt": material.excerpt,
        "summary_zh": material.summary_zh,
        "tags": material.tags,
        "source_kind": material.source_kind,
        "processing_status": material.processing_status,
        "ai_status": material.ai_status,
        "error_message": material.error_message,
        "has_file": material.file_id is not None,
        "paper_id": material.paper_id,
        "paper_review_id": (material.extracted_payload or {}).get("paper_review_id"),
        "paper_quality_score": (material.extracted_payload or {}).get("paper_quality_score"),
        "paper_assets": (material.extracted_payload or {}).get("paper_assets", []),
        "entry_point": (material.extracted_payload or {}).get("entry_point"),
        "duplicate_of_material_id": material.duplicate_of_material_id,
        "contributor": (
            {
                "account_id": contributor.id,
                "username": contributor.username,
                "display_name": (names or {}).get(contributor.open_id)
                or contributor.display_name
                or contributor.username,
            }
            if contributor is not None
            else None
        ),
        "created_at": material.created_at,
        "updated_at": material.updated_at,
        "can_edit": can_edit,
        "can_delete": can_edit,
        "can_retry": can_edit
        and (material.processing_status == PROCESSING_FAILED or material.ai_status == "failed"),
    }


def list_materials(
    session: Session,
    direction: LabDirection,
    *,
    kind: str | None = None,
    status: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
    viewer_account_id: int | None = None,
    is_admin: bool = False,
) -> dict[str, object]:
    page = max(1, page)
    page_size = min(max(1, page_size), MAX_PAGE_SIZE)
    filters: list[Any] = [
        LabDirectionMaterial.direction_id == direction.id,
        LabDirectionMaterial.removed_at.is_(None),
    ]
    if kind:
        filters.append(LabDirectionMaterial.kind == kind)
    if status:
        filters.append(LabDirectionMaterial.processing_status == status)
    if q:
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(
                LabDirectionMaterial.title.ilike(pattern),
                LabDirectionMaterial.doi.ilike(pattern),
                LabDirectionMaterial.summary_zh.ilike(pattern),
                cast(LabDirectionMaterial.tags, Text).ilike(pattern),
            )
        )
    total = (
        session.scalar(select(func.count(LabDirectionMaterial.id)).where(*filters)) or 0
    )
    rows = list(
        session.scalars(
            select(LabDirectionMaterial)
            .where(*filters)
            .order_by(LabDirectionMaterial.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    account_ids = {
        row.contributed_by_account_id for row in rows if row.contributed_by_account_id
    }
    accounts = (
        {
            row.id: row
            for row in session.scalars(
                select(MemberAccount).where(MemberAccount.id.in_(account_ids))
            )
        }
        if account_ids
        else {}
    )
    names = resolve_account_names(session, accounts.values())
    items = [
        serialize_material(
            row,
            contributor=accounts.get(row.contributed_by_account_id)
            if row.contributed_by_account_id
            else None,
            names=names,
            viewer_account_id=viewer_account_id,
            is_admin=is_admin,
            direction=direction,
        )
        for row in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def update_material(
    session: Session,
    material: LabDirectionMaterial,
    direction: LabDirection,
    account_id: int,
    payload: LabMaterialPatch,
    *,
    is_admin: bool,
) -> LabDirectionMaterial:
    if not can_manage_material(material, direction, account_id, is_admin=is_admin):
        raise LabDirectionError("forbidden", "没有权限编辑该资料", 403)
    data = payload.model_dump(exclude_unset=True)
    if "doi" in data:
        data["doi"] = normalize_doi(data["doi"])
    if "arxiv_id" in data:
        data["arxiv_id"] = normalize_arxiv(data["arxiv_id"])
    old_summary = material.summary_zh
    old_tags = list(material.tags or [])
    for key, value in data.items():
        setattr(material, key, value)
    if "doi" in data and material.doi:
        candidate = doi_key(material.doi)
        if candidate:
            promote_dedupe_key(session, material, candidate)
    elif "arxiv_id" in data and material.arxiv_id:
        candidate = arxiv_key(material.arxiv_id)
        if candidate:
            promote_dedupe_key(session, material, candidate)
    if "kind" in data:
        extracted = dict(material.extracted_payload or {})
        extracted["kind_source"] = "user"
        material.extracted_payload = extracted
    meta = dict(material.ai_meta or {})
    # Only mark as manual when the user actually changed the field; editing
    # the title must not freeze an AI-generated summary.
    if "summary_zh" in data and data["summary_zh"] != old_summary:
        meta["summary_source"] = "manual"
    if "tags" in data and data["tags"] != old_tags:
        meta["tags_source"] = "manual"
    material.ai_meta = meta
    material.updated_at = _now()
    direction.updated_at = _now()
    add_event(
        session,
        direction.id,
        "material_edited",
        actor_kind="admin" if is_admin else ACTOR_MEMBER,
        actor_account_id=None if is_admin else account_id,
        material_id=material.id,
        payload={"fields": sorted(data)},
    )
    return material


def soft_delete_material(
    session: Session,
    material: LabDirectionMaterial,
    direction: LabDirection,
    account_id: int,
    *,
    is_admin: bool,
) -> None:
    if not can_manage_material(material, direction, account_id, is_admin=is_admin):
        raise LabDirectionError("forbidden", "没有权限删除该资料", 403)
    material.removed_at = _now()
    material.removed_by_account_id = None if is_admin else account_id
    if material.file_id is not None:
        file_row = session.get(LabMaterialFile, material.file_id)
        if file_row is not None:
            file_row.deleted_at = _now()
    direction.updated_at = _now()
    add_event(
        session,
        direction.id,
        "material_removed",
        actor_kind="admin" if is_admin else ACTOR_MEMBER,
        actor_account_id=None if is_admin else account_id,
        material_id=material.id,
    )


def retry_material(
    session: Session,
    material: LabDirectionMaterial,
    direction: LabDirection,
    account_id: int,
    *,
    is_admin: bool,
) -> str:
    if not can_manage_material(material, direction, account_id, is_admin=is_admin):
        raise LabDirectionError("forbidden", "没有权限重试该资料", 403)
    if material.processing_status == PROCESSING_FAILED:
        material.processing_status = PROCESSING_UPLOADED
        material.error_message = None
        mode = "process"
    elif material.ai_status == AI_FAILED:
        material.ai_status = AI_PENDING
        material.error_message = None
        mode = "enrich"
    else:
        raise LabDirectionError("not_failed", "该资料当前无需重试", 409)
    material.updated_at = _now()
    direction.updated_at = _now()
    add_event(
        session,
        direction.id,
        "material_retried",
        actor_kind="admin" if is_admin else ACTOR_MEMBER,
        actor_account_id=None if is_admin else account_id,
        material_id=material.id,
        payload={"mode": mode},
    )
    return mode


def apply_ai_result(
    session: Session,
    material: LabDirectionMaterial,
    summary_zh: str,
    tags: list[str],
    *,
    kind: str | None = None,
    title: str | None,
    authors: list[str],
    year: int | None,
    doi: str | None,
) -> None:
    """Fill only empty fields; never overwrite manual summaries, tags or kind."""
    meta = dict(material.ai_meta or {})
    if meta.get("summary_source") != "manual":
        material.summary_zh = summary_zh[:120]
    if tags and meta.get("tags_source") != "manual":
        material.tags = tags[:5]
    payload = dict(material.extracted_payload or {})
    # Priority is user > structural rule > AI > default: a DOI/arXiv/domain
    # decision already made stays attributed to the rule.
    if (
        kind in ALLOWED_KINDS
        and payload.get("kind_source") != "user"
        and (not payload.get("kind_source") or material.kind == KIND_OTHER)
    ):
        material.kind = kind
        payload["kind_source"] = "ai"
        material.extracted_payload = payload
    if not material.title.strip() and title:
        material.title = title[:1000]
    if not material.authors and authors:
        material.authors = authors[:20]
    if material.year is None and year:
        material.year = year
    if not material.doi and doi:
        normalized = normalize_doi(doi)
        if normalized:
            material.doi = normalized
            promote_dedupe_key(session, material, doi_key(normalized))
    material.ai_status = AI_SUCCEEDED
    material.updated_at = _now()


def mark_ai_failed(
    session: Session, material: LabDirectionMaterial, message: str, *, skipped: bool = False
) -> None:
    material.ai_status = AI_SKIPPED if skipped else AI_FAILED
    material.error_message = message[:500]
    material.updated_at = _now()
    ai_meta = dict(material.ai_meta or {})
    ai_meta["error"] = message[:300]
    material.ai_meta = ai_meta


def paper_search(
    session: Session, q: str, *, limit: int = 20, account_id: int | None = None
) -> list[dict[str, object]]:
    query = (
        select(Paper, PaperSummary)
        .outerjoin(PaperSummary, PaperSummary.paper_id == Paper.id)
        .order_by(Paper.published_at.desc())
        .limit(min(max(1, limit), 50))
    )
    if account_id is not None:
        from app.services.material_candidates import readable_papers_filter

        query = query.where(readable_papers_filter(account_id))
    text = (q or "").strip()
    if text:
        pattern = f"%{text}%"
        query = query.where(
            or_(
                Paper.title.ilike(pattern),
                Paper.external_id.ilike(pattern),
                Paper.doi.ilike(pattern),
            )
        )
    return [
        {
            "paper_id": paper.id,
            "title": paper.title,
            "authors": list(paper.authors or [])[:5],
            "year": paper.published_at.year if paper.published_at else None,
            "doi": paper.doi,
            "source": paper.source,
            "has_summary": summary is not None,
        }
        for paper, summary in session.execute(query).all()
    ]


def cleanup_removed_files(session: Session, *, limit: int = 200) -> int:
    from datetime import timedelta

    cutoff = _now() - timedelta(days=30)
    rows = list(
        session.scalars(
            select(LabMaterialFile)
            .where(
                LabMaterialFile.deleted_at.is_not(None),
                LabMaterialFile.deleted_at < cutoff,
            )
            .order_by(LabMaterialFile.id.asc())
            .limit(limit)
        )
    )
    deleted = 0
    for row in rows:
        remove_storage_key(row.storage_key)
        session.delete(row)
        deleted += 1
    session.flush()
    return deleted + cleanup_orphan_files(session, limit=limit)


def cleanup_orphan_files(
    session: Session, *, older_than_hours: int = 24, limit: int = 200
) -> int:
    """Remove files written by a failed transaction but never linked in the DB."""
    from datetime import timedelta

    settings = _settings()
    root = _storage_root(settings)
    if not root.exists():
        return 0
    known = set(session.scalars(select(LabMaterialFile.storage_key)))
    cutoff = (_now() - timedelta(hours=older_than_hours)).timestamp()
    deleted = 0
    for path in root.glob("*/*.pdf"):
        if deleted >= limit:
            break
        key = path.relative_to(root).as_posix()
        if key in known or not re.fullmatch(r"\d+/[a-f0-9]{32}\.pdf", key):
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                deleted += 1
        except OSError:
            continue
    return deleted


def expire_stale_materials(session: Session, *, limit: int = 200) -> dict[str, int]:
    """Unstick rows whose worker died instead of leaving them processing forever."""
    from datetime import timedelta

    cutoff = _now() - timedelta(seconds=_settings().lab_processing_timeout_seconds)
    processing = list(
        session.scalars(
            select(LabDirectionMaterial)
            .where(
                LabDirectionMaterial.processing_status.in_(
                    (PROCESSING_UPLOADED, PROCESSING_EXTRACTING)
                ),
                LabDirectionMaterial.updated_at < cutoff,
            )
            .with_for_update(skip_locked=True)
            .limit(limit)
        )
    )
    for material in processing:
        material.processing_status = PROCESSING_FAILED
        material.error_message = "处理超时，请重试"
        material.updated_at = _now()
    ai_rows = list(
        session.scalars(
            select(LabDirectionMaterial)
            .where(
                LabDirectionMaterial.ai_status == "running",
                LabDirectionMaterial.updated_at < cutoff,
            )
            .with_for_update(skip_locked=True)
            .limit(limit)
        )
    )
    for material in ai_rows:
        material.ai_status = AI_FAILED
        material.error_message = "AI 摘要超时，请重试"
        material.updated_at = _now()
    session.flush()
    return {"processing": len(processing), "ai": len(ai_rows)}
