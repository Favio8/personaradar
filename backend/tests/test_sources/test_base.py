from datetime import UTC, datetime

from app.services.arxiv_service import ArxivPaper
from app.services.sources.base import PaperCandidate, dedupe_by_doi, from_arxiv_paper


def test_from_arxiv_paper_maps_fields() -> None:
    paper = ArxivPaper(
        external_id="2607.12345",
        title="Title",
        abstract="Abstract",
        authors=["A"],
        url="https://arxiv.org/abs/2607.12345",
        pdf_url="https://arxiv.org/pdf/2607.12345.pdf",
        categories=["cs.CV"],
        published_at=datetime.now(UTC),
        raw={"doi": "10.1000/test"},
    )
    candidate = from_arxiv_paper(paper)
    assert candidate.source == "arxiv"
    assert candidate.external_id == "2607.12345"
    assert candidate.doi == "10.1000/test"
    assert candidate.categories == ["cs.CV"]


def test_dedupe_by_doi_keeps_higher_priority_source() -> None:
    shared_doi = "10.1000/shared"
    arxiv = PaperCandidate(
        source="arxiv",
        external_id="1",
        title="A",
        authors=[],
        abstract="",
        url="https://arxiv.org/abs/1",
        doi=shared_doi,
    )
    semantic = PaperCandidate(
        source="semantic_scholar",
        external_id="ss1",
        title="A",
        authors=[],
        abstract="",
        url="https://www.semanticscholar.org/paper/ss1",
        doi=shared_doi,
    )
    pubmed = PaperCandidate(
        source="pubmed",
        external_id="pmid1",
        title="B",
        authors=[],
        abstract="",
        url="https://pubmed.ncbi.nlm.nih.gov/pmid1/",
        doi="10.1000/other",
    )
    result = dedupe_by_doi([semantic, arxiv, pubmed])
    sources = {(item.source, item.external_id) for item in result}
    assert ("arxiv", "1") in sources
    assert ("semantic_scholar", "ss1") not in sources
    assert ("pubmed", "pmid1") in sources
