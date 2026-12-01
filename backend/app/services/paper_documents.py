"""Bounded full-document acquisition with page coverage and observed URLs."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import httpx
import trafilatura
from pypdf import PdfReader

from app.core.config import Settings
from app.db.models import Paper
from app.services.safe_http import assert_public_http_url, safe_article_url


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


def fetch_bytes(url: str, settings: Settings, deadline: float) -> tuple[bytes, str, str]:
    limit = settings.topic_knowledge_max_file_mb * 1024 * 1024
    with httpx.Client(
        proxy=settings.topic_search_proxy or None,
        trust_env=False,
        follow_redirects=False,
        timeout=min(20, max(1, deadline - time.monotonic())),
    ) as client:
        for _ in range(4):
            assert_public_http_url(url)
            with client.stream("GET", url, headers={"User-Agent": "ResearchRadar/1.0"}) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                if response.status_code in (401, 402, 403):
                    raise FulltextUnavailable("access_restricted", "全文访问受限")
                response.raise_for_status()
                if response.status_code != 200:
                    raise FulltextUnavailable("unexpected_status", "全文响应尚未完整可用")
                if int(response.headers.get("content-length") or 0) > limit:
                    raise FulltextUnavailable("document_too_large", "全文超过文件大小上限")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > limit or time.monotonic() >= deadline:
                        raise FulltextUnavailable("fetch_limit", "全文超出获取预算")
                return bytes(body), response.headers.get("content-type", ""), str(response.url)
    raise FulltextUnavailable("redirect_limit", "全文跳转次数过多")


def parse_document(body: bytes, mime: str, url: str, settings: Settings) -> FullDocument:
    links: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    visual_pages: list[int] = []
    if body.startswith(b"%PDF"):
        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            raise FulltextUnavailable("encrypted", "PDF 已加密")
        if len(reader.pages) > settings.topic_knowledge_max_pages:
            raise FulltextUnavailable("page_limit", "PDF 页数超过完整评审上限")
        for number, page in enumerate(reader.pages, 1):
            # Undefined glyphs can become NUL, which PostgreSQL JSONB rejects.
            text = (page.extract_text() or "").replace("\x00", "\ufffd").strip()
            locator = f"pdf:{number}"
            has_visual = bool(page.images) or bool(re.search(r"(?:Figure|Fig\.|图)\s*\d", text))
            if has_visual or len(text) < 80:
                visual_pages.append(number)
            segments.append({"locator": locator, "text": text, "page": number})
            urls = observed_urls(text)
            for annotation in page.get("/Annots") or []:
                action = annotation.get_object().get("/A") or {}
                value = action.get("/URI") if hasattr(action, "get") else None
                if value and safe_article_url(str(value)):
                    urls.append(str(value))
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
    if sum(len(item["text"]) for item in segments) > 200000:
        raise FulltextUnavailable("text_limit", "全文超过完整处理字符上限")
    if not any(item["text"] for item in segments):
        raise FulltextUnavailable("ocr_required", "扫描全文需要可核实的 OCR 文字")
    return FullDocument(body, url, mime, segments, links, coverage)


def validate_document_identity(document: FullDocument, paper: Paper) -> None:
    title_words = set(re.findall(r"\w{4,}", paper.title.casefold()))
    beginning = " ".join(item["text"] for item in document.segments[:2]).casefold()
    words = set(re.findall(r"\w{4,}", beginning))
    compact_title = re.sub(r"\W", "", paper.title.casefold())
    compact_text = re.sub(r"\W", "", beginning)
    exact_title = bool(compact_title and compact_title in compact_text)
    if not exact_title and (not title_words or len(title_words & words) / len(title_words) < 0.6):
        raise FulltextUnavailable("document_identity", "全文标题与论文身份待核实")


def fetch_fulltext(
    paper: Paper, settings: Settings, deadline: float, *, extra_urls: list[str] | None = None
) -> FullDocument:
    urls = [paper.pdf_url, paper.url, *(extra_urls or [])]
    if paper.source == "arxiv":
        urls.extend(
            [
                f"https://arxiv.org/pdf/{paper.external_id}",
                f"https://arxiv.org/html/{paper.external_id}",
            ]
        )
    error = FulltextUnavailable("no_fulltext", "尚未找到可读取的公开全文")
    for url in dict.fromkeys(value for value in urls if value):
        try:
            body, mime, final_url = fetch_bytes(url, settings, deadline)
            document = parse_document(body, mime, final_url, settings)
            validate_document_identity(document, paper)
            return document
        except FulltextUnavailable as exc:
            error = exc
        except Exception as exc:
            error = FulltextUnavailable("fetch_failed", f"全文获取失败（{type(exc).__name__}）")
    raise error


def save_document(body: bytes, paper_id: int, settings: Settings, suffix: str) -> str:
    digest = hashlib.sha256(body).hexdigest()
    key = f"{paper_id}/{digest}.{suffix}"
    target = Path(settings.paper_review_dir).resolve() / key
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(uuid4().hex + ".tmp")
    temporary.write_bytes(body)
    temporary.replace(target)
    return key


def read_document(storage_key: str, settings: Settings) -> bytes:
    root = Path(settings.paper_review_dir).resolve()
    path = (root / storage_key).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Invalid paper document storage key")
    return path.read_bytes()


def page_images(body: bytes, pages: list[int]) -> list[str]:
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    result: list[str] = []
    with pdfium.PdfDocument(body) as pdf:
        for number in pages:
            page = pdf[number - 1]
            width, height = page.get_size()
            bitmap = page.render(scale=min(1.2, 1600 / max(1, width, height)))
            picture = bitmap.to_pil()
            buffer = io.BytesIO()
            picture.save(buffer, format="PNG")
            result.append("data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode())
            picture.close()
            bitmap.close()
            page.close()
    return result
