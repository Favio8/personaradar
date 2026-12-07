"""Regression tests for P0/P1 edge cases discovered during principal-engineer audit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.core.workspace_settings import with_workspace_overrides
from app.schemas.llm import DirectionContext, MemberContext
from app.services.discovery_ranking import lexical_score, tokenize_profile
from app.services.llm_concurrency import effective_holder_ttl
from app.services.llm_service import LlmUnavailableError, probe_ollama_readiness
from app.services.paper_documents import read_document, render_page_png, visible_page_text
from app.services.profile_learning import build_context_keywords
from app.services.sources.base import PaperCandidate
from app.services.sources.crossref import CrossrefSource


def test_corrupted_pdf_returns_none_and_empty_text_without_crashing() -> None:
    assert render_page_png(b"not-a-valid-pdf", 1) is None
    assert visible_page_text(b"not-a-valid-pdf", [1]) == {}


def test_read_document_rejects_empty_and_directory_keys(tmp_path: Path) -> None:
    settings = Settings(paper_review_dir=str(tmp_path))
    sub = tmp_path / "subdir"
    sub.mkdir()
    for bad in ("", "   ", ".", "subdir", "../outside.pdf"):
        with pytest.raises(ValueError):
            read_document(bad, settings)


def test_tokenize_profile_includes_confirmed_directions() -> None:
    ctx = MemberContext(
        member_profile_id=1,
        open_id="local",
        research_direction="",
        keywords=[],
        directions=[
            DirectionContext(
                direction_id=1,
                version_id=1,
                version_no=1,
                name="Multimodal Table Grounding",
                overview="Visual PDF verification with MiniCPM",
                keywords=["MiniCPM-V", "table grounding"],
            )
        ],
    )
    tokens = tokenize_profile(ctx)
    assert "minicpm-v" in tokens
    assert "multimodal" in tokens
    paper = PaperCandidate(
        source="arxiv",
        external_id="2601.00001",
        title="MiniCPM-V for Multimodal Table Grounding in PDFs",
        authors=["Alice"],
        abstract="We evaluate visual verification of academic tables.",
        url="https://arxiv.org/abs/2601.00001",
    )
    assert lexical_score(paper, ctx) > 0


def test_build_context_keywords_filters_expired_temporary_directions() -> None:
    yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
    profile = SimpleNamespace(
        research_direction="",
        keywords=[],
        negative_keywords=[],
        profile_data={
            "explicit": {"directions": [], "negative_topics": []},
            "inferred": {"directions": [], "negative_topics": []},
            "temporary": {
                "directions": [
                    {"name": "Expired Topic", "weight": 0.6, "expires_at": yesterday},
                    {"name": "Fresh Topic", "weight": 0.6, "expires_at": tomorrow},
                ]
            },
        },
    )
    _, positives, _ = build_context_keywords(profile)  # type: ignore[arg-type]
    assert "Fresh Topic" in positives
    assert "Expired Topic" not in positives


def test_effective_holder_ttl_uses_ollama_timeout_when_ollama_provider() -> None:
    settings = Settings(
        llm_provider="ollama",
        openai_timeout_seconds=60,
        ollama_timeout_seconds=240,
        llm_semaphore_holder_ttl=120,
    )
    assert effective_holder_ttl(settings) >= 270


def test_workspace_overrides_survive_corrupted_json(tmp_path: Path) -> None:
    (tmp_path / "model.json").write_text("{corrupted json", encoding="utf-8")
    base = Settings(single_user_mode=True, workspace_settings_dir=tmp_path)
    resolved = with_workspace_overrides(base)
    assert resolved.llm_provider == base.llm_provider


def test_probe_ollama_readiness_handles_latest_tag_and_malformed_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434",
        minicpm_text_model="openbmb/minicpm5-2b",
    )

    class OkResp:
        content = b'{"models":[{"name":"openbmb/minicpm5-2b:latest"}]}'

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"models": [{"name": "openbmb/minicpm5-2b:latest"}]}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: OkResp())
    info = probe_ollama_readiness(settings)
    assert info["provider"] == "ollama"

    class BadResp:
        content = b'{"models":null}'

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"models": None}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: BadResp())
    with pytest.raises(LlmUnavailableError):
        probe_ollama_readiness(settings)


def test_crossref_parse_works_survives_malformed_date_parts() -> None:
    source = CrossrefSource()
    response = httpx.Response(
        200,
        json={
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/test",
                        "title": ["Robust Paper"],
                        "issued": {"date-parts": [None]},
                    }
                ]
            }
        },
    )
    items = source._parse_works(response)  # noqa: SLF001
    assert len(items) == 1
    assert items[0].raw["date_precision"] == "year"
