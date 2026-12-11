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

