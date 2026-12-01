"""Free open-metadata retrieval for the academic P0 path.

Crossref is used only for public metadata (title/DOI/venue/abstract when the
publisher exposes it).  No paywalled full text is fetched here.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from app.core.config import get_settings
from app.schemas.topics import AcademicConfig

logger = logging.getLogger(__name__)

CROSSREF_URL = "https://api.crossref.org/works"
_USER_AGENT = "ResearchRadar/1.0 (academic research; internal use)"


def build_queries(topic: str, config: AcademicConfig) -> list[str]:
    queries: list[str] = []
    zh = [item.strip() for item in config.keywords_zh if item.strip()]
    en = [item.strip() for item in config.keywords_en if item.strip()]
    if zh:
        queries.append(" ".join(zh))
    if en:
        queries.append(" ".join(en))
    if not queries and topic.strip():
        queries.append(topic.strip())
    result: list[str] = []
    for query in queries:
        cleaned = query[:200]
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result[:3]


def search_crossref(
    queries: list[str],
    *,
    config: AcademicConfig,
    max_results: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    if "open_metadata" not in config.providers or not queries:
        return [], []
    settings = get_settings()
    headers = {"User-Agent": _USER_AGENT}
    if settings.crossref_mailto:
        headers["User-Agent"] = f"{_USER_AGENT} mailto:{settings.crossref_mailto}"
    filters: list[str] = []
    if config.year_from:
        filters.append(f"from-pub-date:{config.year_from}-01-01")
    if config.year_to:
        filters.append(f"until-pub-date:{config.year_to}-12-31")
    rows_per_query = max(5, min(20, max_results))
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    with httpx.Client(timeout=20, follow_redirects=False, headers=headers) as client:
        for query in queries:
            params: dict[str, str | int] = {
                "query.bibliographic": query,
                "rows": rows_per_query,
            }
            if filters:
                params["filter"] = ",".join(filters)
            try:
                response = client.get(CROSSREF_URL, params=params)
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Crossref search failed: %s", type(exc).__name__)
                warnings.append(f"Crossref 检索暂不可用（{type(exc).__name__}）")
                continue
            message = payload.get("message") if isinstance(payload, dict) else None
            items = message.get("items") if isinstance(message, dict) else None
            if not isinstance(items, list):
                warnings.append("Crossref 返回格式异常")
                continue
            for item in items:
                if isinstance(item, dict):
                    rows.append(_normalize_crossref(item))
    return rows, warnings


def _normalize_crossref(item: dict[str, Any]) -> dict[str, Any]:
    titles = item.get("title")
    title = _first_text(titles) or _first_text(item.get("subtitle"))
    abstract = _strip_tags(_first_text(item.get("abstract")))
    authors: list[str] = []
    for author in item.get("author") or []:
        if not isinstance(author, dict):
            continue
        given = str(author.get("given") or "").strip()
        family = str(author.get("family") or "").strip()
        name = " ".join(part for part in (given, family) if part)
        if name:
            authors.append(name)
    issued = item.get("issued") or {}
    date_parts = issued.get("date-parts") if isinstance(issued, dict) else None
    year = None
    if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list):
        first = date_parts[0]
        if first and isinstance(first[0], int):
            year = first[0]
    doi = str(item.get("DOI") or "").strip().lower() or None
    return {
        "title": title[:500],
        "authors": authors[:30],
        "year": year,
        "venue": _first_text(item.get("container-title"))[:300] or None,
        "doi": doi,
        "abstract": abstract[:8000] or None,
        "url": str(item.get("URL") or "").strip()[:1000] or None,
        "keywords": [],
        "doc_type": _doc_type(item.get("type")),
        "source": "crossref",
        "provider": "open_metadata",
        "citation_count": item.get("is-referenced-by-count") or 0,
    }


def _first_text(value: object) -> str:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
        return ""
    return str(value or "").strip()


def _strip_tags(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", text).strip()


def _doc_type(value: object) -> str | None:
    text = str(value or "").lower()
    if "journal" in text:
        return "journal"
    if "proceedings" in text or "conference" in text:
        return "conference"
    if "dissertation" in text or "thesis" in text:
        return "dissertation"
    if "book" in text:
        return "book"
    if "posted-content" in text or "preprint" in text:
        return "preprint"
    return text[:30] or None
