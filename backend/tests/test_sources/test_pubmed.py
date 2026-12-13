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


def test_pubmed_sends_api_key_email_and_redacts_secret_on_error(monkeypatch) -> None:
    import httpx
    import pytest

    from app.services.pipeline import classify_source_failure

    source = PubMedSource(api_key="  ncbi-secret-999  ", email="researcher@uni.edu")
    assert source.api_key == "ncbi-secret-999"
    monkeypatch.setattr("app.services.sources.pubmed.time.sleep", lambda _s: None)

    search_response = MagicMock()
    search_response.status_code = 200
    search_response.text = ""
    search_response.raise_for_status = MagicMock()
    search_response.json.return_value = {"esearchresult": {"idlist": ["123456"]}}
    fetch_response = MagicMock()
    fetch_response.status_code = 200
    fetch_response.text = SAMPLE_XML
    fetch_response.raise_for_status = MagicMock()

    with patch(
        "app.services.sources.pubmed.httpx.get",
        side_effect=[search_response, fetch_response],
    ) as mock_get:
        papers = source.search("medical imaging", max_results=2)
    assert len(papers) == 1
    for call in mock_get.call_args_list:
        assert call.kwargs["params"]["api_key"] == "ncbi-secret-999"
        assert call.kwargs["params"]["email"] == "researcher@uni.edu"
        assert call.kwargs["params"]["tool"] == "PersonaRadar"

    # Invalid API key (HTTP 400) must raise without leaking the secret in URL/message.
    bad_req = httpx.Request(
        "GET",
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&api_key=ncbi-secret-999",
    )
    bad_resp = httpx.Response(400, text='{"error": "API key invalid"}', request=bad_req)
    with (
        patch("app.services.sources.pubmed.httpx.get", return_value=bad_resp),
        pytest.raises(httpx.HTTPStatusError) as exc_info,
    ):
        source.search("pet imaging", max_results=2)
    assert "ncbi-secret-999" not in str(exc_info.value)
    assert "ncbi-secret-999" not in str(exc_info.value.request.url)

    classified = classify_source_failure("pubmed", exc_info.value, has_api_key=True)
    assert classified["code"] == "auth_required"
    assert "PubMed" in classified["message"]


def test_pubmed_retries_on_429(monkeypatch) -> None:
    import httpx

    source = PubMedSource()
    sleeps: list[float] = []
    monkeypatch.setattr("app.services.sources.pubmed.time.sleep", sleeps.append)
    monkeypatch.setattr(source, "_throttle", lambda: None)

    req = httpx.Request("GET", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
    responses = [
        httpx.Response(429, request=req),
        httpx.Response(200, json={"esearchresult": {"idlist": []}}, request=req),
    ]
    with patch("app.services.sources.pubmed.httpx.get", side_effect=responses) as mock_get:
        assert source.search("transformer", max_results=3) == []
    assert mock_get.call_count == 2
    assert len(sleeps) == 1


def test_pubmed_retries_500_handles_non_json_and_shares_throttle(monkeypatch) -> None:
    import httpx

    sleeps: list[float] = []
    monkeypatch.setattr("app.services.sources.pubmed.time.sleep", sleeps.append)
    source_a = PubMedSource()
    source_b = PubMedSource()

    # Shared class-level throttle applies across separate instances.
    PubMedSource._last_request_ts = 0.0
    source_a._throttle()
    source_b._throttle()
    assert len(sleeps) >= 1

    # Retries HTTP 500 and returns [] on non-JSON 200 error page.
    sleeps.clear()
    monkeypatch.setattr(source_a, "_throttle", lambda: None)
    req = httpx.Request("GET", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
    responses = [
        httpx.Response(500, text="Server Error", request=req),
        httpx.Response(200, text="<html>unavailable</html>", request=req),
    ]
    with patch("app.services.sources.pubmed.httpx.get", side_effect=responses) as mock_get:
        assert source_a.search("medical imaging", max_results=3) == []
    assert mock_get.call_count == 2
    assert len(sleeps) == 1


