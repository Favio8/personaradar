from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import httpx

from app.services.arxiv_rss_service import ArxivRssService, parse_rss_entry
from app.services.arxiv_service import ArxivService, normalize_result


def test_arxiv_followup_preserves_topics_without_requiring_an_exact_phrase(monkeypatch):
    client = Mock()
    client._session.headers = {}
    client.results.return_value = []
    monkeypatch.setattr("app.services.arxiv_service.arxiv.Client", Mock(return_value=client))

    ArxivService().search(
        ["recent arXiv papers on reconstruction with event cameras"], 3, relaxed=True,
    )

    query = client.results.call_args.args[0].query
    assert 'all:"reconstruction" AND all:"event" AND all:"cameras"' in query
    assert "submittedDate:" in query


def test_normalize_arxiv_result_removes_version_suffix() -> None:
    result = SimpleNamespace(
        entry_id="https://arxiv.org/abs/2501.01234v2",
        title="  A   Paper  ",
        summary="An\nabstract",
        authors=[SimpleNamespace(name="Researcher")],
        pdf_url="https://arxiv.org/pdf/2501.01234",
        categories=["cs.AI"],
        published=datetime(2025, 1, 2, tzinfo=UTC),
        primary_category="cs.AI",
        comment=None,
        journal_ref=None,
    )

    paper = normalize_result(cast(Any, result))

    assert paper.external_id == "2501.01234"
    assert paper.title == "A Paper"
    assert paper.abstract == "An abstract"


def test_parse_rss_entry_filters_replacements_and_normalizes_version() -> None:
    replacement = {
        "id": "oai:arXiv.org:2607.12345v2",
        "title": "Updated paper",
        "summary": "arXiv:2607.12345v2 Announce Type: replace Abstract: Updated.",
    }
    assert parse_rss_entry(replacement) is None

    paper = parse_rss_entry(
        {
            "id": "oai:arXiv.org:2607.12345v1",
            "title": "  A   multimodal paper ",
            "summary": "arXiv:2607.12345v1 Announce Type: cross \nAbstract: Useful\nwork.",
            "published": "2026-07-15T00:00:00-04:00",
            "dc_creator": "Ada Lovelace, Alan Turing",
            "tags": [{"term": "cs.CV"}, {"term": "eess.IV"}],
            "links": [{"rel": "alternate", "href": "https://arxiv.org/abs/2607.12345"}],
        }
    )

    assert paper is not None
    assert paper.external_id == "2607.12345"
    assert paper.title == "A multimodal paper"
    assert paper.abstract == "Useful work."
    assert paper.authors == ["Ada Lovelace", "Alan Turing"]
    assert paper.categories == ["cs.CV", "eess.IV"]


def test_rss_service_deduplicates_and_limits(monkeypatch: Any) -> None:
    xml = b"""<?xml version=\"1.0\"?>
    <feed xmlns=\"http://www.w3.org/2005/Atom\" xmlns:arxiv=\"http://arxiv.org/schemas/atom\">
      <entry><id>oai:arXiv.org:2607.00001v1</id><title>One</title>
        <summary>Announce Type: new Abstract: First.</summary>
        <published>2026-07-15T00:00:00Z</published><category term=\"cs.CV\" /></entry>
      <entry><id>oai:arXiv.org:2607.00001v1</id><title>Duplicate</title>
        <summary>Announce Type: cross Abstract: Duplicate.</summary>
        <published>2026-07-15T00:00:00Z</published><category term=\"eess.IV\" /></entry>
      <entry><id>oai:arXiv.org:2607.00002v1</id><title>Two</title>
        <summary>Announce Type: new Abstract: Second.</summary>
        <published>2026-07-15T00:00:00Z</published><category term=\"cs.CV\" /></entry>
    </feed>"""
    request = httpx.Request("GET", "https://rss.arxiv.org/atom/cs.CV%2Beess.IV")
    response = httpx.Response(200, content=xml, request=request)
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: response)

    papers = ArxivRssService().fetch(["cs.CV", "eess.IV"], max_results=2)

    assert [paper.external_id for paper in papers] == ["2607.00001", "2607.00002"]


def test_rss_service_accepts_empty_feed(monkeypatch: Any) -> None:
    request = httpx.Request("GET", "https://rss.arxiv.org/atom/cs.CV")
    response = httpx.Response(
        200, content=b"<feed xmlns='http://www.w3.org/2005/Atom' />", request=request
    )
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: response)

    assert ArxivRssService().fetch(["cs.CV"]) == []


def test_arxiv_search_skips_non_ascii_terms_and_sanitizes_leading_hyphen(monkeypatch) -> None:
    client = Mock()
    client._session.headers = {}
    client.results.return_value = []
    monkeypatch.setattr("app.services.arxiv_service.arxiv.Client", Mock(return_value=client))

    # Pure Chinese queries must not fire invalid requests to export.arxiv.org (which returned HTTP 403).
    assert ArxivService().search(["面向大模型的知识库与记忆系统构建", "轻量级记忆"], 5) == []
    client.results.assert_not_called()

    # Leading hyphens inside LLM-generated phrases must be sanitized.
    ArxivService().search(["LLM -memory-augmented"], 5)
    query = client.results.call_args.args[0].query
    assert "-memory-augmented" not in query
    assert "LLM memory-augmented" in query


def test_arxiv_search_retries_transient_http_429_and_preserves_status(monkeypatch) -> None:
    import arxiv
    import pytest

    sleeps: list[float] = []
    monkeypatch.setattr("app.services.arxiv_service.time.sleep", sleeps.append)

    client = Mock()
    client._session.headers = {}
    attempts = {"n": 0}

    def fake_results(_search):
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise arxiv.HTTPError("https://export.arxiv.org/api/query", 1, 429)
        return []

    client.results.side_effect = fake_results
    monkeypatch.setattr("app.services.arxiv_service.arxiv.Client", Mock(return_value=client))

    assert ArxivService().search(["LLM memory"], 5) == []
    assert attempts["n"] == 2
    assert sleeps and sleeps[0] >= 1.5

    # Persistent HTTP 403 does not retry pointlessly and preserves HTTP status in error.
    client.results.side_effect = arxiv.HTTPError("https://export.arxiv.org/api/query", 1, 403)
    with pytest.raises(RuntimeError, match="HTTP 403"):
        ArxivService().search(["LLM memory"], 5)
