from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from app.services.sources.base import PaperCandidate
from app.services.sources.semantic_scholar import SemanticScholarSource


def test_search_returns_candidates() -> None:
    source = SemanticScholarSource(api_key="test-key")
    payload = {
        "data": [
            {
                "paperId": "abc123",
                "title": "Medical imaging paper",
                "abstract": "An abstract",
                "authors": [{"name": "Ada"}],
                "externalIds": {"DOI": "10.1000/xyz"},
                "citationCount": 12,
                "publicationDate": "2026-01-02",
                "venue": "Nature Medicine",
            }
        ]
    }
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    http_get = "app.services.sources.semantic_scholar.httpx.get"
    with patch(http_get, return_value=response) as mock_get:
        papers = source.search("medical imaging", max_results=5)
    assert len(papers) == 1
    assert papers[0].source == "semantic_scholar"
    assert papers[0].external_id == "abc123"
    assert papers[0].doi == "10.1000/xyz"
    assert papers[0].authors == ["Ada"]
    assert papers[0].raw["venue"] == "Nature Medicine"
    assert "venue" in mock_get.call_args.kwargs["params"]["fields"]
    assert mock_get.call_args.kwargs["headers"]["x-api-key"] == "test-key"


def test_enrich_adds_citation_count() -> None:
    source = SemanticScholarSource()
    paper = PaperCandidate(
        source="arxiv",
        external_id="2607.1",
        title="Title",
        authors=[],
        abstract="",
        url="https://arxiv.org/abs/2607.1",
    )
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"citationCount": 42, "tldr": {"text": "short summary"}}
    with patch("app.services.sources.semantic_scholar.httpx.get", return_value=response):
        enriched = source.enrich(paper)
    assert enriched.raw["citation_count"] == 42
    assert enriched.raw["tldr"] == "short summary"


def test_fetch_recent_uses_categories_as_query() -> None:
    source = SemanticScholarSource()
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = {"data": []}
    http_get = "app.services.sources.semantic_scholar.httpx.get"
    with patch(http_get, return_value=response) as mock_get:
        source.fetch_recent(
            ["cs.CV", "eess.IV"],
            since=datetime(2026, 1, 1, tzinfo=UTC),
            max_results=10,
        )
    assert mock_get.call_args.kwargs["params"]["query"] == "cs.CV eess.IV"


def test_non_200_enrich_is_noop() -> None:
    source = SemanticScholarSource()
    paper = PaperCandidate(
        source="arxiv",
        external_id="2607.1",
        title="Title",
        authors=[],
        abstract="",
        url="https://arxiv.org/abs/2607.1",
        raw={},
    )
    response = MagicMock()
    response.status_code = 404
    with patch("app.services.sources.semantic_scholar.httpx.get", return_value=response):
        enriched = source.enrich(paper)
    assert "citation_count" not in enriched.raw
