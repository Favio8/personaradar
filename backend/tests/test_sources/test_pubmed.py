from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from app.services.sources.pubmed import PubMedSource

SAMPLE_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>123456</PMID>
      <Article>
        <ArticleTitle>A medical imaging study</ArticleTitle>
        <Abstract>
          <AbstractText>Short abstract about imaging.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author>
            <LastName>Doe</LastName>
            <ForeName>Jane</ForeName>
          </Author>
        </AuthorList>
        <Journal>
          <Title>IEEE Transactions on Medical Imaging</Title>
          <JournalIssue>
            <PubDate>
              <Year>2026</Year>
              <Month>Mar</Month>
              <Day>10</Day>
            </PubDate>
          </JournalIssue>
        </Journal>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="doi">10.1000/pubmed</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


def test_search_returns_parsed_papers() -> None:
    source = PubMedSource()
    search_response = MagicMock()
    search_response.raise_for_status = MagicMock()
    search_response.json.return_value = {"esearchresult": {"idlist": ["123456"]}}
    fetch_response = MagicMock()
    fetch_response.raise_for_status = MagicMock()
    fetch_response.text = SAMPLE_XML

    with patch(
        "app.services.sources.pubmed.httpx.get",
        side_effect=[search_response, fetch_response],
    ):
        papers = source.search("medical imaging", max_results=5)

    assert len(papers) == 1
    paper = papers[0]
    assert paper.source == "pubmed"
    assert paper.external_id == "123456"
    assert paper.title == "A medical imaging study"
    assert paper.authors == ["Jane Doe"]
    assert paper.doi == "10.1000/pubmed"
    assert paper.published_at == datetime(2026, 3, 10, tzinfo=UTC)
    assert "imaging" in paper.abstract
    assert paper.raw["venue"] == "IEEE Transactions on Medical Imaging"


def test_fetch_recent_maps_categories() -> None:
    source = PubMedSource()
    search_response = MagicMock()
    search_response.raise_for_status = MagicMock()
    search_response.json.return_value = {"esearchresult": {"idlist": []}}
    with patch("app.services.sources.pubmed.httpx.get", return_value=search_response) as mock_get:
        source.fetch_recent(
            ["eess.IV"],
            since=datetime(2026, 1, 1, tzinfo=UTC),
            max_results=3,
        )
    term = mock_get.call_args.kwargs["params"]["term"]
    assert "medical imaging" in term
