from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.services.arxiv_service import ArxivPaper


@dataclass
class PaperCandidate:
    source: str
    external_id: str
    title: str
    authors: list[str]
    abstract: str
    url: str
    pdf_url: str | None = None
    doi: str | None = None
    categories: list[str] = field(default_factory=list)
    published_at: datetime | None = None
    raw: dict[str, object] = field(default_factory=dict)


class PaperSource:
    source_type: str

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        raise NotImplementedError

    def search(self, query: str, max_results: int = 10) -> list[PaperCandidate]:
        raise NotImplementedError

    def search_window(self, query: str, since: datetime, max_results: int) -> list[PaperCandidate]:
        return self.search(query, max_results=max_results)

    def enrich(self, paper: PaperCandidate) -> PaperCandidate:
        return paper


def from_arxiv_paper(paper: ArxivPaper) -> PaperCandidate:
    doi_value = paper.raw.get("doi") if isinstance(paper.raw, dict) else None
    doi = str(doi_value) if doi_value else None
    return PaperCandidate(
        source="arxiv",
        external_id=paper.external_id,
        title=paper.title,
        authors=list(paper.authors),
        abstract=paper.abstract,
        url=paper.url,
        pdf_url=paper.pdf_url,
        doi=doi,
        categories=list(paper.categories),
        published_at=paper.published_at,
        raw=dict(paper.raw),
    )


def published_since(paper: PaperCandidate, cutoff: datetime) -> bool:
    """Whether a paper may have been published on or after ``cutoff``.

    Sources report month- or year-only dates as the first day of the period. A
    June 2026 paper is stored as June 1 and must still match a window starting
    June 20, so compare the end of the reported period instead.
    Undated papers pass: the source's own date filter selected them.
    """
    published = paper.published_at
    if published is None:
        return True
    precision = str(paper.raw.get("date_precision") or "day")
    if precision == "year":
        end = published.replace(year=published.year + 1, month=1, day=1)
    elif precision == "month":
        end = (
            published.replace(year=published.year + 1, month=1, day=1)
            if published.month == 12
            else published.replace(month=published.month + 1, day=1)
        )
    else:
        return published >= cutoff
    return end > cutoff


SOURCE_PRIORITY: dict[str, int] = {
    "arxiv": 0,
    "crossref": 1,
    "openalex": 2,
    "semantic_scholar": 3,
    "pubmed": 4,
}


def _candidate_arxiv_id(candidate: PaperCandidate) -> str | None:
    from app.services.lab_materials import arxiv_id_from_url, normalize_arxiv

    if candidate.source == "arxiv":
        normalized = normalize_arxiv(candidate.external_id)
        if normalized:
            return normalized
    external_ids = candidate.raw.get("external_ids")
    if isinstance(external_ids, dict) and external_ids.get("ArXiv"):
        normalized = normalize_arxiv(str(external_ids["ArXiv"]))
        if normalized:
            return normalized
    for url in (candidate.url, candidate.pdf_url or ""):
        arxiv = arxiv_id_from_url(url)
        if arxiv:
            return arxiv
    return None


def dedupe_by_doi(candidates: list[PaperCandidate]) -> list[PaperCandidate]:
    """Keep the highest-priority source when the same DOI or arXiv ID appears more than once."""
    from app.services.paper_ingestion import normalized_doi

    by_key: dict[tuple[str, str], PaperCandidate] = {
        (item.source, item.external_id): item for item in candidates
    }
    doi_owner: dict[str, tuple[str, str]] = {}
    drop: set[tuple[str, str]] = set()
    for key, cand in by_key.items():
        doi = normalized_doi(cand.doi)
        if not doi:
            continue
        existing = doi_owner.get(doi)
        if existing is None:
            doi_owner[doi] = key
            continue
        existing_source = existing[0]
        if SOURCE_PRIORITY.get(cand.source, 9) >= SOURCE_PRIORITY.get(existing_source, 9):
            drop.add(key)
        else:
            drop.add(existing)
            doi_owner[doi] = key

    arxiv_owner: dict[str, tuple[str, str]] = {}
    for key, cand in by_key.items():
        if key in drop:
            continue
        arxiv_id = _candidate_arxiv_id(cand)
        if not arxiv_id:
            continue
        existing = arxiv_owner.get(arxiv_id)
        if existing is None:
            arxiv_owner[arxiv_id] = key
            continue
        existing_source = existing[0]
        if SOURCE_PRIORITY.get(cand.source, 9) >= SOURCE_PRIORITY.get(existing_source, 9):
            drop.add(key)
        else:
            drop.add(existing)
            arxiv_owner[arxiv_id] = key

    return [cand for key, cand in by_key.items() if key not in drop]
