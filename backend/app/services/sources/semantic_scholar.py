from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from app.services.sources.base import PaperCandidate, PaperSource

logger = logging.getLogger(__name__)


class SemanticScholarSource(PaperSource):
    source_type = "semantic_scholar"

    def __init__(self, api_key: str = "", timeout: float = 10.0) -> None:
        self.api_key = api_key
        self.base_url = "https://api.semanticscholar.org/graph/v1"
        self.headers = {"x-api-key": api_key} if api_key else {}
        self.timeout = timeout
        self._last_request = 0.0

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
        response = httpx.get(
            f"{self.base_url}/paper/search",
            params=params,
            headers=self.headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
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
        candidates = self.search(query, max_results=max_results)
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
        response = httpx.get(
            f"{self.base_url}/paper/{quote(identifier, safe=':/')}",
            params={
                "fields": (
                    "title,authors,abstract,externalIds,citationCount,publicationDate,"
                    "url,venue,openAccessPdf"
                )
            },
            headers=self.headers,
            timeout=self.timeout,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
        return self._parse(data) if isinstance(data, dict) and data.get("paperId") else None

    def enrich(self, paper: PaperCandidate) -> PaperCandidate:
        if paper.doi:
            paper_id = paper.doi
        elif paper.source == "arxiv":
            paper_id = f"ARXIV:{paper.external_id}"
        elif paper.source == "semantic_scholar":
            paper_id = paper.external_id
        else:
            return paper
        self._rate_limit()
        try:
            response = httpx.get(
                f"{self.base_url}/paper/{quote(paper_id, safe=':/')}",
                params={"fields": "citationCount,tldr,authors.authorId"},
                headers=self.headers,
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            logger.warning("Semantic Scholar enrich request failed: %s", exc)
            return paper
        if response.status_code != 200:
            return paper
        data = response.json()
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

    def _rate_limit(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < 0.35:
            time.sleep(0.35 - elapsed)
        self._last_request = time.monotonic()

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
