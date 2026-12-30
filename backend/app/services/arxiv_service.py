from __future__ import annotations

import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import ClassVar, cast

import arxiv
import requests  # type: ignore[import-untyped]
from requests.adapters import HTTPAdapter  # type: ignore[import-untyped]

_RETRYABLE_ARXIV_STATUSES = {429, 500, 502, 503, 504}
_ORIGINAL_ARXIV_CLIENT = arxiv.Client
_ARXIV_HTTP_TIMEOUT = (10.0, 25.0)


class _TimeoutHTTPAdapter(HTTPAdapter):  # type: ignore[misc]
    """Ensure every arXiv HTTP request carries an explicit connect/read timeout."""

    def __init__(self, *, timeout: tuple[float, float] = _ARXIV_HTTP_TIMEOUT) -> None:
        super().__init__()
        self._timeout = timeout

    def send(self, request, **kwargs):  # type: ignore[no-untyped-def]
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = self._timeout
        return super().send(request, **kwargs)


def _configure_arxiv_session(client: arxiv.Client, user_agent: str) -> None:
    session = getattr(client, "_session", None)
    if session is None:
        return
    session.headers["User-Agent"] = user_agent
    if not getattr(session, "_personaradar_timeout_mounted", False):
        adapter = _TimeoutHTTPAdapter()
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session._personaradar_timeout_mounted = True


def _sanitize_arxiv_phrase(term: str) -> str:
    """Keep ASCII query tokens and strip stray leading hyphens (e.g. 'LLM -memory-augmented')."""
    cleaned = term.replace('"', "").strip()
    if not cleaned or not re.search(r"[A-Za-z0-9]", cleaned):
        return ""
    tokens = []
    for raw in cleaned.split():
        token = raw.lstrip("-")
        if token and re.search(r"[A-Za-z0-9]", token):
            tokens.append(token)
    return " ".join(tokens)


def _fetch_arxiv_results(
    client: arxiv.Client,
    search: arxiv.Search,
    *,
    attempts: int = 3,
    lock: threading.Lock | None = None,
) -> list[ArxivPaper]:
    for attempt in range(attempts):
        try:
            if lock is not None:
                with lock:
                    return [
                        normalize_result(cast(arxiv.Result, result))
                        for result in client.results(search)
                    ]
            return [
                normalize_result(cast(arxiv.Result, result)) for result in client.results(search)
            ]
        except arxiv.HTTPError as exc:
            status = getattr(exc, "status", None)
            if status in _RETRYABLE_ARXIV_STATUSES and attempt + 1 < attempts:
                delay = min(10.0, (2**attempt) * 1.5 + random.uniform(0.2, 0.8))
                time.sleep(delay)
                continue
            raise RuntimeError(f"arXiv API request failed: {exc}") from exc
        except (arxiv.ArxivError, requests.RequestException) as exc:
            raise RuntimeError(f"arXiv API request failed: {exc}") from exc
    return []


@dataclass(frozen=True, slots=True)
class ArxivPaper:
    external_id: str
    title: str
    abstract: str
    authors: list[str]
    url: str
    pdf_url: str | None
    categories: list[str]
    published_at: datetime
    raw: dict[str, object]


def normalize_result(result: arxiv.Result) -> ArxivPaper:
    from app.services.lab_materials import arxiv_id_from_url

    external_id = arxiv_id_from_url(result.entry_id) or re.sub(
        r"v\d+$", "", result.entry_id.rsplit("/", maxsplit=1)[-1]
    )
    published = result.published
    if published.tzinfo is None:
        published = published.replace(tzinfo=UTC)
    raw: dict[str, object] = {
        "primary_category": result.primary_category,
        "comment": result.comment,
        "journal_ref": result.journal_ref,
    }
    doi = getattr(result, "doi", None)
    if doi:
        raw["doi"] = doi
    return ArxivPaper(
        external_id=external_id,
        title=" ".join(result.title.split()),
        abstract=" ".join(result.summary.split()),
        authors=[author.name for author in result.authors],
        url=result.entry_id,
        pdf_url=result.pdf_url,
        categories=list(result.categories),
        published_at=published,
        raw=raw,
    )


class ArxivService:
    _client_lock: ClassVar[threading.Lock] = threading.Lock()
    _shared_client: ClassVar[arxiv.Client | None] = None

    def __init__(self, lookback_days: int = 7, user_agent: str = "research-radar/0.1") -> None:
        self._lookback_days = lookback_days
        self._user_agent = user_agent

    def _run_with_client(
        self, search: arxiv.Search, *, page_size: int, attempts: int = 3
    ) -> list[ArxivPaper]:
        capped_page = max(1, min(page_size, 30))
        if arxiv.Client is not _ORIGINAL_ARXIV_CLIENT:
            client = arxiv.Client(page_size=capped_page, delay_seconds=3.0, num_retries=0)
            _configure_arxiv_session(client, self._user_agent)
            return _fetch_arxiv_results(client, search, attempts=attempts)
        with self._client_lock:
            if ArxivService._shared_client is None:
                ArxivService._shared_client = arxiv.Client(
                    page_size=capped_page, delay_seconds=3.0, num_retries=0
                )
            client = ArxivService._shared_client
            client.page_size = capped_page
            _configure_arxiv_session(client, self._user_agent)
        return _fetch_arxiv_results(client, search, attempts=attempts, lock=self._client_lock)

    def lookup(self, identifier: str) -> ArxivPaper | None:
        search = arxiv.Search(id_list=[identifier], max_results=1)
        try:
            papers = self._run_with_client(search, page_size=1, attempts=2)
        except RuntimeError as exc:
            raise RuntimeError("arXiv identifier lookup failed") from exc
        return papers[0] if papers else None

    def search_catalog(
        self, groups: list[list[str]], max_results: int, *, match_all: bool, year: int | None = None
    ) -> list[ArxivPaper]:
        clauses = [
            "(" + " OR ".join(f'all:"{word.replace(chr(34), "")}"' for word in group) + ")"
            for group in groups
        ]
        query = (" AND " if match_all else " OR ").join(clauses)
        if year is not None:
            query = f"({query}) AND submittedDate:[{year}01010000 TO {year}12312359]"
        search = arxiv.Search(
            query=query, max_results=max_results, sort_by=arxiv.SortCriterion.Relevance
        )
        return self._run_with_client(search, page_size=max_results)

    def search(
        self,
        terms: list[str],
        max_results: int,
        *,
        lookback_days: int | None = None,
        relaxed: bool = False,
    ) -> list[ArxivPaper]:
        clean_terms = [
            sanitized for term in terms if (sanitized := _sanitize_arxiv_phrase(term))
        ]
        if not clean_terms:
            return []
        days = lookback_days if lookback_days is not None else self._lookback_days
        days = max(1, min(int(days), 90))
        since = datetime.now(UTC) - timedelta(days=days)
        until = datetime.now(UTC)
        date_range = f"submittedDate:[{since:%Y%m%d%H%M} TO {until:%Y%m%d%H%M}]"
        if relaxed:
            connectors = {
                "a", "an", "and", "for", "in", "of", "on", "the", "using", "with",
                "arxiv", "latest", "paper", "papers", "recent", "study", "studies",
            }
            clauses = []
            for term in clean_terms:
                words = re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.+-]*", term)
                words = [word for word in words if word.casefold() not in connectors]
                if words:
                    clauses.append("(" + " AND ".join(f'all:"{word}"' for word in words) + ")")
            if not clauses:
                return []
            term_query = " OR ".join(clauses)
        else:
            term_query = " OR ".join(f'all:"{term}"' for term in clean_terms)
        search = arxiv.Search(
            query=f"{date_range} AND ({term_query})",
            max_results=max_results,
            sort_by=arxiv.SortCriterion.SubmittedDate,
            sort_order=arxiv.SortOrder.Descending,
        )
        return self._run_with_client(search, page_size=max_results)

    def search_authors(
        self,
        authors: list[str],
        max_results: int,
        *,
        lookback_days: int | None = None,
    ) -> list[ArxivPaper]:
        clean = [name.strip() for name in authors if name.strip()]
        if not clean:
            return []
        days = lookback_days if lookback_days is not None else self._lookback_days
        days = max(1, min(int(days), 120))
        since = datetime.now(UTC) - timedelta(days=days)
        until = datetime.now(UTC)
        date_range = f"submittedDate:[{since:%Y%m%d%H%M} TO {until:%Y%m%d%H%M}]"
        author_query = " OR ".join(f'au:"{name.replace(chr(34), "")}"' for name in clean)
        search = arxiv.Search(
            query=f"{date_range} AND ({author_query})",
            max_results=max_results,
            sort_by=arxiv.SortCriterion.SubmittedDate,
            sort_order=arxiv.SortOrder.Descending,
        )
        return self._run_with_client(search, page_size=max_results)
