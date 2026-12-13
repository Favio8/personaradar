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


def test_search_respects_retry_after_and_exponential_backoff(monkeypatch) -> None:
    import httpx

    source = SemanticScholarSource()
    sleeps: list[float] = []
    monkeypatch.setattr("app.services.sources.semantic_scholar.time.sleep", sleeps.append)
    monkeypatch.setattr(source, "_rate_limit", lambda: None)

    req = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    responses = [
        httpx.Response(429, headers={"Retry-After": "8"}, request=req),
        httpx.Response(429, request=req),
        httpx.Response(200, json={"data": []}, request=req),
    ]
    calls = {"n": 0}

    def fake_get(*args, **kwargs):
        assert kwargs.get("trust_env", True) is True
        idx = calls["n"]
        calls["n"] += 1
        return responses[idx]

    monkeypatch.setattr("app.services.sources.semantic_scholar.httpx.get", fake_get)
    assert source.search("memory systems", max_results=5) == []
    assert calls["n"] == 3
    # First 429 must honor Retry-After=8 (not clamp at 3s); second uses exponential backoff.
    assert sleeps[0] == 8.0
    assert sleeps[1] >= 2.0


def test_classify_source_failure_explains_rate_limit_without_api_key() -> None:
    import httpx

    from app.services.pipeline import classify_source_failure

    req = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    exc = httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req))
    no_key = classify_source_failure("semantic_scholar", exc, has_api_key=False)
    assert no_key["code"] == "rate_limited"
    assert "429" in no_key["message"] and "API Key" in no_key["message"]

    with_key = classify_source_failure("semantic_scholar", exc, has_api_key=True)
    assert with_key["code"] == "rate_limited"
    assert "API Key" not in with_key["message"]

    timeout_info = classify_source_failure("arxiv", httpx.ReadTimeout("timed out"))
    assert timeout_info["code"] == "timeout"
    assert "超时" in timeout_info["message"]

    # Configured Semantic Scholar key returning 403 must point to invalid/expired key.
    exc_403 = httpx.HTTPStatusError("403", request=req, response=httpx.Response(403, request=req))
    bad_key_info = classify_source_failure("semantic_scholar", exc_403, has_api_key=True)
    assert bad_key_info["code"] == "auth_required"
    assert "无效" in bad_key_info["message"] and "设置" in bad_key_info["message"]


def test_whitespace_only_api_key_is_ignored() -> None:
    blank = SemanticScholarSource(api_key="   \n  ")
    assert blank.api_key == ""
    assert blank.headers == {}

    trimmed = SemanticScholarSource(api_key="  clean-key  ")
    assert trimmed.api_key == "clean-key"
    assert trimmed.headers == {"x-api-key": "clean-key"}


def test_fetch_recent_forwards_since_and_enrich_normalizes_doi(monkeypatch) -> None:
    import httpx

    monkeypatch.setattr("app.services.sources.semantic_scholar.time.sleep", lambda _s: None)
    source = SemanticScholarSource()
    req = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    resp = httpx.Response(200, json={"data": []}, request=req)
    with patch("app.services.sources.semantic_scholar.httpx.get", return_value=resp) as mock_get:
        source.fetch_recent(
            ["cs.AI"],
            since=datetime(2026, 2, 1, tzinfo=UTC),
            max_results=5,
        )
    assert mock_get.call_args.kwargs["params"]["publicationDateOrYear"].startswith("2026-02-01:")

    paper = PaperCandidate(
        source="crossref",
        external_id="10.1000/XYZ.",
        title="DOI Normalize",
        authors=[],
        abstract="",
        url="https://doi.org/10.1000/XYZ.",
        doi="https://doi.org/10.1000/XYZ.",
    )
    enrich_resp = httpx.Response(200, json={"citationCount": 7}, request=req)
    with patch(
        "app.services.sources.semantic_scholar.httpx.get", return_value=enrich_resp
    ) as mock_enrich:
        enriched = source.enrich(paper)
    assert mock_enrich.call_args.args[0].endswith("/paper/DOI:10.1000/xyz")
    assert enriched.raw["citation_count"] == 7


def test_retries_http_500_handles_non_json_and_shares_rate_limit(monkeypatch) -> None:
    import httpx

    sleeps: list[float] = []
    monkeypatch.setattr("app.services.sources.semantic_scholar.time.sleep", sleeps.append)
    source_a = SemanticScholarSource()
    source_b = SemanticScholarSource()

    # Shared class-level rate limiter applies across separate instances.
    SemanticScholarSource._last_request_ts = 0.0
    source_a._rate_limit()
    source_b._rate_limit()
    assert len(sleeps) >= 1

    # Retries HTTP 500 and handles non-JSON 200 cleanly.
    sleeps.clear()
    monkeypatch.setattr(source_a, "_rate_limit", lambda: None)
    req = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    responses = [
        httpx.Response(500, text="Internal Server Error", request=req),
        httpx.Response(200, text="<html>maintenance</html>", request=req),
    ]
    with patch("app.services.sources.semantic_scholar.httpx.get", side_effect=responses) as mg:
        assert source_a.search("agents", max_results=5) == []
    assert mg.call_count == 2
    assert len(sleeps) == 1


