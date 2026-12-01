from app.services.sources.base import (
    SOURCE_PRIORITY,
    PaperCandidate,
    PaperSource,
    dedupe_by_doi,
    from_arxiv_paper,
)
from app.services.sources.crossref import CrossrefSource
from app.services.sources.pubmed import PubMedSource
from app.services.sources.semantic_scholar import SemanticScholarSource

__all__ = [
    "SOURCE_PRIORITY",
    "CrossrefSource",
    "PaperCandidate",
    "PaperSource",
    "PubMedSource",
    "SemanticScholarSource",
    "dedupe_by_doi",
    "from_arxiv_paper",
]
