"""Representative-paper ingestion for research directions (PRD 2.4, 5.2).

All network access goes through safe_http so private/link-local targets stay
blocked.  Parsing is deliberately bounded: title/metadata/abstract and a short
text excerpt only; no OCR and no full-text storage.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from difflib import SequenceMatcher
from statistics import median
from typing import Any
from urllib.parse import quote, urlparse

import feedparser
import pypdfium2 as pdfium  # type: ignore[import-untyped]
from pypdf import PdfReader
from pypdfium2 import raw as pdfium_raw
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Paper
from app.db.models_research_directions import (
    PARSE_AMBIGUOUS,
    PARSE_FAILED,
    PARSE_PENDING,
    PARSE_RESOLVED,
    PARSE_USER_ONLY,
    DirectionPaperReference,
)
from app.services.paper_documents import PDFIUM_LOCK
from app.services.pdf_text import extracted_text
from app.services.research_directions import (
    DirectionError,
    add_event,
    draft_scope,
    lock_direction,
    payload_of,
)
from app.services.safe_http import UnsafeUrlError, fetch_public_http

DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.IGNORECASE)
ARXIV_RE = re.compile(
    r"(?:arxiv[:\s/]*)?(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?",
    re.IGNORECASE,
)
MAX_EXCERPT_CHARS = 6000
USER_AGENT = "ResearchRadar/1.0 (representative-paper resolver)"


def normalize_doi(value: str) -> str | None:
    text = value.strip()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^doi:\s*", "", text, flags=re.IGNORECASE)
    match = DOI_RE.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,;").lower()


def normalize_arxiv(value: str) -> str | None:
    text = value.strip()
    text = re.sub(r"^https?://arxiv\.org/(?:abs|pdf)/", "", text, flags=re.IGNORECASE)
    match = ARXIV_RE.search(text)
    if not match:
        return None
    base, version = match.group(1), match.group(2) or ""
    return f"{base}{version}"


def arxiv_base(value: str) -> str:
    return re.sub(r"v\d+$", "", value)


def normalize_title(value: str) -> str:
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", value.casefold())
    return " ".join(text.split())


def title_similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, normalize_title(left), normalize_title(right)).ratio()


def dedupe_key_for(input_kind: str, value: str) -> str:
    if input_kind == "doi":
        doi = normalize_doi(value)
        if doi is None:
            raise DirectionError("invalid_doi", "未识别到合法 DOI", 422)
        return f"doi:{doi}"
    if input_kind == "arxiv":
        arxiv = normalize_arxiv(value)
        if arxiv is None:
            raise DirectionError("invalid_arxiv", "未识别到合法 arXiv 编号", 422)
        return f"arxiv:{arxiv_base(arxiv)}"
    if input_kind == "pdf_upload":
        return f"file:{value}"
    if input_kind == "url":
        parsed = urlparse(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise DirectionError("invalid_url", "请输入公开可访问的 http(s) 链接", 422)
        return f"url:{value.strip().lower().rstrip('/')}"
    return f"title:{normalize_title(value)[:180]}"


def _year(published_at: object) -> int | None:
    return published_at.year if hasattr(published_at, "year") else None


def _apply_paper(ref: DirectionPaperReference, paper: Paper) -> None:
    ref.paper_id = paper.id
    ref.title = paper.title
    ref.authors = list(paper.authors or [])
    ref.year = _year(paper.published_at)
    ref.abstract = paper.abstract
    ref.url = paper.url
    ref.canonical_doi = (paper.doi or "").lower() or ref.canonical_doi
    if paper.source == "arxiv":
        ref.canonical_arxiv = paper.external_id
    ref.material_level = "abstract" if (paper.abstract or "").strip() else "metadata"
    ref.source = paper.source or "local"
    ref.parse_status = PARSE_RESOLVED
    ref.parse_error = None


def _apply_candidate(ref: DirectionPaperReference, candidate: dict[str, object]) -> None:
    ref.title = str(candidate.get("title") or "")[:1000] or ref.title
    authors = candidate.get("authors")
    ref.authors = [str(item)[:200] for item in authors] if isinstance(authors, list) else []
    year = candidate.get("year")
    ref.year = int(year) if isinstance(year, int) else None
    ref.abstract = str(candidate.get("abstract") or "")[:MAX_EXCERPT_CHARS] or None
    ref.url = str(candidate.get("url") or "") or None
    doi = candidate.get("doi")
    ref.canonical_doi = normalize_doi(str(doi)) if doi else None
    arxiv = candidate.get("arxiv")
    ref.canonical_arxiv = normalize_arxiv(str(arxiv)) if arxiv else None
    paper_id = candidate.get("paper_id")
    ref.paper_id = int(paper_id) if isinstance(paper_id, int) else None
    ref.source = str(candidate.get("source") or "crossref")[:20]
    ref.material_level = "abstract" if (ref.abstract or "").strip() else "metadata"
    ref.parse_status = PARSE_RESOLVED
    ref.parse_error = None


def find_local_by_doi(
    session: Session, doi: str, *, account_id: int | None = None
) -> Paper | None:
    query = select(Paper).where(func.lower(Paper.doi) == doi.lower())
    if account_id is not None:
        from app.services.material_candidates import readable_papers_filter

        query = query.where(readable_papers_filter(account_id))
    return session.scalar(query.limit(1))


def find_local_by_arxiv(
    session: Session, arxiv: str, *, account_id: int | None = None
) -> Paper | None:
    base = arxiv_base(arxiv)
    query = select(Paper).where(Paper.source == "arxiv", Paper.external_id == base)
    if account_id is not None:
        from app.services.material_candidates import readable_papers_filter

        query = query.where(readable_papers_filter(account_id))
    return session.scalar(query.limit(1))


def search_local_title(
    session: Session, title: str, *, limit: int = 5, account_id: int | None = None
) -> list[Paper]:
    cleaned = title.strip()
    if len(cleaned) < 3:
        return []
    query = select(Paper).where(Paper.title.ilike(f"%{cleaned[:120]}%"))
    if account_id is not None:
        from app.services.material_candidates import readable_papers_filter

        query = query.where(readable_papers_filter(account_id))
    rows = list(session.scalars(query.limit(limit)))
    ranked = sorted(rows, key=lambda paper: title_similarity(cleaned, paper.title), reverse=True)
    return [paper for paper in ranked if title_similarity(cleaned, paper.title) >= 0.6]


def _http_json(url: str, *, settings: Settings, timeout: float = 12.0) -> dict[str, Any]:
    response = fetch_public_http(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=timeout,
        max_bytes=2 * 1024 * 1024,
    )
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


def crossref_by_doi(doi: str, *, settings: Settings) -> dict[str, object] | None:
    payload = _http_json(f"https://api.crossref.org/works/{quote(doi, safe='')}", settings=settings)
    message = payload.get("message")
    if not isinstance(message, dict):
        return None
    return _crossref_item(message)


def crossref_by_title(title: str, *, settings: Settings) -> list[dict[str, object]]:
    payload = _http_json(
        "https://api.crossref.org/works?"
        + "&".join(
            [
                f"query.title={quote(title[:200], safe='')}",
                "rows=5",
                "select=DOI,title,author,abstract,issued,URL,container-title,type",
            ]
        ),
        settings=settings,
    )
    message = payload.get("message")
    items = message.get("items") if isinstance(message, dict) else None
    if not isinstance(items, list):
        return []
    candidates = []
    for item in items:
        if not isinstance(item, dict):
            continue
        candidate = _crossref_item(item)
        if candidate and title_similarity(title, str(candidate.get("title") or "")) >= 0.8:
            candidates.append(candidate)
    return candidates


def _crossref_item(item: dict[str, Any]) -> dict[str, object] | None:
    titles = item.get("title")
    title = str(titles[0]) if isinstance(titles, list) and titles else ""
    if not title:
        return None
    authors: list[str] = []
    raw_authors = item.get("author")
    if isinstance(raw_authors, list):
        for author in raw_authors:
            if not isinstance(author, dict):
                continue
            name = " ".join(
                str(author.get(key) or "").strip()
                for key in ("given", "family")
                if str(author.get(key) or "").strip()
            )
            if name:
                authors.append(name)
    year = None
    issued = item.get("issued")
    if isinstance(issued, dict):
        parts = issued.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            first = parts[0][0]
            year = first if isinstance(first, int) else None
    return {
        "title": title[:1000],
        "authors": authors[:20],
        "year": year,
        "doi": item.get("DOI"),
        "url": item.get("URL"),
        "abstract": _strip_tags(str(item.get("abstract") or "")) or None,
        "source": "crossref",
    }


def _strip_tags(value: str) -> str:
    return re.sub(r"<[^>]+>", " ", value).strip()


def arxiv_by_id(arxiv: str, *, settings: Settings) -> list[dict[str, object]]:
    base = arxiv_base(arxiv)
    response = fetch_public_http(
        f"https://export.arxiv.org/api/query?id_list={quote(base, safe='')}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/atom+xml"},
        timeout=15.0,
        max_bytes=2 * 1024 * 1024,
    )
    parsed = feedparser.parse(response.content)
    results: list[dict[str, object]] = []
    for entry in parsed.entries:
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        results.append(
            {
                "title": re.sub(r"\s+", " ", title)[:1000],
                "authors": [
                    str(getattr(author, "name", ""))[:200]
                    for author in entry.get("authors", [])
                    if getattr(author, "name", "")
                ],
                "year": None,
                "doi": entry.get("arxiv_doi") or None,
                "arxiv": base,
                "url": entry.get("link") or f"https://arxiv.org/abs/{base}",
                "abstract": re.sub(r"\s+", " ", str(entry.get("summary") or ""))[:MAX_EXCERPT_CHARS]
                or None,
                "source": "arxiv",
            }
        )
    return results


def _extract_meta(html: str) -> dict[str, str]:
    meta: dict[str, str] = {}

    def add(name: str, value: str) -> None:
        cleaned = _strip_tags(value).strip()
        if cleaned and name not in meta:
            meta[name] = cleaned[:1000]

    for match in re.finditer(
        r'<meta[^>]+(?:name|property)=["\']([^"\']+)["\'][^>]*content=["\']([^"\']*)["\']',
        html,
        re.IGNORECASE,
    ):
        add(match.group(1).lower(), match.group(2))
    for match in re.finditer(
        r'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:name|property)=["\']([^"\']+)["\']',
        html,
        re.IGNORECASE,
    ):
        add(match.group(2).lower(), match.group(1))
    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if title_match:
        add("title", title_match.group(1))
    return meta


def resolve_url(
    value: str, *, settings: Settings
) -> tuple[dict[str, object] | None, list[dict[str, object]]]:
    host = (urlparse(value.strip()).hostname or "").casefold()
    if host in {"doi.org", "dx.doi.org"}:
        doi = normalize_doi(value)
        candidate = crossref_by_doi(doi, settings=settings) if doi else None
        if candidate:
            candidate["url"] = candidate.get("url") or value.strip()
            return candidate, []
    if host in {"arxiv.org", "export.arxiv.org"}:
        arxiv = normalize_arxiv(value)
        candidates = arxiv_by_id(arxiv, settings=settings) if arxiv else []
        if len(candidates) == 1:
            return candidates[0], []
    response = fetch_public_http(
        value.strip(),
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf,*/*"},
        timeout=15.0,
        max_bytes=settings.rd_max_upload_mb * 1024 * 1024,
    )
    content_type = response.headers.get("content-type", "").lower()
    if "pdf" in content_type or response.content[:4] == b"%PDF":
        parsed = parse_pdf_bytes(
            response.content, settings=settings, source="pdf_url", url=str(response.url)
        )
        return parsed, []
    charset = response.encoding or "utf-8"
    html = response.content.decode(charset, errors="ignore")
    meta = _extract_meta(html)
    doi = normalize_doi(meta.get("citation_doi") or meta.get("doi") or "")
    title = (
        meta.get("citation_title")
        or meta.get("og:title")
        or meta.get("dc.title")
        or meta.get("title")
        or ""
    )
    if doi:
        candidate = crossref_by_doi(doi, settings=settings)
        if candidate:
            candidate["url"] = candidate.get("url") or value.strip()
            return candidate, []
        return {
            "title": title or doi,
            "doi": doi,
            "url": value.strip(),
            "source": "url",
        }, []
    if not title:
        raise UnsafeUrlError("页面未提供可识别的论文标题或 DOI")
    candidates = crossref_by_title(title, settings=settings)
    if len(candidates) == 1:
        return candidates[0], []
    if len(candidates) > 1:
        return None, candidates
    return {
        "title": title,
        "url": value.strip(),
        "source": "url",
    }, []


_ABSTRACT_HEADING = re.compile(r"^\s*(?:abstract\b|摘\s*要)\s*[:：.—–-]?\s*", re.I)
_BODY_HEADING = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:introduction|keywords|index terms|"
    r"background|引言|关键词)\b",
    re.I,
)
_HEADER_NOTICE = re.compile(
    r"^(?:arxiv:|copyright\b|proceedings of\b|published (?:as|in|at)\b|"
    r"preprint\b|under review\b|submitted (?:to|on)\b|doi:|https?://|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d)",
    re.I,
)
_AFFILIATION = re.compile(
    r"@|https?://|\b(?:university|universit[aäé]|laborator(?:y|ies)|"
    r"institute|institution|department|college|school of|correspondence)\b",
    re.I,
)


def _pdf_first_page_lines(textpage: Any) -> Iterator[tuple[str, float]]:
    chars: list[str] = []
    sizes: list[float] = []
    for index in range(min(textpage.count_chars(), 12_000)):
        char = chr(pdfium_raw.FPDFText_GetUnicode(textpage, index))
        if char in "\r\n":
            line = " ".join(extracted_text("".join(chars)).split())
            if line:
                yield line, median(sizes) if sizes else 0.0
            chars, sizes = [], []
        elif char.isprintable() or char == "\t":
            chars.append(char)
            if char.isalpha():
                size = pdfium_raw.FPDFText_GetFontSize(textpage, index)
                if size > 0:
                    sizes.append(size)
    line = " ".join(extracted_text("".join(chars)).split())
    if line:
        yield line, median(sizes) if sizes else 0.0


def _pdf_title_block(lines: list[tuple[str, float]]) -> tuple[str, list[str]]:
    front = []
    for line, size in lines:
        if _ABSTRACT_HEADING.match(line) or _BODY_HEADING.match(line):
            break
        front.append((line, size))
    front = front[:20]
    choices = [
        (index, size)
        for index, (line, size) in enumerate(front)
        if len(line) >= 4 and any(c.isalpha() for c in line) and not _HEADER_NOTICE.match(line)
    ]
    if not choices:
        return "", []
    peak = max(size for _, size in choices)
    start = next(index for index, size in choices if size >= peak * 0.94)
    end = start + 1
    while end < min(start + 4, len(front)):
        line, size = front[end]
        if not peak or size < peak * 0.94 or _HEADER_NOTICE.match(line):
            break
        end += 1
    return " ".join(line for line, _ in front[start:end]), [line for line, _ in front[end:]]


def _pdf_author_names(lines: list[str]) -> list[str]:
    block = []
    for line in lines:
        if _AFFILIATION.search(line) or _HEADER_NOTICE.match(line) or len(line) > 240:
            break
        block.append(line)
        if len(block) >= 5:
            break
    raw = " ".join(block)
    raw = re.sub(r"\d+(?:,\d+)*(?=\s+[^\W\d_])", ",", raw)
    raw = re.sub(r"\d+(?:,\d+)*|[♠♢♦♣♥∗*†‡¹²³⁴⁵]", "", raw)
    names = []
    for value in re.split(r"\s*,\s*|\s*;\s*|\s+\band\b\s+|^and\s+", raw, flags=re.I):
        name = " ".join(re.sub(r"^and\s+", "", value.strip(), flags=re.I).split())
        words = name.split()
        if (
            2 <= len(words) <= 6
            and len(name) <= 100
            and name[0].isupper()
            and all(c.isalpha() or c in " .-'’" for c in name)
        ):
            names.append(name)
    return list(dict.fromkeys(names))[:20]


def _pdf_abstract(lines: list[str]) -> str | None:
    paragraphs: list[str] = []
    started = False
    for line in lines:
        if not started:
            if heading := _ABSTRACT_HEADING.match(line):
                started = True
                paragraphs.append(line[heading.end():])
        elif _BODY_HEADING.match(line) or _HEADER_NOTICE.match(line):
            break
        else:
            paragraphs.append(line)
    abstract = " ".join(" ".join(paragraphs).split())
    return abstract[:1500] or None


def parse_pdf_bytes(
    data: bytes,
    *,
    settings: Settings,
    source: str,
    url: str | None = None,
) -> dict[str, object]:
    if data[:4] != b"%PDF":
        raise ValueError("不是有效的 PDF 文件")
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ValueError("PDF 已加密，无法读取")
    info: Any = reader.metadata or {}
    try:
        with PDFIUM_LOCK, pdfium.PdfDocument(data) as document:
            pages = []
            first_page = []
            for index in range(min(len(document), settings.rd_max_pdf_pages)):
                with closing(document[index]) as page, closing(page.get_textpage()) as textpage:
                    if index == 0:
                        first_page = list(_pdf_first_page_lines(textpage))
                    text = textpage.get_text_bounded()
                    # A discretionary hyphen is often encoded as U+0002 by TeX fonts.
                    text = re.sub(r"\x02(?:[ \t]*[\r\n]+)?", "", text)
                    pages.append(extracted_text(text))
                    if sum(map(len, pages)) >= MAX_EXCERPT_CHARS:
                        break
    except pdfium.PdfiumError as exc:
        raise ValueError("无法读取 PDF 文本") from exc
    text = "\n".join(pages).strip()
    if not any(c.isalpha() for c in text):
        raise ValueError("PDF 没有可提取文本（可能是扫描件），请手动填写论文信息")
    layout_title, author_block = _pdf_title_block(first_page)
    title = " ".join(extracted_text(str(info.get("/Title") or "")).split())
    if not title or title.casefold().endswith((".tex", ".pdf", ".docx")):
        title = layout_title
    if not title:
        raise ValueError("未找到可识别的论文标题，请手动填写论文信息")
    authors = _pdf_author_names([extracted_text(str(info.get("/Author") or ""))])
    if not authors:
        authors = _pdf_author_names(author_block)
    first_page_text = pages[0]
    arxiv_stamp = re.search(r"(?im)^\s*arxiv:\s*(\d{4}\.\d{4,5}(?:v\d+)?)", first_page_text)
    arxiv = arxiv_stamp.group(1) if arxiv_stamp else None
    publication = re.search(
        r"(?im)^(?:published (?:as|in|at)|proceedings of)\b[^\n]*?\b((?:19|20)\d{2})\b",
        first_page_text,
    )
    year = int(publication.group(1)) if publication else 2000 + int(arxiv[:2]) if arxiv else None
    doi_header = re.search(
        r"(?im)^\s*(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)(10\.[^\s]+)", first_page_text
    )
    doi = normalize_doi(doi_header.group(1)) if doi_header else None
    abstract = _pdf_abstract(text.splitlines())
    return {
        "title": title[:1000],
        "authors": authors,
        "year": year,
        "doi": doi,
        "arxiv": arxiv,
        "url": url or (f"https://arxiv.org/abs/{arxiv}" if arxiv else None),
        "abstract": abstract,
        "excerpt": text[:MAX_EXCERPT_CHARS],
        "source": source,
        "material_level": "fulltext_excerpt",
    }


def resolve_reference_entry(
    session: Session, ref: DirectionPaperReference
) -> DirectionPaperReference:
    """Dispatch sync parsing for every supported input kind.

    PDF uploads read the private copy; public PDF links are downloaded through
    safe_http with the feature's own size cap (never a global limit change).
    """
    settings = get_settings()
    try:
        if ref.input_kind == "pdf_upload":
            from app.services.direction_files import read_file_by_id

            if ref.private_file_id is None:
                raise ValueError("上传文件引用缺失")
            apply_pdf_candidate(
                session, ref, read_file_by_id(session, ref.private_file_id), settings=settings
            )
            ref.updated_at = datetime.now(UTC)
            return ref
        if ref.input_kind == "pdf_url":
            response = fetch_public_http(
                ref.raw_input,
                headers={"User-Agent": USER_AGENT, "Accept": "application/pdf"},
                timeout=20.0,
                max_bytes=settings.rd_max_upload_mb * 1024 * 1024,
            )
            if response.content[:4] != b"%PDF":
                raise ValueError("链接返回的不是 PDF 文件")
            apply_pdf_candidate(session, ref, response.content, settings=settings)
            ref.url = ref.raw_input
            ref.updated_at = datetime.now(UTC)
            return ref
    except DirectionError:
        raise
    except (UnsafeUrlError, ValueError) as exc:
        ref.parse_status = PARSE_FAILED
        ref.parse_error = str(exc)[:250]
        ref.updated_at = datetime.now(UTC)
        return ref
    except Exception as exc:  # noqa: BLE001 - network/parser failures keep the input
        ref.parse_status = PARSE_FAILED
        ref.parse_error = f"解析失败：{str(exc)[:200]}"
        ref.updated_at = datetime.now(UTC)
        return ref
    return resolve_reference(session, ref)


def resolve_reference(session: Session, ref: DirectionPaperReference) -> DirectionPaperReference:
    settings = get_settings()
    try:
        _resolve(session, ref, settings=settings)
    except DirectionError:
        raise
    except (UnsafeUrlError, ValueError) as exc:
        ref.parse_status = PARSE_FAILED
        ref.parse_error = str(exc)[:250]
    except Exception as exc:  # external timeout/limit: keep the input and allow retry
        ref.parse_status = PARSE_FAILED
        ref.parse_error = f"解析失败：{str(exc)[:200]}"
    ref.updated_at = datetime.now(UTC)
    return ref


def _resolve(session: Session, ref: DirectionPaperReference, *, settings: Settings) -> None:
    from app.db.models_research_directions import ResearchDirection

    owner_direction = session.get(ResearchDirection, ref.direction_id)
    owner_account_id = owner_direction.owner_account_id if owner_direction is not None else None
    kind = ref.input_kind
    value = ref.raw_input
    if kind == "doi":
        doi = normalize_doi(value)
        if doi is None:
            raise DirectionError("invalid_doi", "未识别到合法 DOI", 422)
        ref.canonical_doi = doi
        local = find_local_by_doi(session, doi, account_id=owner_account_id)
        if local is not None:
            _apply_paper(ref, local)
            return
        candidate = crossref_by_doi(doi, settings=settings)
        if candidate is None:
            ref.parse_status = PARSE_FAILED
            ref.parse_error = "Crossref 未找到该 DOI，可补充标题或摘要后重试"
            return
        _apply_candidate(ref, candidate)
        return
    if kind == "arxiv":
        arxiv = normalize_arxiv(value)
        if arxiv is None:
            raise DirectionError("invalid_arxiv", "未识别到合法 arXiv 编号", 422)
        ref.canonical_arxiv = arxiv
        local = find_local_by_arxiv(session, arxiv, account_id=owner_account_id)
        if local is not None:
            _apply_paper(ref, local)
            return
        candidates = arxiv_by_id(arxiv, settings=settings)
        if not candidates:
            ref.parse_status = PARSE_FAILED
            ref.parse_error = "arXiv 未返回该编号的元数据"
            return
        _apply_candidate(ref, candidates[0])
        return
    if kind == "title":
        cleaned = value.strip()
        ref.title = cleaned[:1000]
        title_matches = search_local_title(session, cleaned, account_id=owner_account_id)
        if len(title_matches) == 1:
            _apply_paper(ref, title_matches[0])
            return
        if len(title_matches) > 1:
            ref.candidates = [
                {
                    "paper_id": paper.id,
                    "title": paper.title,
                    "authors": list(paper.authors or []),
                    "year": _year(paper.published_at),
                    "doi": paper.doi,
                    "arxiv": paper.external_id if paper.source == "arxiv" else None,
                    "url": paper.url,
                    "abstract": paper.abstract,
                    "source": paper.source,
                }
                for paper in title_matches
            ]
            ref.parse_status = PARSE_AMBIGUOUS
            ref.material_level = "title_only"
            return
        candidates = crossref_by_title(cleaned, settings=settings)
        if len(candidates) == 1:
            _apply_candidate(ref, candidates[0])
            return
        if len(candidates) > 1:
            ref.candidates = candidates
            ref.parse_status = PARSE_AMBIGUOUS
            ref.material_level = "title_only"
            return
        ref.parse_status = PARSE_USER_ONLY
        ref.material_level = "title_only"
        ref.source = "manual"
        ref.parse_error = None
        return
    if kind == "url":
        host = (urlparse(value.strip()).hostname or "").casefold()
        local = None
        if host in {"doi.org", "dx.doi.org"}:
            doi = normalize_doi(value)
            local = find_local_by_doi(session, doi, account_id=owner_account_id) if doi else None
        elif host in {"arxiv.org", "export.arxiv.org"}:
            arxiv = normalize_arxiv(value)
            local = (
                find_local_by_arxiv(session, arxiv, account_id=owner_account_id)
                if arxiv
                else None
            )
        if local is not None:
            _apply_paper(ref, local)
            return
        candidate, candidates = resolve_url(value, settings=settings)
        if candidate is not None:
            _apply_candidate(ref, candidate)
            return
        ref.candidates = candidates
        ref.parse_status = PARSE_AMBIGUOUS
        ref.material_level = "title_only"
        return
    if kind in {"pdf_upload", "pdf_url"}:
        raise DirectionError("unsupported_kind", "PDF 解析由上传接口处理", 422)
    raise DirectionError("unsupported_kind", "不支持的代表论文输入方式", 422)


def create_reference(
    session: Session,
    account_id: int,
    direction_id: int,
    *,
    expected_revision: int,
    input_kind: str,
    raw_input: str,
    reference_role: str = "representative",
    dedupe_key: str | None = None,
    private_file_id: int | None = None,
) -> tuple[DirectionPaperReference, bool]:
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        raise DirectionError("archived", "已归档方向需先恢复再编辑", 409)
    if expected_revision != direction.draft_revision:
        raise DirectionError("revision_conflict", "草稿已被其他页面修改，请刷新后重试", 409)
    key = dedupe_key or dedupe_key_for(input_kind, raw_input)
    scope = draft_scope(direction.id)
    existing = session.scalar(
        select(DirectionPaperReference).where(
            DirectionPaperReference.scope_key == scope,
            DirectionPaperReference.dedupe_key == key,
        )
    )
    if existing is not None:
        return existing, True
    if input_kind not in {"pdf_upload", "pdf_url"} and not raw_input.strip():
        raise DirectionError("empty_input", "请输入论文标题、链接或标识符", 422)
    ref = DirectionPaperReference(
        direction_id=direction.id,
        draft_revision=direction.draft_revision,
        version_id=None,
        input_kind=input_kind,
        reference_role=reference_role,
        raw_input=raw_input.strip(),
        dedupe_key=key,
        scope_key=scope,
        parse_status=PARSE_PENDING,
        material_level="title_only",
        private_file_id=private_file_id,
    )
    session.add(ref)
    session.flush()
    payload = payload_of(direction)
    payload["draft_status"] = "draft"
    direction.draft_payload = payload
    direction.draft_status = "draft"
    direction.generated_revision = None
    direction.draft_revision += 1
    add_event(
        session,
        direction,
        "paper_add",
        actor_account_id=account_id,
        summary={"input_kind": input_kind, "ref_id": ref.id},
    )
    return ref, False


def apply_pdf_candidate(
    session: Session,
    ref: DirectionPaperReference,
    data: bytes,
    *,
    settings: Settings,
) -> None:
    try:
        candidate = parse_pdf_bytes(data, settings=settings, source=ref.input_kind, url=ref.url)
    except ValueError as exc:
        ref.parse_status = PARSE_FAILED
        ref.parse_error = str(exc)[:250]
        return
    _apply_candidate(ref, candidate)
    ref.material_level = str(candidate.get("material_level") or "fulltext_excerpt")
    ref.source = ref.input_kind


def verify_reference(
    session: Session,
    account_id: int,
    direction_id: int,
    *,
    expected_revision: int,
    ref_id: int,
    paper_id: int | None,
    candidate_index: int | None,
    verified: bool,
) -> DirectionPaperReference:
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        raise DirectionError("archived", "已归档方向需先恢复再编辑", 409)
    if expected_revision != direction.draft_revision:
        raise DirectionError("revision_conflict", "草稿已被其他页面修改，请刷新后重试", 409)
    ref = session.get(DirectionPaperReference, ref_id)
    if ref is None or ref.direction_id != direction.id or ref.version_id is not None:
        raise DirectionError("not_found", "代表论文条目不存在", 404)
    if paper_id is not None:
        from app.services.material_candidates import paper_readable

        paper = session.get(Paper, paper_id)
        if paper is None or not paper_readable(session, paper, account_id):
            raise DirectionError("not_found", "选中的论文不存在", 404)
        _apply_paper(ref, paper)
    elif candidate_index is not None:
        candidates = ref.candidates or []
        if candidate_index >= len(candidates):
            raise DirectionError("not_found", "候选论文不存在", 404)
        _apply_candidate(ref, candidates[candidate_index])
    if ref.parse_status == PARSE_AMBIGUOUS and candidate_index is None and paper_id is None:
        raise DirectionError("ambiguous", "请先选择对应论文，再核对身份", 422)
    if ref.parse_status in {PARSE_FAILED, PARSE_PENDING} or not (ref.title or "").strip():
        raise DirectionError("unresolved", "该条目尚未取得可核对标题", 422)
    ref.user_verified_at = datetime.now(UTC) if verified else None
    ref.updated_at = datetime.now(UTC)
    direction.generated_revision = None
    direction.draft_revision += 1
    payload = payload_of(direction)
    payload["draft_status"] = "draft"
    direction.draft_payload = payload
    direction.draft_status = "draft"
    add_event(
        session,
        direction,
        "paper_verify" if verified else "paper_unverify",
        actor_account_id=account_id,
        summary={"ref_id": ref.id},
    )
    session.flush()
    return ref


def edit_reference(
    session: Session,
    account_id: int,
    direction_id: int,
    ref_id: int,
    *,
    expected_revision: int,
    value: str | None,
    title: str | None,
    abstract: str | None,
) -> DirectionPaperReference:
    direction = lock_direction(session, account_id, direction_id)
    if direction.archived_at is not None:
        raise DirectionError("archived", "已归档方向需先恢复再编辑", 409)
    if direction.draft_revision != expected_revision:
        raise DirectionError("revision_conflict", "草稿已变化，请加载最新内容后重试", 409)
    ref = session.get(DirectionPaperReference, ref_id)
    if ref is None or ref.direction_id != direction_id or ref.version_id is not None:
        raise DirectionError("not_found", "代表论文不存在", 404)
    if value is not None and value.strip() != ref.raw_input and ref.input_kind != "pdf_upload":
        key = dedupe_key_for(ref.input_kind, value)
        other = session.scalar(
            select(DirectionPaperReference.id).where(
                DirectionPaperReference.scope_key == ref.scope_key,
                DirectionPaperReference.dedupe_key == key,
                DirectionPaperReference.id != ref.id,
            )
        )
        if other:
            raise DirectionError("duplicate_paper", "这条材料已经存在，请核对已有条目", 409)
        ref.raw_input = value.strip()
        ref.dedupe_key = key
        ref.title = None
        ref.abstract = None
        ref.authors = []
        ref.year = None
        ref.url = None
        ref.paper_id = None
        ref.canonical_doi = None
        ref.canonical_arxiv = None
        ref.candidates = []
        ref.parse_status = PARSE_PENDING
    elif title is not None or abstract is not None:
        if not (title or ref.title or "").strip():
            raise DirectionError("title_required", "请补充可核对的论文标题", 422)
        ref.title = (title or ref.title or "").strip()[:1000]
        ref.abstract = abstract.strip()[:4000] if abstract else None
        ref.material_level = "user_abstract" if ref.abstract else "title_only"
        ref.parse_status = PARSE_USER_ONLY
        ref.source = "user_edit"
        ref.paper_id = None
        ref.candidates = []
    ref.user_verified_at = None
    ref.parse_error = None
    ref.updated_at = datetime.now(UTC)
    direction.draft_revision += 1
    direction.generated_revision = None
    direction.draft_status = "draft"
    add_event(
        session, direction, "paper_edit", actor_account_id=account_id, summary={"ref_id": ref.id}
    )
    session.flush()
    return ref
