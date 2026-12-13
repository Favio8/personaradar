from unittest.mock import MagicMock, patch

from app.services.sources.crossref import CrossrefSource


def test_resolve_doi_returns_matching_title() -> None:
    source = CrossrefSource(mailto="radar@example.com")
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "message": {
            "items": [
                {"title": ["Totally different paper"], "DOI": "10.1000/other"},
                {"title": ["Deep Learning for Medical Imaging"], "DOI": "10.1000/match"},
            ]
        }
    }
    with patch("app.services.sources.crossref.httpx.get", return_value=response) as mock_get:
        doi = source.resolve_doi("Deep Learning for Medical Imaging")
    assert doi == "10.1000/match"
    assert "mailto:radar@example.com" in mock_get.call_args.kwargs["headers"]["User-Agent"]


def test_resolve_doi_returns_none_when_not_similar() -> None:
    source = CrossrefSource()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "message": {"items": [{"title": ["Completely unrelated"], "DOI": "10.1000/x"}]}
    }
    with patch("app.services.sources.crossref.httpx.get", return_value=response):
        assert source.resolve_doi("Deep Learning for Medical Imaging") is None


def test_resolve_doi_returns_none_on_non_200() -> None:
    source = CrossrefSource()
    response = MagicMock()
    response.status_code = 500
    with patch("app.services.sources.crossref.httpx.get", return_value=response):
        assert source.resolve_doi("Any title") is None


def test_crossref_strips_header_injection_from_mailto() -> None:
    source = CrossrefSource(mailto="  me@uni.edu\r\nX-Injected: yes  ")
    ua = source.headers["User-Agent"]
    assert "\r" not in ua and "\n" not in ua
    assert "mailto:me@uni.edu" in ua


def test_crossref_retries_lookup_venue_resolve_with_retry_after_and_unescapes_jats(
    monkeypatch,
) -> None:
    from datetime import UTC, datetime

    import httpx

    sleeps: list[float] = []
    monkeypatch.setattr("app.services.sources.crossref.time.sleep", sleeps.append)
    source = CrossrefSource(mailto="radar@example.com")
    req = httpx.Request("GET", "https://api.crossref.org/works")

    # 1. lookup() retries 429 honoring Retry-After and HTML-unescapes JATS abstract.
    lookup_responses = [
        httpx.Response(429, headers={"Retry-After": "4"}, request=req),
        httpx.Response(
            200,
            json={
                "message": {
                    "DOI": "10.1000/jats",
                    "title": ["JATS Study"],
                    "abstract": "<jats:p>A &amp; B &lt; C &gt; D</jats:p>",
                    "author": [{"given": "Ada", "family": "Lovelace"}],
                }
            },
            request=req,
        ),
    ]
    with patch("app.services.sources.crossref.httpx.get", side_effect=lookup_responses) as mock_get:
        paper = source.lookup("10.1000/jats")
    assert paper is not None
    assert paper.abstract == "A & B < C > D"
    assert mock_get.call_count == 2
    assert sleeps == [4.0]

    # 2. search_venue() retries 503 and HTML-unescapes JATS abstract.
    sleeps.clear()
    venue_responses = [
        httpx.Response(503, request=req),
        httpx.Response(
            200,
            json={
                "message": {
                    "items": [
                        {
                            "DOI": "10.1000/v1",
                            "title": ["Venue Paper"],
                            "abstract": "<jats:p>X &amp; Y</jats:p>",
                            "container-title": ["Nature"],
                        }
                    ]
                }
            },
            request=req,
        ),
    ]
    with patch("app.services.sources.crossref.httpx.get", side_effect=venue_responses) as mock_get:
        papers = source.search_venue("Nature", since=datetime(2026, 1, 1, tzinfo=UTC))
    assert len(papers) == 1 and papers[0].abstract == "X & Y"
    assert mock_get.call_count == 2
    assert len(sleeps) == 1

    # 3. resolve_doi() retries 429 and returns matching DOI.
    sleeps.clear()
    resolve_responses = [
        httpx.Response(429, headers={"Retry-After": "2"}, request=req),
        httpx.Response(
            200,
            json={
                "message": {
                    "items": [{"title": ["Deep Learning for Imaging"], "DOI": "10.1000/retry-ok"}]
                }
            },
            request=req,
        ),
    ]
    with patch(
        "app.services.sources.crossref.httpx.get", side_effect=resolve_responses
    ) as mock_get:
        assert source.resolve_doi("Deep Learning for Imaging") == "10.1000/retry-ok"
    assert mock_get.call_count == 2
    assert sleeps == [2.0]


