"""Regression coverage for grounded reviews, canonical identity and weekly slots."""

from __future__ import annotations

import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    FeishuChat,
    JobRun,
    MemberAccount,
    MemberChatSubscription,
    MemberDigestRun,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperMatch,
    PaperSummary,
    PushLog,
)
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_paper_insights import (
    PaperClassicSlot,
    PaperDailyUsage,
    PaperDocument,
    PaperReview,
)
from app.schemas.paper_review import (
    DIMENSIONS,
    EvidenceQuote,
    PaperAsset,
    PaperChunkNotes,
    PaperReviewDraft,
)
from app.services import paper_reviews
from app.services.paper_budgets import PaperWorkPaused, cached_query, reserve_request
from app.services.paper_classics import classic_delivery_allowed
from app.services.paper_discovery import citations, recent_cutoff, venue_evidence
from app.services.paper_documents import FulltextUnavailable, parse_document
from app.services.paper_ingestion import PaperIdentityConflict, normalized_doi, persist_candidate
from app.services.paper_reviews import (
    current_review,
    perform_review,
    request_review,
    validate_assets,
    validate_review,
)
from app.services.recommendations import allocate_member_recommendations
from app.services.sources.base import PaperCandidate
from app.services.sources.openalex import OpenAlexSource, abstract_text


def settings(tmp_path: Path | None = None, **changes: Any) -> Settings:
    return Settings(
        _env_file=None,
        openai_model="synthetic-review-model",
        openai_api_key="synthetic-key",
        paper_review_enabled=True,
        paper_review_gate_enabled=True,
        paper_review_dir=str(tmp_path or Path("unused-paper-test")),
        **changes,
    )


def candidate(
    source: str = "arxiv", external_id: str = "2001.00001v1", doi: str = "10.1234/synthetic"
) -> PaperCandidate:
    arxiv_id = external_id if source == "arxiv" else "2001.00001v1"
    return PaperCandidate(
        source=source,
        external_id=external_id,
        title="Synthetic Grounded Review Paper",
        abstract="A synthetic transformer benchmark with fully documented methods.",
        authors=["Synthetic Author"],
        url=f"https://arxiv.org/abs/{arxiv_id}",
        pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
        doi=doi,
        published_at=datetime(2020, 1, 1, tzinfo=UTC),
        raw={},
    )


def pdf_bytes(
    text: str = (
        "Synthetic Grounded Review Paper. We release complete code and data. "
        "Methods and experiments provide reproducible evidence for every claim."
    ),
) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        (
            "BT /F1 12 Tf 40 700 Td (" + text.replace("(", "\\(").replace(")", "\\)") + ") Tj ET"
        ).encode()
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class ReviewLlm:
    def __init__(self, *, invalid: bool = False, callback: Any = None) -> None:
        self.calls = 0
        self.invalid = invalid
        self.callback = callback
        self.quote: EvidenceQuote | None = None
        self.last_call_metadata = {
            "requested_model": "synthetic-review-model",
            "tokens": {"total_tokens": 12},
        }

    def extract_paper_evidence(self, context: dict[str, Any], **kwargs: Any) -> PaperChunkNotes:
        self.calls += 1
        segment = next(item for item in context["segments"] if len(item["text"]) >= 20)
        self.quote = EvidenceQuote(
            locator=segment["locator"],
            quote="unsupported invented quote" if self.invalid else segment["text"][:30],
        )
        if self.callback:
            self.callback()
            self.callback = None
        return PaperChunkNotes(notes="Synthetic evidence notes", evidence=[self.quote], assets=[])

    def review_paper_evidence(self, context: dict[str, Any]) -> PaperReviewDraft:
        self.calls += 1
        assert self.quote is not None
        return PaperReviewDraft.model_validate(
            {
                "paper_type": "method",
                "dimensions": {
                    name: {
                        "score": 4,
                        "reason": "Synthetic assessment with exact evidence",
                        "confidence": "medium",
                        "gaps": [],
                        "evidence": [self.quote.model_dump()],
                    }
                    for name in DIMENSIONS
                },
                "reading_advice": "Synthetic test recommendation",
                "assets": [],
            }
        )

    def audit_paper_review(self, context: dict[str, Any]) -> PaperReviewDraft:
        self.calls += 1
        return PaperReviewDraft.model_validate(context["draft"])


def match_evidence(
    session: Session, profile: MemberProfile, config: Settings, score: int
) -> dict[str, Any]:
    from app.services.combined_recommendations import combine
    from app.services.direction_evidence import RELEVANCE_POLICY_VERSION
    from app.services.pipeline import to_member_context

    context = to_member_context(profile, session, config)
    evidence = combine(
        context, None, "", 65, personal_score=score, personal_reason="Synthetic relevance"
    )[2]
    return {
        **evidence,
        "relevance_policy_version": RELEVANCE_POLICY_VERSION,
        "raw_relevance_score": score,
        "ranking_boost": 0,
    }


def seed(
    session: Session, config: Settings, monkeypatch: pytest.MonkeyPatch
) -> tuple[Paper, MemberProfile]:
    chat = FeishuChat(
        chat_id="paper_chat",
        chat_name="Synthetic paper group",
        timezone="Asia/Shanghai",
        push_time=datetime.min.time().replace(hour=9),
        push_config={"night_silence": {"enabled": False}},
    )
    account = MemberAccount(
        username="paper_reader", open_id="paper_self", password_hash="synthetic", enabled=True
    )
    profile = MemberProfile(
        open_id="paper_self",
        name="Synthetic Reader",
        keywords=["transformer"],
        research_direction="synthetic transformers",
        enabled=True,
        classic_enabled=True,
    )
    paper = Paper(
        **{key: value for key, value in vars(candidate()).items() if key not in {"raw"}},
        raw={
            "citation_count": 1200,
            "citation_provider": "semantic_scholar",
            "fetched_at": datetime.now(UTC).isoformat(),
        },
    )
    session.add_all([chat, account, profile, paper])
    session.flush()
    session.add(
        MemberChatSubscription(
            chat_id=chat.chat_id, member_profile_id=profile.id, enabled=True, source="admin"
        )
    )
    session.add(
        PaperSummary(
            paper_id=paper.id,
            summary_zh="Synthetic summary",
            contributions=[],
            keywords=[],
            model=config.openai_model,
        )
    )
    session.add(
        PaperMatch(
            paper_id=paper.id,
            member_profile_id=profile.id,
            score=90,
            reason="Synthetic relevance",
            matched_keywords=["transformer"],
            combined_evidence=match_evidence(session, profile, config, 90),
            match_type="precise",
        )
    )
    session.commit()
    document = parse_document(pdf_bytes(), "application/pdf", paper.pdf_url or paper.url, config)
    monkeypatch.setattr(paper_reviews, "fetch_fulltext", lambda *args, **kwargs: document)
    monkeypatch.setattr(paper_reviews, "supplementary_resources", lambda *args: ([], {}))
    return paper, profile


def review(
    session: Session, paper: Paper, config: Settings, llm: ReviewLlm | None = None
) -> dict[str, Any]:
    task = request_review(session, paper, config, retry=True)
    return perform_review(session, config, task.id, task.generation, llm=llm or ReviewLlm())


@pytest.mark.parametrize(
    "value",
    [
        "10.1234/ABC",
        "doi:10.1234/abc",
        "https://doi.org/10.1234/ABC",
        "https://dx.doi.org/10.1234/abc",
    ],
)
def test_doi_forms(value: str) -> None:
    assert normalized_doi(value) == "10.1234/abc"


@pytest.mark.parametrize(
    "venue,source,precision,expected",
    [
        ("CVPR 2026", "openalex", "day", "metadata_verified"),
        ("CVPR Workshops 2026", "openalex", "day", "pending"),
        ("CVPR 2026", "arxiv", "day", "pending"),
        ("CVPR 2026", "semantic_scholar", "year", "pending"),
        ("CVPR 2025", "openalex", "day", "pending"),
        ("CVPR 2025 / 2026", "openalex", "day", "pending"),
        ("", "crossref", "day", "pending"),
    ],
)
def test_venue_identity_is_not_inferred_from_query(
    venue: str, source: str, precision: str, expected: str
) -> None:
    item = candidate(source=source)
    item.published_at = datetime(2026, 6, 1, tzinfo=UTC)
    item.raw = {"venue": venue, "date_precision": precision}
    assert venue_evidence(item)["status"] == expected


@pytest.mark.integration
def test_lower_confidence_provider_cannot_replace_verified_venue(aihot_db: Any) -> None:
    first = candidate(source="openalex", external_id="W1")
    first.published_at = datetime(2026, 6, 1, tzinfo=UTC)
    first.raw = {"venue": "CVPR 2026", "date_precision": "day"}
    first.raw["venue_evidence"] = venue_evidence(first)
    second = candidate(source="semantic_scholar", external_id="s2-1")
    second.published_at = first.published_at
    second.raw = {"venue": "CVPR Workshops 2026", "date_precision": "day"}
    second.raw["venue_evidence"] = venue_evidence(second)
    with aihot_db() as session:
        paper = persist_candidate(session, first)
        session.commit()
        merged = persist_candidate(session, second)
        assert merged.id == paper.id
        assert merged.raw["venue"] == "CVPR 2026"
        assert merged.raw["venue_evidence"]["status"] == "metadata_verified"
        assert merged.raw["providers"]["semantic_scholar"]["venue_evidence"]["status"] == "pending"


@pytest.mark.integration
def test_recent_catalog_excludes_papers_that_aged_out_of_the_12_month_window(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.paper_classics import catalog_paper_ids

    with aihot_db() as session:
        paper, profile = seed(session, settings(tmp_path), monkeypatch)
        paper.raw = {**paper.raw, "discovery_lane": "recent"}
        session.commit()
        assert (
            catalog_paper_ids(session, [profile], include_recent=True, include_classic=False) == []
        )
        paper.published_at = datetime.now(UTC)
        session.commit()
        assert catalog_paper_ids(
            session, [profile], include_recent=True, include_classic=False
        ) == [paper.id]


@pytest.mark.integration
def test_older_preprint_link_can_enrich_citations_without_replacing_newer_body(
    aihot_db: Any,
) -> None:
    current = candidate(external_id="2001.00001v2")
    current.raw = {"comment": "Current version two metadata"}
    metadata = candidate(source="openalex", external_id="W-new")
    metadata.published_at = datetime(2026, 6, 1, tzinfo=UTC)
    metadata.raw = {"citation_count": 700, "citation_provider": "openalex", "venue": "CVPR 2026"}
    metadata.raw["venue_evidence"] = venue_evidence(metadata)
    with aihot_db() as session:
        paper = persist_candidate(session, current)
        session.commit()
        original_body = paper_reviews.paper_input_hash(paper)
        enriched = persist_candidate(session, metadata)
        assert enriched.id == paper.id
        assert enriched.external_id == "2001.00001v2"
        assert enriched.pdf_url.endswith("2001.00001v2")
        assert citations(enriched)[0]["count"] == 700
        assert enriched.raw["venue_evidence"]["status"] == "metadata_verified"
        assert paper_reviews.paper_input_hash(enriched) == original_body


def test_abstract_reconstruction_and_leap_window() -> None:
    assert abstract_text({"world": [1], "hello": [0]}) == "hello world"
    assert abstract_text(None) == ""
    assert recent_cutoff(datetime(2024, 2, 29, tzinfo=UTC)).day == 28


def test_catalog_plans_english_queries_without_mutating_chinese_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.llm import MemberContext
    from app.services import paper_discovery

    context = MemberContext(
        member_profile_id=1,
        open_id="synthetic",
        research_direction="事件相机运动估计",
        keywords=["事件相机"],
    )

    class Planner:
        def __init__(self, *_args: Any) -> None:
            pass

        def generate_search_terms(self, members: Any) -> list[str]:
            return ["event camera optical flow", "event-based motion estimation"]

    monkeypatch.setattr(paper_discovery, "LlmService", Planner)
    monkeypatch.setattr(paper_discovery, "cached_query", lambda _db, _key, fetch, **kwargs: fetch())
    queries, ranking, diagnostics = paper_discovery.plan_catalog_queries(
        None, settings(), [context]
    )
    assert "event camera optical flow" in queries
    assert "event camera optical flow" in ranking[0].keywords
    assert context.keywords == ["事件相机"]
    assert diagnostics == []


def test_catalog_ranks_all_candidates_before_cap_and_interleaves_lanes() -> None:
    from app.schemas.llm import MemberContext
    from app.services.paper_discovery import rank_catalog_candidates

    config = settings(arxiv_rss_max_candidates=20, discovery_min_per_member=1)
    context = MemberContext(
        member_profile_id=1,
        open_id="synthetic",
        research_direction="event camera optical flow",
        keywords=["optical flow"],
    )
    papers = []
    for number in range(30):
        paper = candidate(external_id=f"low-{number}")
        paper.title, paper.abstract = "Unrelated lake chemistry", "Unrelated ecological content."
        paper.raw = {"discovery_lane": "classic"}
        papers.append(paper)
    for lane in ["recent", "classic"]:
        paper = candidate(external_id=lane)
        paper.title = "Event camera optical flow"
        paper.raw = {"discovery_lane": lane}
        papers.append(paper)
    selected = rank_catalog_candidates(papers, [context], config)
    assert [paper.external_id for paper in selected[:2]] == ["recent", "classic"]
    assert len(selected) == 20


def test_openalex_prefers_conference_location_over_preprint_repository() -> None:
    from app.services.sources.openalex import from_work

    paper = from_work(
        {
            "id": "https://openalex.org/W1",
            "title": "Synthetic conference paper",
            "publication_date": "2026-06-01",
            "type": "conference-paper",
            "best_oa_location": {"landing_page_url": "https://example.org/html"},
            "primary_location": {
                "source": {"display_name": "arXiv", "type": "repository"},
                "landing_page_url": "https://arxiv.org/abs/2601.00001",
                "pdf_url": "https://arxiv.org/pdf/2601.00001",
            },
            "locations": [
                {
                    "source": {
                        "display_name": "2026 IEEE/CVF Conference (CVPR)",
                        "type": "conference",
                    },
                    "landing_page_url": "https://example.org/conference/paper",
                }
            ],
        }
    )
    assert paper is not None
    assert venue_evidence(paper)["status"] == "metadata_verified"
    assert paper.pdf_url == "https://arxiv.org/pdf/2601.00001"


@pytest.mark.integration
@pytest.mark.parametrize(
    "score,match_type,expected",
    [(0, "precise", False), (90, "precise", True), (45, "explore", False)],
)
def test_automatic_review_requires_a_recommendable_match(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    score: int,
    match_type: str,
    expected: bool,
) -> None:
    from app.schemas.llm import MatchAssessment, PaperAnalysis
    from app.services.pipeline import PipelineService

    requests = []
    monkeypatch.setattr(paper_reviews, "enqueue_review", lambda *args, **kwargs: requests.append(1))
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        pipeline = object.__new__(PipelineService)
        pipeline._session, pipeline._settings = session, config

        pipeline._persist_analysis(
            paper,
            PaperAnalysis(
                summary_zh="Synthetic analysis",
                matches=[
                    MatchAssessment(
                        member_profile_id=profile.id, score=score, reason="Synthetic reason"
                    ),
                ],
            ),
            [profile],
            None,
            None,
        )
        assert bool(requests) == expected


def test_full_pdf_coverage_and_page_limit() -> None:
    data = pdf_bytes()
    result = parse_document(data, "application/pdf", "https://example.org/paper.pdf", settings())
    assert result.coverage["read_pages"] == result.coverage["pages"] == 1
    assert "We release complete code" in result.segments[0]["text"]
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(FulltextUnavailable):
        parse_document(
            output.getvalue(), "application/pdf", "https://example.org/scan.pdf", settings()
        )


def test_quotes_and_unknown_quality_cannot_be_fabricated() -> None:
    llm = ReviewLlm()
    llm.extract_paper_evidence(
        {
            "segments": [
                {
                    "locator": "page 1",
                    "text": "Synthetic complete evidence from the original paper.",
                }
            ]
        }
    )
    draft = llm.review_paper_evidence({})
    assert (
        validate_review(
            draft, {"page 1": "Synthetic complete evidence from the original paper."}, set()
        )
        == 80
    )
    draft.dimensions["method"].score = None
    draft.dimensions["method"].gaps = ["missing proof"]
    assert (
        validate_review(
            draft, {"page 1": "Synthetic complete evidence from the original paper."}, set()
        )
        is None
    )
    with pytest.raises(ValueError):
        validate_review(draft, {"page 1": "different text"}, set())


@pytest.mark.integration
def test_canonical_identity_and_arxiv_version_never_regress(aihot_db: Any) -> None:
    with aihot_db() as session:
        legacy = Paper(id=2**33, **vars(candidate()))
        session.add(legacy)
        session.commit()
        first = persist_candidate(session, candidate())
        session.commit()
        second = candidate(
            source="semantic_scholar",
            external_id="synthetic-s2",
            doi="https://doi.org/10.1234/SYNTHETIC",
        )
        assert persist_candidate(session, second).id == first.id
        latest = candidate(external_id="2001.00001v2")
        latest.title = "Synthetic Grounded Review Paper Version Two"
        latest.url = "https://arxiv.org/abs/2001.00001v2"
        latest.pdf_url = "https://arxiv.org/pdf/2001.00001v2"
        persist_candidate(session, latest)
        persist_candidate(session, candidate())
        session.commit()
        session.refresh(first)
        assert first.external_id.endswith("v2")
        assert first.title.endswith("Version Two")
        assert session.scalar(select(func.count(Paper.id))) == 1


@pytest.mark.integration
def test_legacy_identity_conflicts_are_quarantined(aihot_db: Any) -> None:
    with aihot_db() as session:
        for index in range(2):
            item = candidate(external_id=f"2001.0000{index}")
            session.add(Paper(**vars(item)))
        session.commit()
        with pytest.raises(PaperIdentityConflict):
            persist_candidate(session, candidate())
        assert session.scalar(select(func.count(Paper.id))) == 2


@pytest.mark.integration
def test_request_budget_is_atomic_under_concurrency(aihot_db: Any) -> None:
    def reserve() -> bool:
        with aihot_db() as session:
            try:
                reserve_request(session, "concurrent", 3)
                return True
            except PaperWorkPaused:
                return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda _: reserve(), range(8))) == 3
    with aihot_db() as session:
        assert session.scalar(select(PaperDailyUsage.count)) == 3


@pytest.mark.integration
def test_unlimited_budget_keeps_atomic_usage_beyond_previous_limit(aihot_db: Any) -> None:
    with aihot_db() as session:
        session.add(
            PaperDailyUsage(
                purpose="paper_review",
                usage_date=datetime.now(ZoneInfo("Asia/Shanghai")).date(),
                count=50,
            )
        )
        session.commit()

    def reserve() -> None:
        with aihot_db() as session:
            reserve_request(session, "paper_review", 0)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: reserve(), range(16)))
    with aihot_db() as session:
        assert session.scalar(select(PaperDailyUsage.count)) == 66


@pytest.mark.integration
@pytest.mark.parametrize("total,anonymous,allowed", [(0, 0, True), (1, 0, False), (0, 1, False)])
def test_openalex_unlimited_and_explicit_limits(
    aihot_db: Any, monkeypatch: pytest.MonkeyPatch, total: int, anonymous: int, allowed: bool
) -> None:
    calls: list[int] = []

    def fetch(*args: Any, **kwargs: Any) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200, json={"results": [], "meta": {}}, request=httpx.Request("GET", args[0])
        )

    monkeypatch.setattr("app.services.sources.openalex.httpx.get", fetch)
    with aihot_db() as session:
        session.add(
            PaperDailyUsage(
                purpose="openalex_anonymous", usage_date=datetime.now(UTC).date(), count=40
            )
        )
        session.commit()
        source = OpenAlexSource(
            session,
            settings(openalex_daily_requests=total, openalex_anonymous_daily_requests=anonymous),
        )
        if allowed:
            assert source.query("synthetic unlimited query") == []
            assert len(calls) == 1
        else:
            with pytest.raises(PaperWorkPaused):
                source.query("synthetic unlimited query")
            assert calls == []


@pytest.mark.integration
@pytest.mark.parametrize("limit,enabled,expected", [(0, True, 2), (1, True, 1), (0, False, 0)])
def test_catalog_zero_search_limit_keeps_planned_queries(
    aihot_db: Any, monkeypatch: pytest.MonkeyPatch, limit: int, enabled: bool, expected: int
) -> None:
    from app.services import paper_discovery

    config = settings(paper_search_tencent_enabled=enabled, paper_search_tencent_task_calls=limit)
    queries = {"synthetic event vision": [], "synthetic anomaly detection": []}
    monkeypatch.setattr(paper_discovery, "plan_catalog_queries", lambda *args: (queries, [], []))
    monkeypatch.setattr(OpenAlexSource, "query", lambda *args, **kwargs: [])
    monkeypatch.setattr(paper_discovery, "_cached_semantic", lambda *args: [])
    calls: list[str] = []

    def search(*args: Any) -> list[dict[str, Any]]:
        calls.append(args[-1])
        return []

    monkeypatch.setattr(paper_discovery, "supplement_search", search)
    with aihot_db() as session:
        job = JobRun(kind="paper_discovery", status="running", parameters={}, result={})
        session.add(job)
        session.commit()
        papers, _ = paper_discovery.collect_catalog(session, config, job)
        assert papers == []
        assert len(calls) == expected
        assert calls == [
            query + " conference paper project code" for query in list(queries)[:expected]
        ]


@pytest.mark.integration
def test_query_cache_coalesces_and_does_not_leak_mutations(aihot_db: Any) -> None:
    calls = 0
    lock = threading.Lock()

    def fetch() -> dict[str, Any]:
        nonlocal calls
        with lock:
            calls += 1
        time.sleep(0.05)
        return {"rows": [{"value": "original"}]}

    with aihot_db() as session:
        first = cached_query(session, {"provider": "synthetic", "query": "one"}, fetch)
        second = cached_query(session, {"provider": "synthetic", "query": "one"}, fetch)
        assert second["cache_reused"] is True
        assert calls == 1
        first["rows"][0]["value"] = "changed"
        third = cached_query(session, {"provider": "synthetic", "query": "one"}, fetch)
        assert third["rows"][0]["value"] == "original"


@pytest.mark.integration
@pytest.mark.parametrize("mime", ["application/pdf", "text/html"])
def test_extracted_null_glyphs_can_be_persisted_and_reviewed(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mime: str
) -> None:
    config = settings(tmp_path)
    extracted = (
        "Synthetic Grounded Review Paper. Introduction describes the work. "
        "Method includes a missing glyph \x00 and complete experimental evidence. "
        "Conclusion and references document the limitations.\n"
    ) * 30
    body = pdf_bytes(extracted)
    if mime == "text/html":
        body = b"<html><body>Original full article</body></html>"
        monkeypatch.setattr(
            "app.services.paper_documents.trafilatura.extract", lambda *a, **k: extracted
        )
    document = parse_document(body, mime, "https://example.org/full-paper", config)
    assert document.body == body
    assert "\ufffd" in document.segments[0]["text"]
    assert all("\x00" not in segment["text"] for segment in document.segments)
    with aihot_db() as session:
        paper, _ = seed(session, config, monkeypatch)
        monkeypatch.setattr(paper_reviews, "fetch_fulltext", lambda *a, **k: document)
        assert review(session, paper, config)["status"] == "ready"
        stored = session.scalar(select(PaperDocument).where(PaperDocument.paper_id == paper.id))
        assert stored is not None
        assert stored.segments == document.segments
        assert current_review(session, paper, config) is not None


@pytest.mark.integration
def test_review_ready_cache_and_rule_invalidation(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, _ = seed(session, config, monkeypatch)
        llm = ReviewLlm()
        assert review(session, paper, config, llm)["status"] == "ready"
        assert llm.calls == 3
        assert current_review(session, paper, config).quality_score == 80
        assert review(session, paper, config, llm)["reused"] is True
        assert llm.calls == 3
        assert (
            current_review(
                session, paper, config.model_copy(update={"paper_review_rule_version": "next"})
            )
            is None
        )


@pytest.mark.integration
def test_unlimited_review_can_exceed_daily_and_per_paper_call_counts(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = settings(tmp_path, paper_review_chunk_chars=4000)
    writer = PdfWriter()
    reader = PdfReader(
        io.BytesIO(
            pdf_bytes(
                "Synthetic Grounded Review Paper. Complete method and experimental evidence. " * 45
            )
        )
    )
    for _ in range(14):
        writer.add_page(reader.pages[0])
    output = io.BytesIO()
    writer.write(output)
    document = parse_document(
        output.getvalue(), "application/pdf", "https://example.org/paper.pdf", config
    )
    with aihot_db() as session:
        paper, _ = seed(session, config, monkeypatch)
        session.add(
            PaperDailyUsage(
                purpose="paper_review",
                usage_date=datetime.now(ZoneInfo("Asia/Shanghai")).date(),
                count=50,
            )
        )
        session.commit()
        monkeypatch.setattr(paper_reviews, "fetch_fulltext", lambda *args, **kwargs: document)
        llm = ReviewLlm()
        assert review(session, paper, config, llm)["status"] == "ready"
        assert llm.calls > 12
        assert session.scalar(select(PaperDailyUsage.count)) == 51


@pytest.mark.integration
@pytest.mark.parametrize(
    "score,match_type,requested_by,expected",
    [
        (25, "precise", None, False),
        (90, "precise", None, True),
        (45, "explore", None, False),
        (55, "follow", None, False),
        (25, "precise", "synthetic-reader", True),
    ],
)
def test_budget_recovery_rechecks_automatic_review_relevance(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    score: int,
    match_type: str,
    requested_by: str | None,
    expected: bool,
) -> None:
    from app.workers import paper_tasks

    config = settings(tmp_path)
    queued: list[int] = []
    monkeypatch.setattr(paper_tasks, "SessionLocal", aihot_db)
    monkeypatch.setattr(paper_tasks, "get_settings", lambda: config)
    monkeypatch.setattr(
        paper_reviews, "enqueue_review", lambda session, paper, *a, **k: queued.append(paper.id)
    )
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        match = session.scalar(select(PaperMatch).where(PaperMatch.paper_id == paper.id))
        assert match is not None
        match.score = score
        match.match_type = match_type
        match.combined_evidence = match_evidence(session, profile, config, score)
        request_review(session, paper, config)
        task = request_review(session, paper, config, retry=True, requested_by=requested_by)
        assert task.requested_by == requested_by
        task.status = "budget_paused"
        task.error_code = "budget_paused"
        task.finished_at = datetime.now(UTC)
        session.commit()
        assert paper_tasks.reconcile_paper_reviews()["dispatched"] == int(expected)
        assert bool(queued) == expected
        if not expected:
            session.refresh(task)
            assert task.status == "waiting_relevance"
            assert task.error_code == "relevance_not_qualified"
            match.score = 90
            match.match_type = "precise"
            match.combined_evidence = match_evidence(session, profile, config, 90)
            session.commit()
            assert paper_tasks.reconcile_paper_reviews()["dispatched"] == 1
            assert queued == [paper.id]


@pytest.mark.integration
@pytest.mark.parametrize(
    "invalid,budget,expected", [(True, 20, "failed"), (False, 1, "budget_paused")]
)
def test_review_failure_never_publishes_ready(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid: bool,
    budget: int,
    expected: str,
) -> None:
    config = settings(tmp_path, paper_review_daily_attempts=budget)
    with aihot_db() as session:
        paper, _ = seed(session, config, monkeypatch)
        if not invalid:
            reserve_request(session, "paper_review", budget)
        assert review(session, paper, config, ReviewLlm(invalid=invalid))["status"] == expected
        assert current_review(session, paper, config) is None
        assert session.scalar(select(func.count(PaperReview.id))) == 0


@pytest.mark.integration
def test_old_generation_cannot_publish_over_new_content(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = settings(tmp_path)
    with aihot_db() as session:
        paper, _ = seed(session, config, monkeypatch)

        def change() -> None:
            with aihot_db() as other:
                current = other.get(Paper, paper.id)
                current.abstract = "Changed source content"
                paper_reviews.invalidate_changed_review(other, current)
                other.commit()

        assert review(session, paper, config, ReviewLlm(callback=change))["status"] == "stale"
        session.expire_all()
        assert current_review(session, session.get(Paper, paper.id), config) is None


@pytest.mark.integration
def test_classic_has_independent_weekly_quota_and_time_guard(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = settings(tmp_path, paper_classics_enabled=True, daily_max_papers_per_member=1)
    with aihot_db() as session:
        classic, profile = seed(session, config, monkeypatch)
        assert review(session, classic, config)["status"] == "ready"
        new = candidate(external_id="2611.00001", doi="10.1234/new")
        new.published_at = datetime.now(UTC)
        paper = persist_candidate(session, new)
        session.add(PaperSummary(paper_id=paper.id, summary_zh="new", model=config.openai_model))
        session.add(
            PaperMatch(
                paper_id=paper.id,
                member_profile_id=profile.id,
                score=90,
                reason="new",
                matched_keywords=[],
                match_type="precise",
                combined_evidence=match_evidence(session, profile, config, 90),
            )
        )
        session.commit()
        assert review(session, paper, config)["status"] == "ready"
        today = datetime.now(UTC).date()
        monday = today + timedelta(days=(-today.weekday()) % 7)
        job = JobRun(kind="daily_digest", chat_id="paper_chat", parameters={}, result={})
        session.add(job)
        session.commit()
        result = allocate_member_recommendations(
            session, config, job, "paper_chat", [profile], [paper.id], monday
        )
        session.commit()
        assert set(result.paper_ids) == {classic.id, paper.id}
        recs = list(session.scalars(select(MemberRecommendation)))
        assert sorted(rec.content_lane for rec in recs) == ["classic", "recent"]
        assert session.scalar(select(func.count(PaperClassicSlot.id))) == 1
        rec = next(rec for rec in recs if rec.content_lane == "classic")
        at_ten = datetime.combine(monday, datetime.min.time(), tzinfo=UTC) + timedelta(hours=2)
        assert classic_delivery_allowed(
            session, profile, classic, "paper_chat", rec.combined_evidence, now=at_ten
        )
        assert not classic_delivery_allowed(
            session,
            profile,
            classic,
            "paper_chat",
            rec.combined_evidence,
            now=at_ten - timedelta(hours=2),
        )
        assert not classic_delivery_allowed(
            session,
            profile,
            classic,
            "paper_chat",
            rec.combined_evidence,
            now=at_ten + timedelta(days=1),
        )
        profile.classic_enabled = False
        assert not classic_delivery_allowed(
            session, profile, classic, "paper_chat", rec.combined_evidence, now=at_ten
        )


@pytest.mark.integration
def test_library_duplicate_is_idempotent_at_capacity(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import lab_materials

    config = settings(tmp_path).model_copy(update={"lab_max_materials_per_direction": 1})
    monkeypatch.setattr(lab_materials, "_settings", lambda: config)
    with aihot_db() as session:
        paper, _ = seed(session, config, monkeypatch)
        account = session.scalar(select(MemberAccount))
        direction = LabDirection(
            name="Synthetic direction",
            name_key="synthetic",
            description="Synthetic paper materials",
            status="active",
            owner_account_id=account.id,
        )
        session.add(direction)
        session.commit()
        first = lab_materials.create_from_library(
            session, direction, account.id, paper_ids=[paper.id], entry_point="feishu"
        )
        session.commit()
        second = lab_materials.create_from_library(
            session, direction, account.id, paper_ids=[paper.id]
        )
        session.commit()
        assert first["created"][0]["id"] == second["skipped"][0]["material_id"]
        assert session.scalar(select(func.count(LabDirectionMaterial.id))) == 1
        material = session.scalar(select(LabDirectionMaterial))
        assert material.extracted_payload["entry_point"] == "feishu"
        assert direction.profile_status == "pending"


@pytest.mark.integration
def test_openalex_anonymous_caches_and_pauses_on_provider_limit(
    aihot_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def request(url: str, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs)
        return httpx.Response(
            429, request=httpx.Request("GET", url), json={"error": "daily budget exhausted"}
        )

    monkeypatch.setattr("app.services.sources.openalex.httpx.get", request)
    with aihot_db() as session:
        source = OpenAlexSource(session, settings())
        with pytest.raises(PaperWorkPaused):
            source.query("synthetic one")
        with pytest.raises(PaperWorkPaused):
            source.query("synthetic two")
        assert len(calls) == 1
        assert calls[0]["params"]["page"] == 1
        assert "cursor" not in calls[0]["params"]
        assert "Authorization" not in calls[0]["headers"]


def test_citation_zero_is_distinct_from_unknown() -> None:
    paper = Paper(
        source="arxiv", raw={"citation_count": 0, "citation_provider": "semantic_scholar"}
    )
    assert citations(paper)[0]["count"] == 0
    paper.raw = {"citation_count": None}
    assert citations(paper) == []


@pytest.mark.integration
def test_openalex_honors_provider_retry_after_for_paced_free_accounts(
    aihot_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models_paper_insights import PaperQueryCache

    def limited(url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(
            429,
            request=httpx.Request("GET", url),
            headers={"Retry-After": "300"},
            json={"error": "Account budget pace limit"},
        )

    monkeypatch.setattr("app.services.sources.openalex.httpx.get", limited)
    with aihot_db() as session:
        before = datetime.now(UTC)
        with pytest.raises(PaperWorkPaused):
            OpenAlexSource(session, settings()).query("synthetic paced query")
        pause = session.scalar(select(PaperQueryCache).where(PaperQueryCache.owner == "openalex"))
        assert 295 <= (pause.expires_at - before).total_seconds() <= 305


@pytest.mark.integration
def test_openalex_pause_display_tracks_the_current_key_after_configuration_change(
    aihot_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.routes import paper_insights
    from app.db.models_paper_insights import PaperQueryCache
    from app.services.sources.openalex import openalex_pause_key

    previous = settings()
    active = settings(openalex_api_key="synthetic-new-key")
    monkeypatch.setattr(paper_insights, "get_settings", lambda: active)
    with aihot_db() as session:
        session.add(
            PaperQueryCache(
                key=openalex_pause_key(previous),
                owner="openalex",
                status="paused",
                payload={},
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        session.commit()
        assert paper_insights.discovery_status(session)["source_pauses"] == []


def test_crossref_follow_discovery_remains_available_with_custom_source_preferences() -> None:
    from app.services.follow_service import paper_source_allowed

    assert paper_source_allowed({"arxiv": True, "openalex": False}, "crossref")


def test_shared_search_cache_keeps_original_receipt_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import paper_discovery

    payload = {
        "receipt_id": "synthetic-receipt",
        "cache_reused": True,
        "results": [{"url": "https://example.org/paper"}],
    }
    monkeypatch.setattr(paper_discovery, "cached_query", lambda *args, **kwargs: payload)
    result = paper_discovery.supplement_search(
        None,
        settings(),
        "paper_review",
        "synthetic-task",
        2,
        "synthetic query",
    )
    assert result[0]["search_receipt_id"] == "synthetic-receipt"
    assert result[0]["search_cache_reused"] is True
    assert "search_receipt_id" not in payload["results"][0]


def test_model_selects_original_fragments_instead_of_rewriting_quotes() -> None:
    import json

    from app.services.llm_service import LlmService

    service = object.__new__(LlmService)
    original = "Original numerical result is 0.173, including the exact equation notation."

    def select_fragment(_system: str, user: str, **kwargs: Any) -> dict[str, Any]:
        payload = json.loads(user)
        identifier = payload["fragments"][0]["locator"]
        assert payload["fragments"][0]["text"] == original
        return {"notes": "选中原文实验结果", "evidence": [{"locator": identifier}], "assets": []}

    service._json_completion = select_fragment
    notes = service.extract_paper_evidence(
        {
            "segments": [{"locator": "pdf:3", "text": original}],
            "observed_urls": [],
        }
    )
    assert notes.evidence[0] == EvidenceQuote(locator="pdf:3", quote=original)


def test_model_cannot_select_an_invented_evidence_fragment() -> None:
    from app.services.llm_service import _restore_paper_evidence

    with pytest.raises(ValueError):
        _restore_paper_evidence({"evidence": [{"locator": "invented"}]}, {})


def test_evidence_id_wire_forms_resolve_to_the_same_original_quote() -> None:
    from app.services.llm_service import _restore_paper_evidence

    quote = {"locator": "pdf:1", "quote": "Original evidence remains unchanged."}
    result = _restore_paper_evidence(
        {"evidence": ["f1"], "assets": [{"evidence": "f1"}]}, {"f1": quote}
    )
    assert result["evidence"] == [quote]
    assert result["assets"][0]["evidence"] == quote


def test_invalid_model_reference_is_repaired_once_and_all_usage_is_kept() -> None:
    import json

    from app.services.llm_service import LlmService

    service = object.__new__(LlmService)
    calls = 0

    def respond(_system: str, user: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        payload = json.loads(user)
        if calls == 2:
            assert "repair_feedback" in payload
        service.last_call_metadata = {"tokens": {"total_tokens": calls}}
        return {
            "notes": "synthetic",
            "evidence": [
                {"locator": "invalid" if calls == 1 else payload["fragments"][0]["locator"]},
            ],
            "assets": [],
        }

    service._json_completion = respond
    notes = service.extract_paper_evidence(
        {
            "segments": [
                {"locator": "pdf:1", "text": "Original evidence for synthetic evaluation."}
            ],
            "observed_urls": [],
        }
    )
    assert calls == 2 and notes.evidence[0].locator == "pdf:1"
    assert [row["tokens"]["total_tokens"] for row in service.paper_call_metadata] == [1, 2]


@pytest.mark.integration
def test_classic_never_sends_unreviewed_candidates_during_gate_rollout(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path, paper_classics_enabled=True).model_copy(
        update={"paper_review_gate_enabled": False},
    )
    monkeypatch.setattr(paper_reviews, "enqueue_review", lambda *args, **kwargs: None)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        today = datetime.now(UTC).date()
        monday = today + timedelta(days=(-today.weekday()) % 7)
        job = JobRun(kind="daily_digest", chat_id="paper_chat", parameters={}, result={})
        session.add(job)
        session.commit()
        result = allocate_member_recommendations(
            session,
            config,
            job,
            "paper_chat",
            [profile],
            [paper.id],
            monday,
            classic_only=True,
        )
        assert result.paper_ids == []


def test_pdf_images_use_lossless_png_for_the_existing_model_gateway() -> None:
    from app.services.paper_documents import page_images

    assert page_images(pdf_bytes(), [1])[0].startswith("data:image/png;base64,iVBOR")


@pytest.mark.integration
def test_member_http_flow_reads_review_and_contributes_to_active_directions(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.routes import member_lab_directions, paper_insights
    from app.api.security import MemberPrincipal, require_member
    from app.main import app
    from app.services import lab_materials
    from tests.test_member_auth import run_request

    config = settings(tmp_path, lab_directions_enabled=True)
    monkeypatch.setattr(paper_insights, "get_settings", lambda: config)
    monkeypatch.setattr(member_lab_directions, "get_settings", lambda: config)
    monkeypatch.setattr(lab_materials, "get_settings", lambda: config)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        assert review(session, paper, config)["status"] == "ready"
        account = session.scalar(select(MemberAccount))
        directions = [
            LabDirection(name=name, name_key=name, description="synthetic", status=status)
            for name, status in [
                ("Active A", "active"),
                ("Active B", "active"),
                ("Archived", "archived"),
            ]
        ]
        session.add_all(directions)
        session.commit()
        principal = MemberPrincipal(account.id, account.username, profile.open_id)
        app.dependency_overrides[require_member] = lambda: principal
        try:
            response = run_request(session, "GET", f"/api/member/papers/{paper.id}/review")
            assert response.status_code == 200
            assert response.json()["review_status"] == "ready"
            assert response.json()["review_usage"] is None
            catalog = run_request(
                session, "GET", "/api/member/paper-discovery?lane=classic&sort=year_asc"
            )
            assert catalog.status_code == 200
            assert catalog.json()["items"][0]["relevance_score"] == 90
            for direction in directions[:2]:
                url = f"/api/member/lab-directions/{direction.id}/materials"
                payload = {
                    "source_kind": "library",
                    "paper_ids": [paper.id],
                    "entry_point": "feishu",
                }
                created = run_request(session, "POST", url, json_body=payload)
                assert created.status_code == 201, created.text
                assert created.json()["created"][0]["paper_review_id"]
                duplicate = run_request(session, "POST", url, json_body=payload)
                assert duplicate.json()["skipped"][0]["reason"] == "duplicate"
            archived = run_request(
                session,
                "POST",
                f"/api/member/lab-directions/{directions[2].id}/materials",
                json_body=payload,
            )
            assert archived.status_code == 404
        finally:
            app.dependency_overrides.pop(require_member, None)


@pytest.mark.parametrize(
    "path",
    [
        "/api/member/paper-discovery",
        "/api/member/papers/1/review",
        "/api/member/papers/1/review/document",
        "/api/admin/paper-discovery/status",
    ],
)
def test_paper_insight_endpoints_require_authentication(path: str) -> None:
    from tests.test_member_auth import FakeSession, run_request

    assert run_request(FakeSession(), "GET", path).status_code == 401


def test_member_cannot_read_admin_review_or_retry_without_csrf() -> None:
    from tests.test_member_auth import FakeSession, make_account, run_request
    from tests.test_member_portal import member_cookies

    session = FakeSession(get_map={(MemberAccount, 1): make_account()})
    cookies = member_cookies()
    assert (
        run_request(
            session, "GET", "/api/admin/paper-discovery/status", cookies=cookies
        ).status_code
        == 401
    )
    assert (
        run_request(
            session, "POST", "/api/member/papers/1/review-retry", cookies=cookies
        ).status_code
        == 403
    )


@pytest.mark.integration
def test_legacy_source_preferences_preserve_openalex_optout(aihot_db: Any) -> None:
    from app.services.follow_service import set_paper_source_prefs

    with aihot_db() as session:
        set_paper_source_prefs(
            session,
            "paper_self",
            {
                "arxiv": True,
                "semantic_scholar": True,
                "pubmed": False,
                "openalex": False,
            },
        )
        session.commit()
        result = set_paper_source_prefs(
            session,
            "paper_self",
            {
                "arxiv": True,
                "semantic_scholar": True,
                "pubmed": False,
            },
        )
        assert result["items"]["openalex"] is False


@pytest.mark.integration
@pytest.mark.parametrize("lab_enabled", [False, True])
def test_review_metadata_requires_verifiable_original_relevance(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lab_enabled: bool,
) -> None:
    from app.services.direction_evidence import delivery_allowed

    config = settings(tmp_path, lab_recommendations_enabled=lab_enabled)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        assert not delivery_allowed(session, config, profile, paper, [], chat_id="paper_chat")
        assert review(session, paper, config)["status"] == "ready"
        assert not delivery_allowed(
            session,
            config,
            profile,
            paper,
            [],
            threshold=65,
            chat_id="paper_chat",
            combined_evidence={"recommendation_match_type": "precise"},
        )

        assert delivery_allowed(
            session,
            config,
            profile,
            paper,
            [],
            threshold=65,
            chat_id="paper_chat",
            combined_evidence=match_evidence(session, profile, config, 90),
        )


@pytest.mark.integration
def test_classic_only_allocation_preserves_legacy_daily_path(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path, paper_classics_enabled=True)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        assert review(session, paper, config)["status"] == "ready"
        today = datetime.now(UTC).date()
        monday = today + timedelta(days=(-today.weekday()) % 7)
        job = JobRun(kind="daily_digest", chat_id="paper_chat", parameters={}, result={})
        session.add(job)
        session.commit()
        result = allocate_member_recommendations(
            session,
            config,
            job,
            "paper_chat",
            [profile],
            [],
            monday,
            classic_only=True,
        )
        session.commit()
        assert result.paper_ids == [paper.id]
        assert session.scalar(select(MemberRecommendation.content_lane)) == "classic"


@pytest.mark.integration
def test_classic_delivery_in_legacy_direct_mode_records_weekly_usage(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import paper_classics
    from app.services.pipeline import PipelineService

    config = settings(tmp_path, paper_classics_enabled=True)
    with aihot_db() as session:
        paper, profile = seed(session, config, monkeypatch)
        assert review(session, paper, config)["status"] == "ready"
        today = datetime.now(UTC).date()
        monday = today + timedelta(days=(-today.weekday()) % 7)
        now = datetime.combine(monday, datetime.min.time(), tzinfo=UTC) + timedelta(hours=2)
        check = paper_classics.classic_delivery_allowed
        monkeypatch.setattr(
            paper_classics,
            "classic_delivery_allowed",
            lambda *args, **kwargs: check(*args, **kwargs, now=now),
        )
        job = JobRun(kind="daily_digest", chat_id="paper_chat", parameters={}, result={})
        session.add(job)
        session.commit()
        selected = allocate_member_recommendations(
            session,
            config,
            job,
            "paper_chat",
            [profile],
            [],
            monday,
            classic_only=True,
        )
        session.commit()
        delivered: list[str] = []

        class Feishu:
            def send_card_to_user(self, open_id: str, card: Any) -> str:
                delivered.append(open_id)
                return "synthetic-feishu-receipt"

        pipeline = PipelineService(
            session, settings=config, feishu_service=Feishu(), llm_service=ReviewLlm()
        )
        items = pipeline._build_digest_items(job.id, "paper_chat", selected.paper_ids)
        assert items and items[0].is_classic
        pipeline._push_digest_direct(job, "paper_chat", items, personalized=False)
        assert delivered == [profile.open_id]
        assert session.scalar(select(MemberRecommendation.status)) == "pushed"
        assert session.scalar(select(PaperClassicSlot.status)) == "sent"


@pytest.mark.parametrize(
    "kind,ownership",
    [
        (kind, ownership)
        for kind in ["code", "training", "model", "dataset", "config", "environment", "project"]
        for ownership in ["official", "third_party"]
    ],
)
def test_observed_resource_types_keep_their_provenance(kind: str, ownership: str) -> None:
    text = "Our implementation and referenced third-party baseline are linked here."
    asset = PaperAsset(
        url="https://example.org/resource",
        kind=kind,
        ownership=ownership,
        purpose="Synthetic annotated resource",
        evidence=EvidenceQuote(locator="PDF 第 1 页", quote=text),
    )
    validate_assets([asset], {"PDF 第 1 页": text}, {asset.url})
    assert asset.ownership == ownership


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "file:///secret",
        "https://localhost/code",
        "https://127.0.0.1/code",
        "https://user:pass@example.org/code",
        "https://example.org/invented",
    ],
)
def test_invented_or_unsafe_resource_is_rejected(url: str) -> None:
    text = "This is the original resource evidence."
    asset = PaperAsset(
        url=url,
        kind="code",
        ownership="unknown",
        purpose="synthetic",
        evidence=EvidenceQuote(locator="page 1", quote=text),
    )
    with pytest.raises(ValueError):
        validate_assets([asset], {"page 1": text}, {"https://example.org/original"})


@pytest.mark.integration
def test_paid_receipts_isolate_topic_and_paper_scopes(aihot_db: Any) -> None:
    from app.db.models import PaidSearchDailyBudget, PaidSearchReceipt, TopicReport
    from app.services.paid_search import PaidSearchBlocked
    from app.services.tencent_search import TencentSearchService

    config = settings(paper_search_tencent_task_calls=2, topic_tencent_daily_calls=20)
    with aihot_db() as session:
        report = TopicReport(
            owner_key="admin:synthetic",
            owner_name="Synthetic",
            topic="scope test",
            instructions="",
            source_types=["web"],
            generation=1,
        )
        session.add(report)
        session.flush()
        job = JobRun(
            id=report.id, kind="paper_discovery", status="running", parameters={}, result={}
        )
        session.add(job)
        session.commit()
        provider = TencentSearchService(session, config)
        now = datetime.now(UTC)
        topic = provider._reserve(
            report.id, 1, "same", "query", "topic", "tencent-standard", 1, now
        )
        session.commit()
        paper = provider._reserve(
            job.id,
            1,
            "same",
            "query",
            "topic",
            "tencent-standard",
            1,
            now,
            scope_kind="paper_discovery",
        )
        session.commit()
        assert topic.id != paper.id
        assert paper.report_id is None and paper.scope_id == job.id
        provider._reserve(
            job.id,
            1,
            "second",
            "query2",
            "topic",
            "tencent-standard",
            1,
            now,
            scope_kind="paper_discovery",
        )
        session.commit()
        with pytest.raises(PaidSearchBlocked):
            provider._reserve(
                job.id,
                1,
                "third",
                "query3",
                "topic",
                "tencent-standard",
                1,
                now,
                scope_kind="paper_discovery",
            )
        assert session.scalar(select(func.count(PaidSearchReceipt.id))) == 3
        assert session.scalar(select(PaidSearchDailyBudget.reserved_credits)) == 3
        from app.api.routes.paper_insights import discovery_status

        status = discovery_status(session)
        assert len(status["paper_search_receipts"]) == 2
        assert {row["scope_kind"] for row in status["paper_search_receipts"]} == {"paper_discovery"}


@pytest.mark.integration
def test_unknown_paid_query_is_not_automatically_reissued(aihot_db: Any) -> None:
    from app.services.paid_search import PaidSearchBlocked

    calls = 0

    def unknown() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise PaidSearchBlocked("unknown")

    with aihot_db() as session:
        with pytest.raises(PaidSearchBlocked):
            cached_query(session, {"provider": "tencent_paper", "query": "same"}, unknown)
        with pytest.raises(PaperWorkPaused):
            cached_query(session, {"provider": "tencent_paper", "query": "same"}, unknown)
        assert calls == 1


class DigestReceiptFeishu:
    def __init__(self) -> None:
        self.attempts: list[str] = []
        self.fail_members: set[str] = set()
        self.fail_group = False

    def send_card_to_user(self, open_id: str, card: Any) -> str:
        self.attempts.append(open_id)
        if open_id in self.fail_members:
            raise RuntimeError("Synthetic DM failure")
        return f"dm-{len(self.attempts)}"

    def send_card(self, chat_id: str, card: Any) -> str:
        if self.fail_group:
            raise RuntimeError("Synthetic group failure")
        return "group-receipt"


def digest_delivery_fixture(
    session: Session, config: Settings, monkeypatch: pytest.MonkeyPatch, members: int = 1
) -> tuple[Paper, list[MemberProfile], JobRun]:
    from app.services import paper_classics

    session.autoflush = False

    monkeypatch.setattr(
        "app.services.rate_limiter.SlidingWindowLimiter.allow", lambda *args, **kwargs: (True, 0)
    )
    paper, first = seed(session, config, monkeypatch)
    chat = session.scalar(select(FeishuChat))
    assert chat is not None
    chat.push_config = {"push_mode": "direct", "night_silence": {"enabled": False}}
    profiles = [first]
    for index in range(1, members):
        profile = MemberProfile(
            open_id=f"delivery_member_{index}",
            name="Synthetic recipient",
            research_direction="synthetic transformers",
            keywords=["transformer"],
            enabled=True,
        )
        session.add(profile)
        session.flush()
        session.add(
            MemberChatSubscription(
                chat_id=chat.chat_id, member_profile_id=profile.id, enabled=True, source="admin"
            )
        )
        session.add(
            PaperMatch(
                paper_id=paper.id,
                member_profile_id=profile.id,
                score=90,
                reason="Synthetic relevance",
                matched_keywords=[],
                match_type="precise",
                combined_evidence=match_evidence(session, profile, config, 90),
            )
        )
        profiles.append(profile)
    if not config.paper_classics_enabled:
        paper.published_at = datetime.now(UTC)
    session.commit()
    assert review(session, paper, config)["status"] == "ready"
    day = datetime.now(UTC).date()
    if config.paper_classics_enabled:
        day += timedelta(days=(-day.weekday()) % 7)
        moment = datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=2)
        original = paper_classics.classic_delivery_allowed

        def at_delivery_time(*args: Any, **kwargs: Any) -> bool:
            kwargs["now"] = moment
            return original(*args, **kwargs)

        monkeypatch.setattr(paper_classics, "classic_delivery_allowed", at_delivery_time)
    job = JobRun(
        kind="daily_digest",
        status="completed",
        chat_id=chat.chat_id,
        digest_date=day,
        parameters={},
        result={},
    )
    session.add(job)
    session.commit()
    allocated = allocate_member_recommendations(
        session, config, job, chat.chat_id, profiles, [paper.id], day
    )
    job.result = {"chats": {chat.chat_id: {"paper_ids": allocated.paper_ids, "personalized": True}}}
    session.commit()
    return paper, profiles, job


@pytest.mark.integration
@pytest.mark.parametrize(
    "match_type,score,personal",
    [("precise", 80, 80), ("follow", 55, 55), ("explore", 50, 30), ("group_popular", 45, 5)],
)
def test_digest_rechecks_typed_score_and_underlying_evidence_consistently(
    aihot_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    match_type: str,
    score: int,
    personal: int,
) -> None:
    from app.services.pipeline import PipelineService

    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        match = session.scalar(select(PaperMatch))
        assert match is not None
        match.score, match.match_type = score, match_type
        match.combined_evidence = match_evidence(session, profiles[0], config, personal)
        session.commit()
        allocated = allocate_member_recommendations(
            session, config, job, "paper_chat", profiles, [paper.id], job.digest_date
        )
        expected = personal >= 65
        assert allocated.covered_members == int(expected)
        session.commit()
        feishu = DigestReceiptFeishu()
        result = PipelineService(
            session,
            settings=config,
            feishu_service=feishu,
            llm_service=ReviewLlm(),
        ).push(job)
        if not expected:
            assert feishu.attempts == []
            assert result["push"]["paper_chat"]["summary_sent"] is False
            assert session.scalar(select(MemberRecommendation.status)) == "skipped"
            assert session.scalar(select(MemberDigestRun.status)) in {"skipped", "no_match"}
            return
        assert feishu.attempts == [profiles[0].open_id]
        assert result["push"]["paper_chat"]["dm_members"] == 1
        assert session.scalar(select(MemberRecommendation.status)) == "pushed"
        assert session.scalar(select(MemberDigestRun.status)) == "pushed"
        assert result["push"]["paper_chat"]["dm_message_ids"][profiles[0].open_id] == ["dm-1"]


@pytest.mark.integration
@pytest.mark.parametrize("direct_entry", [False, True])
def test_digest_empty_refreshed_batches_are_not_reported_as_sent(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direct_entry: bool
) -> None:
    from app.services.pipeline import PipelineService

    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        feishu = DigestReceiptFeishu()
        pipeline = PipelineService(
            session,
            settings=config,
            feishu_service=feishu,
            llm_service=ReviewLlm(),
        )
        items = pipeline._build_digest_items(job.id, "paper_chat", [paper.id], personalized=True)
        profiles[0].enabled = False
        session.commit()
        if direct_entry:
            result = pipeline._push_digest_direct(job, "paper_chat", items, personalized=True)
        else:
            result = pipeline.push(job)["push"]["paper_chat"]
        assert feishu.attempts == []
        assert result["summary_sent"] is False
        assert result.get("dm_members", 0) == 0
        assert session.scalar(select(MemberDigestRun.status)) == "skipped"


@pytest.mark.integration
@pytest.mark.parametrize("disable_first", [False, True])
def test_digest_shared_classic_reservations_are_scoped_to_current_recipient(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disable_first: bool
) -> None:
    from app.services.pipeline import PipelineService

    config = settings(tmp_path, paper_classics_enabled=True)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch, members=2)
        feishu = DigestReceiptFeishu()
        pipeline = PipelineService(
            session,
            settings=config,
            feishu_service=feishu,
            llm_service=ReviewLlm(),
        )
        items = pipeline._build_digest_items(job.id, "paper_chat", [paper.id], personalized=True)
        if disable_first:
            profiles[0].enabled = False
            session.commit()
        result = pipeline._push_digest_direct(job, "paper_chat", items, personalized=True)
        expected = {profile.open_id for profile in profiles if profile.enabled}
        assert set(feishu.attempts) == expected
        assert result["dm_members"] == len(expected)
        states = sorted(session.scalars(select(PaperClassicSlot.status)))
        assert states == (["released", "sent"] if disable_first else ["sent", "sent"])


@pytest.mark.integration
def test_digest_partial_retry_preserves_recipients_and_never_resends_successes(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.pipeline import PipelineService

    config = settings(tmp_path)
    with aihot_db() as session:
        paper, profiles, job = digest_delivery_fixture(session, config, monkeypatch, members=2)
        feishu = DigestReceiptFeishu()
        feishu.fail_members.add(profiles[1].open_id)
        feishu.fail_group = True
        pipeline = PipelineService(
            session,
            settings=config,
            feishu_service=feishu,
            llm_service=ReviewLlm(),
        )
        first = pipeline.push(job)["push"]["paper_chat"]
        assert first["dm_members"] == 1
        assert first["summary_sent"] is True
        from types import SimpleNamespace

        pipeline._limiter = SimpleNamespace(
            allow=lambda *args, **kwargs: (False, 30),
            redis=SimpleNamespace(set=lambda *args, **kwargs: False),
        )
        deferred = pipeline.push(job)["push"]["paper_chat"]
        assert deferred["status"] == "rate_limited"
        assert deferred["message_ids"] == first["message_ids"]
        assert deferred["dm_message_ids"] == first["dm_message_ids"]
        pipeline._limiter = None
        feishu.fail_members.clear()
        feishu.fail_group = False
        second = pipeline.push(job)["push"]["paper_chat"]
        assert second["dm_members"] == 2
        assert len(second["message_ids"]) == 2
        assert feishu.attempts.count(profiles[0].open_id) == 1
        assert feishu.attempts.count(profiles[1].open_id) == 2
        log = session.scalar(select(PushLog))
        assert log is not None and set(log.pushed_to_open_ids) == {p.open_id for p in profiles}
        assert set(session.scalars(select(MemberDigestRun.status))) == {"pushed"}
        before = list(feishu.attempts)
        pipeline.push(job)
        assert feishu.attempts == before


@pytest.mark.integration
def test_digest_topic_merging_keeps_each_members_original_recommendation(
    aihot_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.pipeline import PipelineService

    config = settings(tmp_path)
    with aihot_db() as session:
        first, profiles, job = digest_delivery_fixture(session, config, monkeypatch)
        second = persist_candidate(
            session, candidate(external_id="2001.00002v1", doi="10.1234/second")
        )
        second.published_at = datetime.now(UTC)
        session.add(
            PaperSummary(
                paper_id=second.id,
                summary_zh="Synthetic second summary",
                model=config.openai_model,
                keywords=["synthetic", "transformer"],
            )
        )
        summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == first.id))
        assert summary is not None
        summary.keywords = ["synthetic", "transformer"]
        member = MemberProfile(
            open_id="second_paper_reader",
            research_direction="synthetic transformers",
            keywords=["transformer"],
            enabled=True,
        )
        session.add(member)
        session.flush()
        session.add(
            MemberChatSubscription(
                chat_id="paper_chat", member_profile_id=member.id, enabled=True, source="admin"
            )
        )
        session.add(
            PaperMatch(
                paper_id=second.id,
                member_profile_id=member.id,
                score=90,
                reason="Synthetic second relevance",
                matched_keywords=[],
                match_type="precise",
                combined_evidence=match_evidence(session, member, config, 90),
            )
        )
        session.commit()
        assert review(session, second, config)["status"] == "ready"
        result = allocate_member_recommendations(
            session,
            config,
            job,
            "paper_chat",
            [*profiles, member],
            [first.id, second.id],
            job.digest_date,
        )
        job.result = {
            "chats": {"paper_chat": {"paper_ids": result.paper_ids, "personalized": True}}
        }
        session.commit()
        feishu = DigestReceiptFeishu()
        pushed = PipelineService(
            session,
            settings=config,
            feishu_service=feishu,
            llm_service=ReviewLlm(),
        ).push(job)["push"]["paper_chat"]
        assert set(feishu.attempts) == {profiles[0].open_id, member.open_id}
        assert pushed["dm_members"] == 2
        assert set(session.scalars(select(MemberRecommendation.status))) == {"pushed"}
