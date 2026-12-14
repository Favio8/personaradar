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

    # Pure Chinese queries must not fire invalid requests to export.arxiv.org (HTTP 403).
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


def test_normalize_result_preserves_old_style_arxiv_id_and_doi() -> None:
    from app.services.sources.base import from_arxiv_paper

    result = SimpleNamespace(
        entry_id="http://arxiv.org/abs/cs/0601001v1",
        title="Classic CS Paper",
        summary="Old style identifier.",
        authors=[SimpleNamespace(name="Alice")],
        pdf_url="http://arxiv.org/pdf/cs/0601001v1",
        categories=["cs.AI"],
        published=datetime(2006, 1, 2, tzinfo=UTC),
        primary_category="cs.AI",
        comment=None,
        journal_ref=None,
        doi="10.1000/classic.001",
    )

    paper = normalize_result(cast(Any, result))
    assert paper.external_id == "cs/0601001"
    assert paper.raw["doi"] == "10.1000/classic.001"

    candidate = from_arxiv_paper(paper)
    assert candidate.external_id == "cs/0601001"
    assert candidate.doi == "10.1000/classic.001"


def test_dedupe_by_doi_normalizes_doi_includes_openalex_and_dedupes_arxiv_id() -> None:
    from app.services.sources.base import SOURCE_PRIORITY, PaperCandidate, dedupe_by_doi

    assert "openalex" in SOURCE_PRIORITY

    arxiv_doi = PaperCandidate(
        source="arxiv",
        external_id="2501.00001",
        title="Paper 1",
        authors=[],
        abstract="",
        url="https://arxiv.org/abs/2501.00001",
        doi="10.1000/ABC",
    )
    openalex_doi = PaperCandidate(
        source="openalex",
        external_id="W123",
        title="Paper 1",
        authors=[],
        abstract="",
        url="https://openalex.org/W123",
        doi="https://doi.org/10.1000/abc.",
    )
    # Same arXiv ID without DOI across sources
    arxiv_nodoi = PaperCandidate(
        source="arxiv",
        external_id="cs/0601001",
        title="Old Style",
        authors=[],
        abstract="",
        url="https://arxiv.org/abs/cs/0601001",
        doi=None,
    )
    s2_nodoi = PaperCandidate(
        source="semantic_scholar",
        external_id="s2-999",
        title="Old Style",
        authors=[],
        abstract="",
        url="https://www.semanticscholar.org/paper/s2-999",
        doi=None,
        raw={"external_ids": {"ArXiv": "cs/0601001v2"}},
    )
    result = dedupe_by_doi([openalex_doi, arxiv_doi, s2_nodoi, arxiv_nodoi])
    keys = {(c.source, c.external_id) for c in result}
    assert keys == {("arxiv", "2501.00001"), ("arxiv", "cs/0601001")}


def test_arxiv_search_catalog_routes_through_retry_helper(monkeypatch) -> None:
    import arxiv

    sleeps: list[float] = []
    monkeypatch.setattr("app.services.arxiv_service.time.sleep", sleeps.append)

    client = Mock()
    client._session.headers = {}
    attempts = {"n": 0}

    def flaky_results(_search):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise arxiv.HTTPError("https://export.arxiv.org/api/query", 1, 503)
        return []

    client.results.side_effect = flaky_results
    monkeypatch.setattr("app.services.arxiv_service.arxiv.Client", Mock(return_value=client))

    assert ArxivService().search_catalog([["transformer"]], 5, match_all=True) == []
    assert attempts["n"] == 2
    assert len(sleeps) == 1


def test_rss_service_validates_categories_skips_4xx_retry_and_caps_size(monkeypatch: Any) -> None:
    import pytest

    from app.services import arxiv_rss_service
    from app.services.arxiv_rss_service import ArxivRssError

    sleeps: list[float] = []
    monkeypatch.setattr(arxiv_rss_service.time, "sleep", sleeps.append)

    # 1. Invalid categories are stripped; all-invalid returns [] without network call.
    called_urls: list[str] = []

    def fail_get(url: str, **_kw: Any) -> httpx.Response:
        called_urls.append(url)
        req = httpx.Request("GET", url)
        return httpx.Response(404, request=req)

    monkeypatch.setattr(httpx, "get", fail_get)
    assert ArxivRssService().fetch(["../etc/passwd", "bad cat", "cs.AI?x=1"]) == []
    assert called_urls == []

    # 2. Permanent 404 is NOT retried and sleeps 0 times.
    with pytest.raises(ArxivRssError):
        ArxivRssService().fetch(["cs.CV", "bad/cat"])
    assert called_urls == ["https://rss.arxiv.org/atom/cs.CV"]
    assert sleeps == []

    # 3. Oversized streaming response aborts early without reading further chunks.
    monkeypatch.undo()
    monkeypatch.setattr(arxiv_rss_service.time, "sleep", sleeps.append)
    chunks_read = 0

    class FakeStreamResponse:
        def __init__(self) -> None:
            self.headers = httpx.Headers({})

        def __enter__(self) -> "FakeStreamResponse":
            return self

        def __exit__(self, *_exc: Any) -> bool:
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self):
            nonlocal chunks_read
            for _ in range(10):
                chunks_read += 1
                yield b"a" * (2 * 1024 * 1024)

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *_exc: Any) -> bool:
            return False

        def stream(self, *_args: Any, **_kw: Any) -> FakeStreamResponse:
            return FakeStreamResponse()

    monkeypatch.setattr(arxiv_rss_service.httpx, "Client", FakeClient)
    with pytest.raises(ArxivRssError, match="maximum allowed size"):
        ArxivRssService().fetch(["cs.CV"])
    assert chunks_read == 3


def test_parse_rss_entry_handles_rfc2822_and_published_parsed() -> None:
    updated = parse_rss_entry(
        {
            "id": "oai:arXiv.org:2607.55554v1",
            "summary": "Announce Type: new Abstract: Missing publication date.",
            "published": "",
            "updated": "2026-07-14T00:00:00Z",
        }
    )
    assert updated is not None
    assert updated.published_at == datetime(2026, 7, 14, tzinfo=UTC)

    rfc_paper = parse_rss_entry(
        {
            "id": "oai:arXiv.org:2607.55555v1",
            "title": "RFC Date Paper",
            "summary": "Announce Type: new Abstract: RFC date abstract.",
            "published": "Wed, 15 Jul 2026 04:00:00 GMT",
        }
    )
    assert rfc_paper is not None
    assert rfc_paper.published_at == datetime(2026, 7, 15, 4, 0, tzinfo=UTC)

    fallback_paper = parse_rss_entry(
        {
            "id": "oai:arXiv.org:2607.55556v1",
            "title": "Struct Date Paper",
            "summary": "Announce Type: new Abstract: Struct date abstract.",
            "published": "not-a-date",
            "published_parsed": (2026, 7, 16, 12, 30, 0, 3, 197, 0),
        }
    )
    assert fallback_paper is not None
    assert fallback_paper.published_at == datetime(2026, 7, 16, 12, 30, tzinfo=UTC)

