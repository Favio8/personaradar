"""Bounded full-document acquisition with page coverage and observed URLs."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import httpx
import trafilatura
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Paper
from app.db.models_paper_insights import PaperDocument
from app.services.pdf_text import extracted_text
from app.services.safe_http import assert_public_http_url, assert_public_peer, safe_article_url


class FulltextUnavailable(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class FullDocument:
    body: bytes
    url: str
    mime: str
    segments: list[dict[str, Any]]
    links: list[dict[str, Any]]
    coverage: dict[str, Any]


class DocumentLinks(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__()
        self.base = base
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a" and values.get("href"):
            url = safe_article_url(urljoin(self.base, values["href"] or ""))
            if url:
                self.links.append(url)


def observed_urls(text: str) -> list[str]:
    urls = [match.rstrip(".,;，。；]") for match in re.findall(r"https?://[^\s<>\"']+", text)]
    return list(dict.fromkeys(url for url in urls if safe_article_url(url)))


_PDF_META_NAMES = {
    "citation_pdf_url",
    "bepress_citation_pdf_url",
    "eprints.document_url",
}
_DEPRIORITIZED_PDF_TOKENS = (
    "supplementary",
    "supplement",
    "appendix",
    "privacy",
    "terms",
    "license",
    "cookie",
    "corrigendum",
    "erratum",
    "editorial",
)


class _HtmlPdfDiscoverer(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__()
        self.base = base
        self.meta_urls: list[str] = []
        self.anchor_urls: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._current_hint: list[str] = []

    def _clean(self, raw: str | None) -> str | None:
        value = (raw or "").strip()
        if not value:
            return None
        return safe_article_url(urljoin(self.base, value))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        values = {k.lower(): (v or "") for k, v in attrs}
        if lower == "meta":
            name = values.get("name", "").strip().casefold()
            if name in _PDF_META_NAMES:
                url = self._clean(values.get("content"))
                if url:
                    self.meta_urls.append(url)
        elif lower == "link":
            rel = values.get("rel", "").casefold()
            link_type = values.get("type", "").casefold()
            if "alternate" in rel and "pdf" in link_type:
                url = self._clean(values.get("href"))
                if url:
                    self.meta_urls.append(url)
        elif lower == "a" and values.get("href"):
            url = self._clean(values.get("href"))
            if url:
                self._current_href = url
                self._current_hint = [
                    values.get("title", ""),
                    values.get("aria-label", ""),
                    values.get("data-track-action", ""),
                    values.get("class", ""),
                ]

    def handle_data(self, data: str) -> None:
        if self._current_href is not None and len(self._current_hint) < 12:
            self._current_hint.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href is not None:
            self.anchor_urls.append((self._current_href, " ".join(self._current_hint)))
            self._current_href = None
            self._current_hint = []


def discover_html_pdf_urls(html: str, base_url: str, *, doi: str = "") -> list[str]:
    """Extract likely full-text PDF links from an article landing page."""
    parser = _HtmlPdfDiscoverer(base_url)
    with contextlib.suppress(Exception):
        parser.feed(html[:400_000])
    doi_slug = doi.strip().casefold()
    doi_tail = doi_slug.rsplit("/", 1)[-1] if "/" in doi_slug else doi_slug
    scored: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for idx, url in enumerate(parser.meta_urls):
        if url not in seen:
            seen.add(url)
            scored.append((0, idx, url))
    for idx, (url, hint) in enumerate(parser.anchor_urls):
        if url in seen:
            continue
        parsed = urlsplit(url)
        path_lower = parsed.path.casefold()
        hint_lower = hint.casefold()
        looks_like_pdf = (
            path_lower.endswith(".pdf")
            or "/pdf/" in path_lower
            or "/content/pdf/" in path_lower
            or ("pdf" in path_lower and ("download" in path_lower or "article" in path_lower))
            or ("download pdf" in hint_lower)
        )
        if not looks_like_pdf:
            continue
        seen.add(url)
        deprioritized = any(
            token in path_lower or token in hint_lower for token in _DEPRIORITIZED_PDF_TOKENS
        )
        matches_doi = bool(doi_tail and len(doi_tail) >= 4 and doi_tail in path_lower)
        priority = 3 if deprioritized else (1 if matches_doi or "download pdf" in hint_lower else 2)
        scored.append((priority, idx, url))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [url for _, _, url in scored[:6]]


def _extract_doi(paper: Paper) -> str:
    raw_doi = (paper.doi or "").strip()
    if raw_doi:
        return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.I).strip()
    for candidate in (paper.url or "", paper.external_id if paper.source == "crossref" else ""):
        match = re.search(r"(?:doi\.org/|^)(10\.\d{4,9}/\S+)", candidate.strip(), re.I)
        if match:
            return match.group(1).rstrip(".,;)")
    return ""


_DEFAULT_API_MAILTO = "personaradar@users.noreply.github.com"


def _oa_mailto(settings: Settings) -> str:
    raw = (settings.crossref_mailto or "").strip()
    if raw and "@" in raw and not raw.casefold().endswith(("@example.com", "@example.org")):
        return raw
    return _DEFAULT_API_MAILTO


def _discover_oa_pdf_urls(
    doi: str, settings: Settings, deadline: float
) -> tuple[list[str], bool]:
    """Query bounded open-access resolvers (OpenAlex, Unpaywall, Crossref, PMC) for a DOI PDF.

    Returns ``(pdf_urls, confirmed_closed)`` where ``confirmed_closed`` is True when an
    authoritative OA registry explicitly reports the work is closed access with no OA copy.
    """
    if not doi or deadline - time.monotonic() < 2.0:
        return [], False
    encoded = quote(doi, safe="")
    oa_mailto = _oa_mailto(settings)
    mailto = quote(oa_mailto, safe="@.")
    endpoints = (
        ("openalex", f"https://api.openalex.org/works/https://doi.org/{encoded}"),
        ("unpaywall", f"https://api.unpaywall.org/v2/{encoded}?email={mailto}"),
        ("crossref", f"https://api.crossref.org/works/{encoded}"),
        (
            "pmc",
            f"https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?ids={encoded}&format=json&tool=PersonaRadar&email={mailto}",
        ),
    )
    found: list[str] = []
    confirmed_closed = False
    for kind, endpoint in endpoints:
        sub_deadline = min(deadline, time.monotonic() + 5.0)
        if sub_deadline - time.monotonic() < 1.0:
            break
        try:
            body, _, _ = fetch_bytes(endpoint, settings, sub_deadline)
            payload = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        raw_candidates: list[Any] = []
        if kind == "openalex":
            best = payload.get("best_oa_location")
            primary = payload.get("primary_location")
            if isinstance(best, dict):
                raw_candidates.append(best.get("pdf_url"))
            if isinstance(primary, dict):
                raw_candidates.append(primary.get("pdf_url"))
            for loc in payload.get("locations") or []:
                if isinstance(loc, dict):
                    raw_candidates.append(loc.get("pdf_url"))
            oa = payload.get("open_access")
            if isinstance(oa, dict):
                raw_candidates.append(oa.get("oa_url"))
                if (
                    oa.get("is_oa") is False
                    and str(oa.get("oa_status") or "").casefold() == "closed"
                ):
                    confirmed_closed = True
        elif kind == "unpaywall":
            if payload.get("is_oa") is False and not payload.get("best_oa_location"):
                confirmed_closed = True
            best = payload.get("best_oa_location")
            if isinstance(best, dict):
                raw_candidates.append(best.get("url_for_pdf"))
            for loc in payload.get("oa_locations") or []:
                if isinstance(loc, dict):
                    raw_candidates.append(loc.get("url_for_pdf"))
        elif kind == "crossref":
            message = payload.get("message")
            if isinstance(message, dict):
                for link in message.get("link") or []:
                    if (
                        isinstance(link, dict)
                        and "pdf" in str(link.get("content-type", "")).lower()
                    ):
                        raw_candidates.append(link.get("URL"))
        elif kind == "pmc":
            for rec in payload.get("records") or []:
                if (
                    isinstance(rec, dict)
                    and (pmcid := str(rec.get("pmcid") or "").strip())
                    and re.fullmatch(r"PMC\d+", pmcid, re.I)
                ):
                    raw_candidates.append(
                        f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid.upper()}/pdf/"
                    )
        for candidate in raw_candidates:
            if (
                isinstance(candidate, str)
                and (safe := safe_article_url(candidate))
                and safe not in found
            ):
                found.append(safe)
        if found:
            break
    return found[:6], (confirmed_closed and not found)


def _host_request_headers(url: str, settings: Settings) -> dict[str, str]:
    parts = urlsplit(url)
    host = (parts.hostname or "").casefold()
    scheme = parts.scheme.casefold()
    mailto = _oa_mailto(settings)
    polite_ua = f"ResearchRadar/1.0 (mailto:{mailto})"
    if scheme == "https" and host == "api.openalex.org":
        key = settings.openalex_api_key.get_secret_value().strip()
        return {
            "User-Agent": polite_ua,
            **({"Authorization": f"Bearer {key}"} if key else {}),
        }
    if host in {"api.crossref.org", "api.unpaywall.org", "pmc.ncbi.nlm.nih.gov"}:
        return {"User-Agent": polite_ua}
    return {}


def fetch_bytes(url: str, settings: Settings, deadline: float) -> tuple[bytes, str, str]:
    limit = settings.topic_knowledge_max_file_mb * 1024 * 1024
    proxy = settings.topic_search_proxy or None
    trust_env = proxy is None
    with httpx.Client(
        proxy=proxy,
        trust_env=trust_env,
        follow_redirects=False,
        timeout=min(20, max(1, deadline - time.monotonic())),
    ) as client:
        for _ in range(6):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FulltextUnavailable("fetch_limit", "全文超出获取预算")
            assert_public_http_url(url, resolve=True, proxy_url=proxy, trust_env=trust_env)
            headers = {
                "User-Agent": "ResearchRadar/1.0",
                "Accept": "application/pdf, text/html;q=0.9, */*;q=0.5",
                **_host_request_headers(url, settings),
            }
            with client.stream(
                "GET",
                url,
                headers=headers,
                timeout=min(20.0, max(1.0, remaining)),
            ) as response:
                assert_public_peer(response, proxy_url=proxy, trust_env=trust_env)
                if response.is_redirect:
                    location = (response.headers.get("location") or "").strip()
                    if not location:
                        raise FulltextUnavailable("redirect_limit", "全文跳转缺少目标地址")
                    url = urljoin(url, location)
                    continue
                if response.status_code in (401, 402, 403):
                    raise FulltextUnavailable("access_restricted", "全文访问受限")
                response.raise_for_status()
                if response.status_code in (202, 203):
                    ctype = (response.headers.get("content-type") or "").casefold()
                    if "html" in ctype or not ctype:
                        raise FulltextUnavailable(
                            "access_restricted",
                            f"来源页面触发人机校验或访问受限（HTTP {response.status_code}），"
                            "无法自动获取公开 PDF",
                        )
                    raise FulltextUnavailable(
                        "unexpected_status",
                        f"来源站返回异常状态（HTTP {response.status_code}），未提供完整 PDF",
                    )
                if response.status_code != 200:
                    raise FulltextUnavailable(
                        "unexpected_status",
                        f"来源站返回异常状态（HTTP {response.status_code}），未提供完整 PDF",
                    )
                raw_length = (response.headers.get("content-length") or "").strip()
                if raw_length.isdigit() and int(raw_length) > limit:
                    raise FulltextUnavailable("document_too_large", "全文超过文件大小上限")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > limit or time.monotonic() >= deadline:
                        raise FulltextUnavailable("fetch_limit", "全文超出获取预算")
                return bytes(body), response.headers.get("content-type", ""), str(response.url)
    raise FulltextUnavailable("redirect_limit", "全文跳转次数过多")


_MAX_DOCUMENT_CHARS = 200_000


def parse_document(
    body: bytes,
    mime: str,
    url: str,
    settings: Settings,
    *,
    deadline: float | None = None,
) -> FullDocument:
    links: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    visual_pages: list[int] = []
    if body.startswith(b"%PDF"):
        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            raise FulltextUnavailable("encrypted", "PDF 已加密")
        if len(reader.pages) > settings.topic_knowledge_max_pages:
            raise FulltextUnavailable("page_limit", "PDF 页数超过完整评审上限")
        total_chars = 0
        for number, page in enumerate(reader.pages, 1):
            if deadline is not None and time.monotonic() >= deadline:
                raise FulltextUnavailable("parse_timeout", "PDF 解析超出时间预算")
            # Undefined glyphs can become NUL, which PostgreSQL JSONB rejects.
            text = extracted_text(page.extract_text() or "").strip()
            total_chars += len(text)
            if total_chars > _MAX_DOCUMENT_CHARS:
                raise FulltextUnavailable("text_limit", "全文超过完整处理字符上限")
            locator = f"pdf:{number}"
            has_visual = bool(page.images) or bool(
                re.search(r"(?:Figure|Fig\.|Table|图|表)\s*\d", text, re.I)
            )
            if has_visual or len(text) < 80:
                visual_pages.append(number)
            segments.append({"locator": locator, "text": text, "page": number})
            urls = observed_urls(text)
            for annotation in page.get("/Annots") or []:
                annot_obj: Any = (
                    annotation.get_object() if hasattr(annotation, "get_object") else None
                )
                action: Any = (
                    annot_obj.get("/A")
                    if annot_obj is not None and hasattr(annot_obj, "get")
                    else None
                )
                if action is not None and hasattr(action, "get_object"):
                    action = action.get_object()
                value = (
                    action.get("/URI")
                    if action is not None and hasattr(action, "get")
                    else None
                )
                if value and safe_article_url(clean_url := extracted_text(str(value))):
                    urls.append(clean_url)
            links.extend({"url": value, "locator": locator} for value in dict.fromkeys(urls))
        if visual_pages and not settings.paper_review_vision_enabled:
            raise FulltextUnavailable("vision_required", "图表或扫描页需要当前模型的视觉评审能力")
        coverage = {
            "complete": True,
            "pages": len(reader.pages),
            "read_pages": len(segments),
            "visual_pages": visual_pages,
            "format": "pdf",
        }
        mime = "application/pdf"
    else:
        html = body.decode("utf-8", "replace")
        text = str(trafilatura.extract(html, include_tables=True, include_comments=False) or "")
        text = text.replace("\x00", "\ufffd")
        complete = (
            len(text) >= 3000
            and bool(re.search(r"introduction|引言|绪论", text, re.I))
            and bool(re.search(r"conclusion|references|bibliography|结论|参考文献", text, re.I))
            and bool(re.search(r"method|experiment|proof|方法|实验|证明", text, re.I))
        )
        if not complete or re.search(r"<figure\b|class=[\"'][^\"']*ltx_figure", html, re.I):
            raise FulltextUnavailable("incomplete_html", "网页全文或关键图表覆盖不足，需要完整 PDF")
        parser = DocumentLinks(url)
        parser.feed(html)
        paragraphs = [text[start : start + 6000] for start in range(0, len(text), 6000)]
        segments = [
            {"locator": f"html:{i}", "text": value} for i, value in enumerate(paragraphs, 1)
        ]
        links = [
            {"url": value, "locator": "HTML 原文链接"}
            for value in dict.fromkeys([*parser.links, *observed_urls(text)])
        ]
        coverage = {"complete": True, "segments": len(segments), "format": "html"}
        mime = "text/html"
    if sum(len(item["text"]) for item in segments) > _MAX_DOCUMENT_CHARS:
        raise FulltextUnavailable("text_limit", "全文超过完整处理字符上限")
    if not any(item["text"] for item in segments):
        raise FulltextUnavailable("ocr_required", "扫描全文需要可核实的 OCR 文字")
    return FullDocument(body, url, mime, segments, links, coverage)


def validate_document_identity(document: FullDocument, paper: Paper) -> None:
    norm_title = unicodedata.normalize("NFKC", paper.title).casefold()
    title_words = set(re.findall(r"\w{4,}", norm_title))
    beginning = unicodedata.normalize(
        "NFKC", " ".join(item["text"] for item in document.segments[:2])
    ).casefold()
    words = set(re.findall(r"\w{4,}", beginning))
    compact_title = re.sub(r"\W", "", norm_title)
    compact_text = re.sub(r"\W", "", beginning)
    exact_title = bool(compact_title and compact_title in compact_text)
    if not exact_title and (not title_words or len(title_words & words) / len(title_words) < 0.6):
        raise FulltextUnavailable("document_identity", "全文标题与论文身份待核实")


def fetch_fulltext(
    paper: Paper,
    settings: Settings,
    deadline: float,
    *,
    extra_urls: list[str] | None = None,
    pdf_only: bool = False,
) -> FullDocument:
    doi = _extract_doi(paper)
    seed_urls: list[str | None] = [paper.pdf_url, paper.url, *(extra_urls or [])]
    if doi:
        seed_urls.append(f"https://doi.org/{doi}")
    if paper.source == "arxiv":
        seed_urls.extend(
            [
                f"https://arxiv.org/pdf/{paper.external_id}",
                f"https://arxiv.org/html/{paper.external_id}",
            ]
        )
    queue: list[str] = list(dict.fromkeys(value for value in seed_urls if value))
    tried: set[str] = set()
    oa_checked = False
    oa_confirmed_closed = False
    error = FulltextUnavailable("no_fulltext", "尚未找到可读取的公开全文")
    while queue or (pdf_only and doi and not oa_checked):
        if time.monotonic() >= deadline:
            break
        if not queue:
            oa_checked = True
            discovered_oa, confirmed_closed = _discover_oa_pdf_urls(doi, settings, deadline)
            oa_confirmed_closed = oa_confirmed_closed or confirmed_closed
            for discovered in discovered_oa:
                if discovered not in tried and discovered not in queue:
                    queue.append(discovered)
            if not queue:
                break
        url = queue.pop(0)
        if url in tried:
            continue
        tried.add(url)
        try:
            body, mime, final_url = fetch_bytes(url, settings, deadline)
            if pdf_only and not body.startswith(b"%PDF"):
                is_html = "html" in mime.casefold() or body[:512].lstrip().startswith(
                    (b"<", b"<!DOCTYPE", b"<!doctype")
                )
                if is_html:
                    discovered_links = discover_html_pdf_urls(
                        body.decode("utf-8", "replace"), final_url, doi=doi
                    )
                    # Try landing-page PDF candidates immediately before remaining fallbacks.
                    fresh = [
                        link
                        for link in discovered_links
                        if link not in tried and link not in queue
                    ]
                    queue = [*fresh, *queue]
                continue
            document = parse_document(body, mime, final_url, settings, deadline=deadline)
            validate_document_identity(document, paper)
            return document
        except FulltextUnavailable as exc:
            error = exc
        except Exception as exc:
            error = FulltextUnavailable("fetch_failed", f"全文获取失败（{type(exc).__name__}）")
    if oa_confirmed_closed:
        raise FulltextUnavailable(
            "closed_access", "出版方未提供公开获取 PDF（闭源或需订阅访问）"
        )
    raise error


PDFIUM_LOCK = threading.RLock()
_MAX_RENDER_OUTPUT_SIDE = 2400
_MAX_RENDER_PIXELS = 4_000_000


def save_document(body: bytes, paper_id: int, settings: Settings, suffix: str) -> str:
    digest = hashlib.sha256(body).hexdigest()
    key = f"{paper_id}/{digest}.{suffix}"
    target = Path(settings.paper_review_dir).resolve() / key
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        return key
    temporary = target.with_name(uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(body)
        try:
            temporary.replace(target)
        except PermissionError:
            if not target.is_file():
                raise
    finally:
        temporary.unlink(missing_ok=True)
    return key


def read_document(storage_key: str, settings: Settings) -> bytes:
    if not storage_key or not storage_key.strip():
        raise ValueError("Invalid paper document storage key")
    root = Path(settings.paper_review_dir).resolve()
    path = (root / storage_key).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError("Invalid paper document storage key")
    if path.is_dir():
        raise ValueError("Invalid paper document storage key")
    return path.read_bytes()


def personal_pdf(session: Session, paper: Paper, settings: Settings) -> tuple[PaperDocument, bytes]:
    """Acquire a public copy before visual review. Pin subsequent citations to these bytes."""
    from app.services.paper_budgets import fingerprint

    revision = fingerprint([paper.title, paper.abstract, paper.pdf_url, paper.url])
    latest = session.scalar(
        select(PaperDocument)
        .where(
            PaperDocument.paper_id == paper.id,
            PaperDocument.mime == "application/pdf",
            PaperDocument.coverage["personal_public_pdf"].as_boolean().is_(True),
            PaperDocument.coverage["paper_revision"].as_string() == revision,
        )
        .order_by(PaperDocument.created_at.desc())
        .limit(1)
    )
    if latest is not None:
        try:
            body = read_document(latest.storage_key, settings)
            if hashlib.sha256(body).hexdigest() == latest.content_hash:
                return latest, body
        except FileNotFoundError:
            pass
    fetched = fetch_fulltext(
        paper,
        settings.model_copy(update={"paper_review_vision_enabled": True}),
        time.monotonic() + 30,
        pdf_only=True,
    )
    digest = hashlib.sha256(fetched.body).hexdigest()
    key = save_document(fetched.body, paper.id, settings, "pdf")
    coverage = {**fetched.coverage, "personal_public_pdf": True, "paper_revision": revision}
    # Prioritize pages with detectable captioned data tables ahead of incidental mentions.
    from app.services.pdf_table_evidence import page_has_table_caption, page_table_crops

    captions = [s["page"] for s in fetched.segments if page_has_table_caption(s["text"])]
    existing_visual_pages = list(coverage.get("visual_pages") or [])
    candidate_pages = list(dict.fromkeys([*captions, *existing_visual_pages]))[:16]
    cropped_table_pages = [p for p in candidate_pages if page_table_crops(fetched.body, p)]
    coverage["visual_pages"] = list(
        dict.fromkeys([*cropped_table_pages, *captions, *existing_visual_pages])
    )
    stmt = (
        insert(PaperDocument)
        .values(
            paper_id=paper.id,
            content_hash=digest,
            source_url=fetched.url,
            mime=fetched.mime,
            storage_key=key,
            segments=fetched.segments,
            links=fetched.links,
            coverage=coverage,
        )
        .on_conflict_do_update(
            index_elements=[PaperDocument.paper_id, PaperDocument.content_hash],
            set_={"coverage": coverage, "storage_key": key},
        )
        .returning(PaperDocument)
    )
    saved = session.scalars(stmt.execution_options(populate_existing=True)).one()
    return saved, fetched.body


def render_page_png(
    body: bytes,
    page_number: int,
    *,
    max_side: int = 1400,
    crop: tuple[float, float, float, float] = (0, 0, 0, 0),
    min_side: int = 0,
) -> bytes | None:
    """Render a single PDF page (or cropped table region) to PNG bytes."""
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    has_crop = any(crop)
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError:
            return None
        with pdf:
            if not 1 <= page_number <= len(pdf):
                return None
            try:
                page = pdf[page_number - 1]
            except pdfium.PdfiumError:
                return None
            try:
                width, height = page.get_size()
                width -= crop[0] + crop[2]
                height -= crop[1] + crop[3]
                if has_crop and (width <= 1 or height <= 1):
                    # Reject degenerate crop instead of silently rendering the full page.
                    return None
                if width <= 0 or height <= 0:
                    return None
                if has_crop:
                    base_scale = max_side / max(1.0, width, height)
                    if min_side > 0:
                        base_scale = max(base_scale, min_side / max(1.0, min(width, height)))
                    max_out = max(max_side, _MAX_RENDER_OUTPUT_SIDE)
                    side_cap = max_out / max(1.0, width, height)
                    pixel_cap = (_MAX_RENDER_PIXELS / max(1.0, width * height)) ** 0.5
                    scale = min(base_scale, side_cap, pixel_cap, 12.0)
                else:
                    scale = min(2.4, max_side / max(1.0, width, height))
                bitmap = page.render(scale=scale, crop=crop)
                try:
                    picture = bitmap.to_pil()
                finally:
                    bitmap.close()
                try:
                    pw, ph = picture.size
                    if pw <= 0 or ph <= 0:
                        return None
                    buffer = io.BytesIO()
                    if min_side > 0 and min(pw, ph) < min_side:
                        max_out = max(max_side, _MAX_RENDER_OUTPUT_SIDE)
                        side_cap = max_out / max(pw, ph)
                        pixel_cap = (_MAX_RENDER_PIXELS / (pw * ph)) ** 0.5
                        ratio = min(min_side / min(pw, ph), side_cap, pixel_cap)
                        if ratio > 1.0:
                            size = max(1, round(pw * ratio)), max(1, round(ph * ratio))
                            with picture.resize(size) as enlarged:
                                enlarged.save(buffer, format="PNG")
                        else:
                            picture.save(buffer, format="PNG")
                    else:
                        picture.save(buffer, format="PNG")
                    return buffer.getvalue()
                finally:
                    picture.close()
            except pdfium.PdfiumError:
                return None
            finally:
                page.close()


def page_image_pairs(
    body: bytes,
    pages: list[int],
    *,
    max_side: int = 1800,
    crop: tuple[float, float, float, float] = (0, 0, 0, 0),
    min_side: int = 0,
) -> list[tuple[int, str]]:
    """Render each requested page and preserve exact ``(page_number, data_uri)`` pairs."""
    result: list[tuple[int, str]] = []
    for number in pages:
        png = render_page_png(body, number, max_side=max_side, crop=crop, min_side=min_side)
        if png is not None:
            result.append((number, "data:image/png;base64," + base64.b64encode(png).decode()))
    return result


def page_images(
    body: bytes,
    pages: list[int],
    *,
    max_side: int = 1800,
    crop: tuple[float, float, float, float] = (0, 0, 0, 0),
    min_side: int = 0,
) -> list[str]:
    return [
        image
        for _, image in page_image_pairs(
            body, pages, max_side=max_side, crop=crop, min_side=min_side
        )
    ]


def visible_page_text(body: bytes, pages: list[int]) -> dict[int, str]:
    """Read only the area that is rendered for visual review, including the crop box."""
    import pypdfium2 as pdfium

    result: dict[int, str] = {}
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError:
            return result
        with pdf:
            for number in pages:
                if not 1 <= number <= len(pdf):
                    continue
                try:
                    page = pdf[number - 1]
                except pdfium.PdfiumError:
                    continue
                try:
                    text = page.get_textpage()
                    try:
                        result[number] = text.get_text_bounded()
                    finally:
                        text.close()
                except pdfium.PdfiumError:
                    continue
                finally:
                    page.close()
    return result
