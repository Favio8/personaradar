from collections.abc import Iterator
from unittest.mock import patch

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.services import topic_sources as sources


@pytest.fixture(autouse=True)
def isolate_provider_state() -> Iterator[None]:
    with (
        patch.object(sources, "_provider_next", {}),
        patch.object(sources, "_provider_cooldown", {}),
        patch.object(
            sources,
            "get_settings",
            return_value=Settings(
                topic_search_mode="legacy",
                topic_tavily_api_key=SecretStr(""),
                semantic_scholar_api_key=SecretStr(""),
            ),
        ),
        patch.object(sources.time, "sleep"),
    ):
        yield


def rss_response(text: str) -> httpx.Response:
    return httpx.Response(
        200, request=httpx.Request("GET", "https://cn.bing.com/search"), text=text
    )


def test_bing_region_redirect_preserves_query_and_returns_evidence() -> None:
    redirect = httpx.Response(
        302,
        headers={
            "location": "https://cn.bing.com/search?q=sensor+computing&format=rss",
        },
    )
    rss = rss_response(
        '<rss version="2.0"><channel><item><title>Sensor computing</title>'
        "<link>https://example.org/article</link><description>Sensor computing "
        "research results</description></item></channel></rss>"
    )
    with patch.object(sources.httpx, "get", side_effect=[redirect, rss]) as get:
        result = sources.search_web("sensor computing", "web")
    assert result[0]["title"] == "Sensor computing"
    assert get.call_args_list[1].args[0].endswith("q=sensor+computing&format=rss")
    assert all(not call.kwargs["follow_redirects"] for call in get.call_args_list)


@pytest.mark.parametrize(
    "location",
    [
        "http://cn.bing.com/search",
        "https://localhost/secret",
        "https://www.bing.com.evil.org/",
        "https://user:password@www.bing.com/",
        "https://cn.bing.com:8000/",
    ],
)
def test_bing_rejects_unexpected_redirect_before_request(location: str) -> None:
    with (
        patch.object(
            sources.httpx,
            "get",
            return_value=httpx.Response(
                302,
                headers={"location": location},
            ),
        ) as get,
        pytest.raises(sources.SearchUnavailable, match="非预期"),
    ):
        sources.search_web("sensor computing", "web")
    assert get.call_count == 1


def test_bing_rejects_html_challenge_and_unrelated_dictionary() -> None:
    for text, expected in [
        ("<html><title>Verify access</title></html>", "有效 RSS"),
        (
            '<rss version="2.0"><channel><item><title>感（汉字）</title>'
            "<description>感字字典释义</description></item></channel></rss>",
            "匹配不足",
        ),
    ]:
        with patch.object(sources.httpx, "get", return_value=rss_response(text)):
            rows, warning = sources._discover("感算一体 材料", "web")
        assert rows == [] and warning and expected in warning


def test_papers_fall_back_to_crossref_abstract_on_semantic_rate_limit() -> None:
    request = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    throttled = httpx.HTTPStatusError(
        "secret", request=request, response=httpx.Response(429, request=request)
    )
    crossref = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.crossref.org/works"),
        json={
            "message": {
                "items": [
                    {
                        "title": ["In-sensor computing materials"],
                        "DOI": "10.1234/example",
                        "abstract": "<jats:p>Published abstract about sensor computing.</jats:p>",
                        "published": {"date-parts": [[2025, 8]]},
                    },
                    {"title": ["No abstract"], "DOI": "10.1234/empty"},
                ]
            }
        },
    )
    with (
        patch.object(sources, "_semantic_papers", side_effect=throttled) as semantic,
        patch.object(sources.httpx, "get", return_value=crossref) as get,
        patch.object(sources, "_arxiv_papers") as arxiv,
    ):
        for _ in range(2):
            rows = sources.search_papers("in-sensor computing materials")
            assert len(rows) == 1 and rows[0]["evidence"] == "论文摘要"
            assert rows[0]["published_at"] == "2025-08"
            assert rows[0]["content"] == "Published abstract about sensor computing."
        assert semantic.call_count == 1  # Other angles respect the 429 cooldown.
        assert get.call_args.kwargs["timeout"] == 15
        arxiv.assert_not_called()


def test_arxiv_request_has_deadline_and_parses_saved_abstract() -> None:
    response = rss_response(
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        "<id>https://arxiv.org/abs/1234.5678</id><title>Sensor computing</title>"
        "<summary>Device abstract</summary><published>2025-01-01T00:00:00Z</published>"
        "</entry></feed>"
    )
    with patch.object(sources.httpx, "get", return_value=response) as get:
        rows = sources._arxiv_papers("sensor computing")
    assert rows[0]["content"] == "Device abstract"
    assert get.call_args.kwargs["timeout"] == 15


def test_failure_diagnostics_keep_provider_but_never_raw_credentials() -> None:
    request = httpx.Request("GET", "https://api.example.org?api_key=secret-key")
    error = httpx.HTTPStatusError(
        "secret-key", request=request, response=httpx.Response(429, request=request)
    )
    with (
        patch.object(sources, "_semantic_papers", side_effect=error),
        patch.object(sources, "_crossref_papers", side_effect=httpx.ReadTimeout("secret-key")),
        patch.object(sources, "_arxiv_papers", side_effect=httpx.ConnectError("secret-key")),
    ):
        rows, warning = sources._discover("sensor computing", "paper")
    assert not rows and warning
    assert "Semantic Scholar" in warning and "429" in warning
    assert "Crossref" in warning and "超时" in warning
    assert "arXiv" in warning and "TLS" in warning
    assert "secret-key" not in warning


@pytest.mark.parametrize("first", [httpx.ConnectError("TLS interrupted"), httpx.Response(503)])
def test_transient_get_failure_retries_once(first: Exception | httpx.Response) -> None:
    with patch.object(sources.httpx, "get", side_effect=[first, httpx.Response(200)]) as get:
        assert sources._get("https://api.crossref.org/works", timeout=15).status_code == 200
    assert get.call_count == 2


def test_get_never_immediately_retries_rate_limit() -> None:
    with patch.object(sources.httpx, "get", return_value=httpx.Response(429)) as get:
        assert sources._get("https://api.crossref.org/works", timeout=15).status_code == 429
    get.assert_called_once()


def test_unrelated_paper_is_not_used_when_provider_relaxes_query() -> None:
    with (
        patch.object(sources, "_semantic_papers", return_value=[]),
        patch.object(
            sources,
            "_crossref_papers",
            return_value=[
                {
                    "title": "Cloud computing in construction",
                    "content": "Integration materials",
                }
            ],
        ),
        patch.object(sources, "_arxiv_papers", return_value=[]),
    ):
        assert sources.search_papers("sensing-computing integration materials") == []
