from __future__ import annotations

import html
import logging
import re
import time
from datetime import UTC, datetime
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx

from app.services.sources.base import PaperCandidate, PaperSource

logger = logging.getLogger(__name__)

_SEARCH_SELECT = "DOI,title,author,abstract,container-title,issued,URL,type,link"
_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_MAX_RETRY_AFTER_SECONDS = 15.0


def _parse_retry_after(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        return max(0.5, min(float(text), _MAX_RETRY_AFTER_SECONDS))
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    delta = (target - datetime.now(UTC)).total_seconds()
    return max(0.5, min(delta, _MAX_RETRY_AFTER_SECONDS))


def _clean_jats_abstract(raw: object) -> str:
    text = re.sub(r"<[^>]+>", " ", str(raw or ""))
    return " ".join(html.unescape(text).split())


def _extract_crossref_pdf_url(item: dict[str, object]) -> str:
    links = item.get("link")
    if not isinstance(links, list):
        return ""
    for link in links:
        if not isinstance(link, dict):
            continue
        content_type = str(link.get("content-type") or "").casefold()
        url = str(link.get("URL") or "").strip()
        if url and "pdf" in content_type:
            return url
    return ""


class CrossrefSource(PaperSource):
    source_type = "crossref"

    def __init__(self, mailto: str = "", timeout: float = 20.0) -> None:
        self.base_url = "https://api.crossref.org"
        self.timeout = timeout
        clean_mailto = re.sub(r"[\r\n()]+", "", (mailto or "").strip())
        self.mailto = clean_mailto
        self.headers = {
            "User-Agent": f"ResearchRadar/1.0 (mailto:{clean_mailto or 'radar@example.com'})"
        }

    def search(
        self, query: str, max_results: int = 10, *, since: datetime | None = None
    ) -> list[PaperCandidate]:
        params: dict[str, str | int] = {"query.bibliographic": query, "rows": min(max_results, 50)}
        if since is not None:
            params["filter"] = (
                f"from-pub-date:{since:%Y-%m-%d},until-pub-date:{datetime.now(UTC):%Y-%m-%d},has-abstract:true"
            )
            params["select"] = _SEARCH_SELECT
        response = self._get_with_retry(f"{self.base_url}/works", params=params)
        response.raise_for_status()
        return self._parse_works(response)

    def _get_with_retry(
        self, url: str, *, params: dict[str, str | int] | None = None, attempts: int = 3
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                kwargs: dict[str, object] = {"headers": self.headers, "timeout": self.timeout}
                if params is not None:
                    kwargs["params"] = params
                response = httpx.get(url, **kwargs)  # type: ignore[arg-type]
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                time.sleep(min(10.0, 1.0 * (2**attempt)))
                continue
            status = getattr(response, "status_code", None)
            if isinstance(status, int) and status in _RETRYABLE_STATUSES and attempt + 1 < attempts:
                headers = getattr(response, "headers", None)
                retry_after = headers.get("Retry-After") if headers is not None else None
                parsed_delay = _parse_retry_after(retry_after)
                delay = (
                    parsed_delay
                    if parsed_delay is not None
                    else min(10.0, 1.0 * (2**attempt))
                )
                time.sleep(delay)
                continue
            return response
        assert last_exc is not None
        raise last_exc

    def search_window(self, query: str, since: datetime, max_results: int) -> list[PaperCandidate]:
        return [
            paper
            for paper in self.search(query, max_results, since=since)
            if paper.abstract.strip()
            and paper.raw.get("type") not in {"component", "dataset", "peer-review"}
        ]

    def lookup(self, doi: str) -> PaperCandidate | None:
        response = self._get_with_retry(f"{self.base_url}/works/{quote(doi, safe='')}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError:
            logger.warning("Crossref lookup returned non-JSON response")
            return None
        item = payload.get("message", {}) if isinstance(payload, dict) else {}
        if not isinstance(item, dict):
            return None
        titles = item.get("title") or []
        if not titles or str(item.get("DOI", "")).casefold() != doi.casefold():
            return None
        authors = [
            " ".join([str(author.get("given") or ""), str(author.get("family") or "")]).strip()
            for author in item.get("author") or []
        ]
        venue = item.get("container-title") or []
        return PaperCandidate(
            source="crossref",
            external_id=doi,
            doi=doi,
            title=str(titles[0]),
            authors=authors,
            abstract=_clean_jats_abstract(item.get("abstract")),
            url=str(item.get("URL") or f"https://doi.org/{doi}"),
            pdf_url=_extract_crossref_pdf_url(item),
            published_at=self._issued_date(item.get("issued")),
            raw={"venue": str(venue[0]) if venue else ""},
        )

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        return []

    def search_venue(
        self,
        venue: str,
        since: datetime,
        max_results: int = 10,
    ) -> list[PaperCandidate]:
        clean = venue.strip()
        if not clean:
            return []
        since_value = since if since.tzinfo else since.replace(tzinfo=UTC)
        try:
            response = self._get_with_retry(
                f"{self.base_url}/works",
                params={
                    "query.container-title": clean,
                    "filter": f"from-pub-date:{since_value.date().isoformat()}",
                    "rows": min(max(1, max_results), 50),
                    "select": ("DOI,title,author,abstract,container-title,issued,URL,type"),
                },
            )
        except httpx.HTTPError as exc:
            logger.warning("Crossref venue search failed venue=%s: %s", clean, exc)
            return []
        if response.status_code != 200:
            return []
        return self._parse_works(response)

    def _parse_works(self, response: httpx.Response) -> list[PaperCandidate]:
        try:
            payload = response.json()
        except ValueError:
            logger.warning("Crossref works search returned non-JSON response")
            return []
        message = payload.get("message") if isinstance(payload, dict) else None
        items = message.get("items") if isinstance(message, dict) else None
        if not isinstance(items, list):
            return []
        candidates: list[PaperCandidate] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            titles = item.get("title")
            title = str(titles[0]).strip() if isinstance(titles, list) and titles else ""
            doi = str(item.get("DOI") or "").strip()
            if not title or not doi:
                continue
            authors: list[str] = []
            for author in item.get("author") or []:
                if not isinstance(author, dict):
                    continue
                name = " ".join(
                    part
                    for part in (
                        str(author.get("given") or "").strip(),
                        str(author.get("family") or "").strip(),
                    )
                    if part
                )
                if name:
                    authors.append(name)
            abstract = _clean_jats_abstract(item.get("abstract"))
            containers = item.get("container-title")
            container = (
                str(containers[0]).strip() if isinstance(containers, list) and containers else ""
            )
            issued_raw = item.get("issued")
            date_parts = issued_raw.get("date-parts") if isinstance(issued_raw, dict) else None
            first_part = (
                date_parts[0]
                if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list)
                else []
            )
            published_at = self._issued_date(issued_raw)
            candidates.append(
                PaperCandidate(
                    source="crossref",
                    external_id=doi,
                    title=title,
                    authors=authors,
                    abstract=abstract,
                    url=str(item.get("URL") or f"https://doi.org/{doi}"),
                    pdf_url=_extract_crossref_pdf_url(item),
                    doi=doi,
                    categories=[],
                    published_at=published_at,
                    raw={
                        "venue": container,
                        "type": item.get("type"),
                        "date_precision": ("day", "month", "year")[
                            3 - min(3, max(1, len(first_part)))
                        ],
                    },
                )
            )
        return candidates

    @staticmethod
    def _issued_date(value: object) -> datetime | None:
        if not isinstance(value, dict):
            return None
        parts = value.get("date-parts")
        if not isinstance(parts, list) or not parts or not isinstance(parts[0], list):
            return None
        values = parts[0]
        try:
            year = int(values[0])
            month = int(values[1]) if len(values) > 1 else 1
            day = int(values[2]) if len(values) > 2 else 1
            return datetime(year, month, day, tzinfo=UTC)
        except (TypeError, ValueError, IndexError):
            return None

    def resolve_doi(self, title: str) -> str | None:
        clean = title.strip()
        if not clean:
            return None
        try:
            response = self._get_with_retry(
                f"{self.base_url}/works",
                params={
                    "query.title": clean,
                    "rows": 3,
                    "filter": "type:journal-article",
                },
            )
        except httpx.HTTPError as exc:
            logger.warning("Crossref resolve request failed: %s", exc)
            return None
        if response.status_code != 200:
            return None
        try:
            payload = response.json()
        except ValueError:
            logger.warning("Crossref resolve returned non-JSON response")
            return None
        message = payload.get("message") if isinstance(payload, dict) else None
        items = message.get("items") if isinstance(message, dict) else None
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            titles = item.get("title")
            candidate_title = ""
            if isinstance(titles, list) and titles:
                candidate_title = str(titles[0] or "")
            if self._similar(clean, candidate_title) > 0.8:
                doi = item.get("DOI")
                return str(doi) if doi else None
        return None

    @staticmethod
    def _similar(left: str, right: str) -> float:
        return SequenceMatcher(None, left.casefold(), right.casefold()).ratio()
