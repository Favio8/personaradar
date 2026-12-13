from __future__ import annotations

import logging
import random
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from app.services.paper_ingestion import normalized_doi
from app.services.sources.base import PaperCandidate, PaperSource

logger = logging.getLogger(__name__)


_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_MAX_RETRY_AFTER_SECONDS = 15.0


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw or not raw.strip():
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


class SemanticScholarSource(PaperSource):
    source_type = "semantic_scholar"
    _rate_lock: ClassVar[threading.Lock] = threading.Lock()
    _last_request_ts: ClassVar[float] = 0.0

    def __init__(self, api_key: str = "", timeout: float = 15.0) -> None:
        clean_key = (api_key or "").strip()
        self.api_key = clean_key
        self.base_url = "https://api.semanticscholar.org/graph/v1"
        self.headers = {"x-api-key": clean_key} if clean_key else {}
        self.timeout = timeout

    def search(
        self,
        query: str,
        max_results: int = 10,
        *,
        year: int | None = None,
        since: datetime | None = None,
    ) -> list[PaperCandidate]:
        clean = query.strip()
        if not clean:
            return []
        self._rate_limit()
        params: dict[str, str | int] = {
            "query": clean,
            "limit": min(max_results, 100),
            "fields": (
                "title,year,authors,abstract,externalIds,citationCount,publicationDate,"
                "url,venue,openAccessPdf"
            ),
        }
        if year is not None:
            params["year"] = year
        if since is not None:
            params["publicationDateOrYear"] = f"{since:%Y-%m-%d}:{datetime.now(UTC):%Y-%m-%d}"
        response = self._get_with_retry(f"{self.base_url}/paper/search", params=params)
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError:
            logger.warning("Semantic Scholar search returned non-JSON response")
            return []
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return []
        parsed: list[PaperCandidate] = []
        for item in rows:
            if isinstance(item, dict) and item.get("paperId"):
                parsed.append(self._parse(item))
        return parsed

    def search_window(self, query: str, since: datetime, max_results: int) -> list[PaperCandidate]:
        return self.search(query, max_results, since=since)

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        terms = [value.strip() for value in categories if value.strip()]
        query = " ".join(terms) if terms else "computer science"
        candidates = self.search(query, max_results=max_results, since=since)
        since_aware = since if since.tzinfo else since.replace(tzinfo=UTC)
        filtered: list[PaperCandidate] = []
        for candidate in candidates:
            published = candidate.published_at
            if published is None:
                filtered.append(candidate)
                continue
            published_aware = published if published.tzinfo else published.replace(tzinfo=UTC)
            if published_aware >= since_aware:
                filtered.append(candidate)
        return filtered

    def lookup(self, identifier: str) -> PaperCandidate | None:
        self._rate_limit()
        response = self._get_with_retry(
            f"{self.base_url}/paper/{quote(identifier, safe=':/')}",
            params={
                "fields": (
                    "title,authors,abstract,externalIds,citationCount,publicationDate,"
                    "url,venue,openAccessPdf"
                )
            },
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError:
            logger.warning("Semantic Scholar lookup returned non-JSON response")
            return None
        return self._parse(data) if isinstance(data, dict) and data.get("paperId") else None

    def enrich(self, paper: PaperCandidate) -> PaperCandidate:
        norm_doi = normalized_doi(paper.doi) if paper.doi else None
        if norm_doi:
            paper_id = f"DOI:{norm_doi}"
        elif paper.source == "arxiv":
            paper_id = f"ARXIV:{paper.external_id}"
        elif paper.source == "semantic_scholar":
            paper_id = paper.external_id
        else:
            return paper
        self._rate_limit()
        try:
            response = self._get_with_retry(
                f"{self.base_url}/paper/{quote(paper_id, safe=':/')}",
                params={"fields": "citationCount,tldr,authors.authorId"},
                attempts=2,
            )
        except httpx.HTTPError as exc:
            logger.warning("Semantic Scholar enrich request failed: %s", exc)
            return paper
        if response.status_code != 200:
            return paper
        try:
            data = response.json()
        except ValueError:
            logger.warning("Semantic Scholar enrich returned non-JSON response")
            return paper
        if not isinstance(data, dict):
            return paper
        paper.raw["citation_count"] = data.get("citationCount")
        paper.raw["citation_provider"] = "semantic_scholar"
        paper.raw["fetched_at"] = datetime.now(UTC).isoformat()
        authors = data.get("authors")
        if isinstance(authors, list):
            paper.raw["author_ids"] = [
                str(author.get("authorId"))
                for author in authors
                if isinstance(author, dict) and author.get("authorId")
            ]
        tldr = data.get("tldr")
        if isinstance(tldr, dict):
            paper.raw["tldr"] = tldr.get("text")
        elif tldr is not None:
            paper.raw["tldr"] = tldr
        return paper

    def _get_with_retry(
        self, url: str, *, params: dict[str, str | int], attempts: int = 3
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(attempts):
            if attempt > 0:
                self._rate_limit()
            try:
                response = httpx.get(
                    url,
                    params=params,
                    headers=self.headers,
                    timeout=self.timeout,
                    trust_env=True,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                delay = min(12.0, (2**attempt) * 1.5 + random.uniform(0.2, 0.8))
                time.sleep(delay)
                continue
            if response.status_code in _RETRYABLE_STATUSES and attempt + 1 < attempts:
                headers = getattr(response, "headers", None)
                retry_after = headers.get("Retry-After") if headers is not None else None
                parsed_delay = _parse_retry_after(retry_after)
                delay = (
                    parsed_delay
                    if parsed_delay is not None
                    else min(12.0, (2**attempt) * 1.5 + random.uniform(0.2, 0.8))
                )
                logger.warning(
                    "Semantic Scholar HTTP %s (attempt %d/%d, api_key=%s); retrying in %.1fs",
                    response.status_code,
                    attempt + 1,
                    attempts,
                    "configured" if self.api_key else "none",
                    delay,
                )
                time.sleep(delay)
                continue
            return response
        assert last_exc is not None
        raise last_exc

    def _rate_limit(self) -> None:
        min_interval = 0.35 if self.api_key else 1.1
        with self._rate_lock:
            elapsed = time.monotonic() - SemanticScholarSource._last_request_ts
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
            SemanticScholarSource._last_request_ts = time.monotonic()

    def _parse(self, data: dict[str, Any]) -> PaperCandidate:
        paper_id = str(data["paperId"])
        external_ids_value = data.get("externalIds")
        ext_ids: dict[str, object] = (
            external_ids_value if isinstance(external_ids_value, dict) else {}
        )
        authors_value = data.get("authors")
        authors_raw: list[object] = authors_value if isinstance(authors_value, list) else []
        authors = [
            str(author.get("name", "")).strip()
            for author in authors_raw
            if isinstance(author, dict) and author.get("name")
        ]
        url = data.get("url") or f"https://www.semanticscholar.org/paper/{paper_id}"
        doi_value = ext_ids.get("DOI")
        return PaperCandidate(
            source="semantic_scholar",
            external_id=paper_id,
            title=str(data.get("title") or ""),
            authors=authors,
            abstract=str(data.get("abstract") or ""),
            url=str(url),
            pdf_url=(data.get("openAccessPdf") or {}).get("url")
            or (f"https://arxiv.org/pdf/{ext_ids['ArXiv']}" if ext_ids.get("ArXiv") else None),
            doi=str(doi_value) if doi_value else None,
            published_at=self._parse_date(data.get("publicationDate") or data.get("year")),
            raw={
                "citation_count": data.get("citationCount"),
                "citation_provider": "semantic_scholar",
                "fetched_at": datetime.now(UTC).isoformat(),
                "date_precision": "day"
                if len(str(data.get("publicationDate") or "")) >= 10
                else "year",
                "external_ids": ext_ids,
                "venue": str(data.get("venue") or "").strip(),
            },
        )

    @staticmethod
    def _parse_date(value: object) -> datetime | None:
        if not value:
            return None
        text = str(value).strip()
        if not text:
            return None
        try:
            if len(text) == 4 and text.isdigit():
                return datetime(int(text), 1, 1, tzinfo=UTC)
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
