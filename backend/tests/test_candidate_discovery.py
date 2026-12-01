from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from unittest.mock import Mock

import pytest

from app.core.config import Settings
from app.schemas.llm import MemberContext
from app.services.arxiv_rss_service import ArxivRssError
from app.services.arxiv_service import ArxivPaper
from app.services.llm_service import PaperScreeningOutcome
from app.services.pipeline import PipelineService
from app.services.sources.base import PaperCandidate


def paper(external_id: str = "2607.12345") -> ArxivPaper:
    return ArxivPaper(
        external_id=external_id,
        title="Multimodal medical imaging",
        abstract="A multimodal medical imaging method.",
        authors=["Researcher"],
        url=f"https://arxiv.org/abs/{external_id}",
        pdf_url=f"https://arxiv.org/pdf/{external_id}.pdf",
        categories=["cs.CV"],
        published_at=datetime.now(UTC),
        raw={},
    )


class FakeSearch:
    def __init__(self, result: list[ArxivPaper] | None = None, error: Exception | None = None):
        self.result = result or []
        self.error = error
        self.calls: list[tuple[list[str], int]] = []

    def search(
        self,
        terms: list[str],
        max_results: int,
        *,
        lookback_days: int | None = None,
    ) -> list[ArxivPaper]:
        self.calls.append((terms, max_results, lookback_days))
        if self.error:
            raise self.error
        return self.result[:max_results]


class FakeRss:
    def __init__(self, result: list[ArxivPaper] | None = None, error: Exception | None = None):
        self.result = result or []
        self.error = error
        self.calls: list[tuple[list[str], int]] = []

    def fetch(self, categories: list[str], max_results: int) -> list[ArxivPaper]:
        self.calls.append((categories, max_results))
        if self.error:
            raise self.error
        return self.result[:max_results]


class FakeLlm:
    def __init__(self) -> None:
        self.category_calls = 0
        self.screen_calls = 0

    def normalize_search_query(self, query: str) -> list[str]:
        return [query.replace("multimodel", "multimodal")]

    def generate_search_terms(self, members: list[MemberContext]) -> list[str]:
        return ["medical imaging"]

    def select_arxiv_categories(self, members: list[MemberContext]) -> list[str]:
        self.category_calls += 1
        return ["cs.CV", "eess.IV"]

    def screen_papers(
        self,
        papers: list[PaperCandidate],
        members: list[MemberContext],
        on_batch_complete: Callable[[int, int], None] | None = None,
    ) -> PaperScreeningOutcome:
        self.screen_calls += 1
        if on_batch_complete:
            on_batch_complete(1, 1)
        return PaperScreeningOutcome(
            ranked=[(item, 90 - index, "relevant") for index, item in enumerate(papers)],
            errors=[],
        )


def service(
    search: FakeSearch, rss: FakeRss, llm: FakeLlm | None = None
) -> PipelineService:
    llm_service = llm or FakeLlm()
    pipeline = PipelineService(
        cast(Mock, Mock()),
        settings=Settings(_env_file=None, openai_model="fake"),
        arxiv_service=cast(object, search),  # type: ignore[arg-type]
        arxiv_rss_service=cast(object, rss),  # type: ignore[arg-type]
        llm_service=cast(object, llm_service),  # type: ignore[arg-type]
    )
    # Unit tests must not call external multi-source HTTP APIs.
    pipeline._sources = {}
    return pipeline


def contexts() -> list[MemberContext]:
    # Avoid medical keywords so unit tests do not auto-enable PubMed HTTP calls.
    return [
        MemberContext(
            member_profile_id=1,
            open_id="ou_test",
            research_direction="计算机视觉",
            keywords=["multimodal"],
        )
    ]


def test_explicit_query_uses_search_api_only() -> None:
    search = FakeSearch([paper()])
    rss = FakeRss([paper()])

    result = service(search, rss)._discover_candidates(
        "feishu_search", contexts(), "multimodel medical imaging", 10
    )

    assert result.source == "arxiv_search"
    assert result.terms == ["multimodal medical imaging"]
    assert not rss.calls


def test_digest_uses_rss_and_model_screening() -> None:
    search = FakeSearch()
    rss = FakeRss([paper("2607.00001"), paper("2607.00002")])

    result = service(search, rss)._discover_candidates("feishu_digest", contexts(), None, 1)

    assert result.source == "arxiv_rss"
    assert result.categories == ["cs.CV", "eess.IV"]
    assert result.rss_raw_count == 2
    assert result.screened_count == 2
    assert len(result.candidates) == 1
    assert rss.calls[0][1] == 20
    # Per-member backfill always runs alongside RSS (empty FakeSearch here).
    assert search.calls


def test_rss_error_falls_back_to_search() -> None:
    search = FakeSearch([paper()])
    rss = FakeRss(error=ArxivRssError("RSS unavailable"))

    result = service(search, rss)._discover_candidates("scheduled_prepare", contexts(), None, 10)

    assert result.source == "arxiv_search_fallback"
    assert result.fallback_reason == "RSS unavailable"
    assert rss.calls[0][1] == 30
    assert search.calls


def test_empty_rss_falls_back_for_daily_and_test_digests() -> None:
    search = FakeSearch([paper()])
    rss = FakeRss([])

    scheduled = service(search, rss)._discover_candidates("scheduled_prepare", contexts(), None, 10)
    testing = service(search, rss)._discover_candidates("feishu_test_digest", contexts(), None, 10)

    assert scheduled.source == "arxiv_search_fallback"
    assert scheduled.candidates
    assert testing.source == "arxiv_search_fallback"
    assert testing.candidates
    assert rss.calls[-1][1] == 20


def test_fallback_failure_preserves_both_errors() -> None:
    search = FakeSearch(error=RuntimeError("HTTP 429"))
    rss = FakeRss(error=ArxivRssError("RSS unavailable"))

    with pytest.raises(RuntimeError, match="RSS unavailable.*HTTP 429"):
        service(search, rss)._discover_candidates("scheduled_prepare", contexts(), None, 10)


def test_terms_from_context_keeps_english_phrases() -> None:
    from app.services.pipeline import terms_from_context

    context = MemberContext(
        member_profile_id=16,
        open_id="ou_ling",
        research_direction="Event Camera 3D/4D Reconstruction",
        keywords=["Event Camera 3D/4D Reconstruction"],
    )
    terms = terms_from_context(context)
    assert "Event Camera 3D/4D Reconstruction" in terms
    # Shorter arXiv-friendly phrases so 7-day search is not empty.
    assert "Event Camera" in terms
    assert "Event" not in terms  # bare generic token must not appear alone


def test_select_screened_with_member_quota_reserves_minority_direction() -> None:
    from app.services.pipeline import select_screened_with_member_quota
    from app.services.sources.base import PaperCandidate

    def cand(external_id: str, title: str) -> PaperCandidate:
        return PaperCandidate(
            source="arxiv",
            external_id=external_id,
            title=title,
            abstract=title,
            authors=[],
            url=f"https://arxiv.org/abs/{external_id}",
        )

    medical_high = cand("m1", "Medical multimodal LLM")
    medical_mid = cand("m2", "CT report generation")
    medical_low = cand("m3", "Clinical VLM")
    event_paper = cand("e1", "Event camera 3D reconstruction")
    ranked = [
        (medical_high, 95, "med"),
        (medical_mid, 90, "med"),
        (medical_low, 85, "med"),
        (event_paper, 40, "event"),
    ]
    per_member = {
        "m1": {7: 95, 16: 5},
        "m2": {7: 90, 16: 5},
        "m3": {7: 85, 16: 5},
        "e1": {7: 10, 16: 88},
    }
    selected = select_screened_with_member_quota(
        ranked,
        member_ids=[7, 16],
        per_member=per_member,
        limit=3,
        min_per_member=1,
        screen_floor=40,
    )
    ids = {paper.external_id for paper in selected}
    assert "e1" in ids
    assert len(selected) == 3


def test_direction_config_categories_skip_llm_select() -> None:
    search = FakeSearch()
    rss = FakeRss([paper("2607.00001")])
    llm = FakeLlm()
    pipeline = service(search, rss, llm)
    result = pipeline._discover_candidates(
        "feishu_digest",
        contexts(),
        None,
        5,
        direction_config={
            "arxiv_categories": ["cs.RO", "cs.CV"],
            "keywords": ["event camera"],
        },
    )
    assert llm.category_calls == 0
    assert result.categories == ["cs.RO", "cs.CV"]
    assert rss.calls[0][0] == ["cs.RO", "cs.CV"]
    # Group keywords add an extra search pass.
    joined = [" ".join(call[0]) for call in search.calls]
    assert any("event camera" in blob.casefold() for blob in joined)


def test_member_backfill_terms_not_replaced_by_group_config() -> None:
    search = FakeSearch([paper("2607.10001")])
    rss = FakeRss([paper("2607.00001")])
    pipeline = service(search, rss)
    members = [
        MemberContext(
            member_profile_id=1,
            open_id="ou_a",
            research_direction="Event Camera 3D Reconstruction",
            keywords=["Event Camera 3D Reconstruction"],
        ),
        MemberContext(
            member_profile_id=2,
            open_id="ou_b",
            research_direction="event-based detection",
            keywords=["event-based detection"],
        ),
    ]
    pipeline._discover_candidates(
        "feishu_digest",
        members,
        None,
        10,
        direction_config={"keywords": ["image quality assessment"]},
    )
    member_term_blobs = [" ".join(call[0]) for call in search.calls]
    assert any("3D Reconstruction" in blob or "Event Camera" in blob for blob in member_term_blobs)
    assert any("detection" in blob.casefold() for blob in member_term_blobs)
    assert any("image quality" in blob.casefold() for blob in member_term_blobs)


def test_multi_direction_backfill_searches_each_member() -> None:
    """Each member's direction terms must be searched so minority topics enter the pool."""
    search = FakeSearch(
        [
            paper("2607.10001"),
            paper("2607.10002"),
        ]
    )
    rss = FakeRss([paper("2607.00001")])
    pipeline = service(search, rss)
    members = [
        MemberContext(
            member_profile_id=7,
            open_id="ou_a",
            research_direction="多模态大模型、医学影像",
            keywords=["多模态大模型", "医学影像"],
        ),
        MemberContext(
            member_profile_id=16,
            open_id="ou_b",
            research_direction="Event Camera 3D/4D Reconstruction",
            keywords=["Event Camera 3D/4D Reconstruction"],
        ),
    ]
    result = pipeline._discover_candidates("feishu_digest", members, None, 10)
    assert result.rss_raw_count == 1
    # Two members → two backfill search calls (plus any empty results still recorded).
    assert len(search.calls) >= 2
    joined_terms = [" ".join(call[0]) for call in search.calls]
    assert any("Event Camera" in blob for blob in joined_terms)
    assert any("医学影像" in blob or "多模态" in blob for blob in joined_terms)
    assert result.candidates


def test_ingest_lite_skips_llm_screening() -> None:
    search = FakeSearch()
    rss = FakeRss([paper("2607.00001"), paper("2607.00002")])
    llm = FakeLlm()
    result = service(search, rss, llm)._discover_candidates(
        "continuous_ingest", contexts(), None, 10
    )
    assert llm.screen_calls == 0
    assert result.candidates


def test_clustered_backfill_caps_arxiv_searches() -> None:
    search = FakeSearch([paper()])
    rss = FakeRss([paper("2607.00001")])
    pipeline = service(search, rss)
    pipeline._settings = Settings(
        _env_file=None,
        openai_model="fake",
        discovery_max_search_clusters=3,
        discovery_zero_hit_rescue_limit=0,
    )
    members = [
        MemberContext(
            member_profile_id=index,
            open_id=f"ou_{index}",
            research_direction=f"Alphatopic{index:02d}xyz",
            keywords=[f"Alphatopic{index:02d}xyz"],
        )
        for index in range(12)
    ]
    pipeline._discover_candidates("feishu_digest", members, None, 10)
    assert len(search.calls) <= 3


def test_zero_hit_member_triggers_rescue_search() -> None:
    class TermAwareSearch(FakeSearch):
        def search(
            self,
            terms: list[str],
            max_results: int,
            *,
            lookback_days: int | None = None,
        ) -> list[ArxivPaper]:
            self.calls.append((terms, max_results, lookback_days))
            blob = " ".join(terms).casefold()
            if "uniquequarkplasmaxyz" in blob:
                return [
                    ArxivPaper(
                        external_id="2607.99999",
                        title="UniqueQuarkPlasmaXYZ detector",
                        abstract="A UniqueQuarkPlasmaXYZ method.",
                        authors=["Researcher"],
                        url="https://arxiv.org/abs/2607.99999",
                        pdf_url="https://arxiv.org/pdf/2607.99999.pdf",
                        categories=["hep-ex"],
                        published_at=datetime.now(UTC),
                        raw={},
                    )
                ]
            return []

    search = TermAwareSearch()
    rss = FakeRss([paper("2607.00001")])
    members = [
        *contexts(),
        MemberContext(
            member_profile_id=99,
            open_id="ou_rare",
            research_direction="UniqueQuarkPlasmaXYZ",
            keywords=["UniqueQuarkPlasmaXYZ"],
        ),
    ]
    result = service(search, rss)._discover_candidates("feishu_digest", members, None, 10)
    joined = [" ".join(call[0]).casefold() for call in search.calls]
    assert any("uniquequarkplasmaxyz" in blob for blob in joined)
    assert any(item.external_id == "2607.99999" for item in result.candidates)
