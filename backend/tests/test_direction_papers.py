"""Unit tests for representative-paper normalization (no network, no DB)."""

from __future__ import annotations

import pytest

from app.services.direction_papers import (
    _extract_meta,
    dedupe_key_for,
    normalize_arxiv,
    normalize_doi,
    normalize_title,
    title_similarity,
)
from app.services.research_directions import DirectionError


def test_normalize_doi_accepts_url_prefix_and_case() -> None:
    assert normalize_doi("https://doi.org/10.1000/ABC.1") == "10.1000/abc.1"
    assert normalize_doi("doi: 10.1000/xyz") == "10.1000/xyz"
    assert normalize_doi("not a doi") is None


def test_normalize_arxiv_keeps_version() -> None:
    assert normalize_arxiv("arXiv:2401.12345v2") == "2401.12345v2"
    assert normalize_arxiv("https://arxiv.org/abs/2401.12345") == "2401.12345"
    assert normalize_arxiv("hello") is None


def test_dedupe_keys_are_stable() -> None:
    assert dedupe_key_for("doi", "10.1000/ABC") == "doi:10.1000/abc"
    assert dedupe_key_for("arxiv", "2401.12345v3") == "arxiv:2401.12345"
    assert dedupe_key_for("title", "Event  Camera!") == "title:event camera"


def test_invalid_identifiers_are_user_errors() -> None:
    with pytest.raises(DirectionError) as doi_error:
        dedupe_key_for("doi", "not-a-doi")
    assert doi_error.value.code == "invalid_doi"
    with pytest.raises(DirectionError) as url_error:
        dedupe_key_for("url", "ftp://example.com/paper")
    assert url_error.value.code == "invalid_url"


def test_title_helpers() -> None:
    assert normalize_title("Event  Camera: Detection!") == "event camera detection"
    assert title_similarity("Event Camera Detection", "event camera detection") > 0.99


def test_extract_meta_handles_both_attribute_orders() -> None:
    html = (
        '<meta name="citation_title" content="A Paper">'
        '<meta content="10.1000/A" name="citation_doi">'
        "<title>Fallback</title>"
    )
    meta = _extract_meta(html)
    assert meta["citation_title"] == "A Paper"
    assert meta["citation_doi"] == "10.1000/A"
    assert meta["title"] == "Fallback"
