from datetime import UTC, datetime
from typing import cast
from unittest.mock import Mock

from app.core.config import Settings
from app.db.models import Paper
from app.schemas.llm import MemberContext
from app.services.arxiv_service import ArxivPaper
from app.services.llm_service import PaperScreeningOutcome
from app.services.pipeline import PipelineService
from app.services.sources.base import PaperCandidate, PaperSource


class FakeSearch:
    def search(
        self,
        terms: list[str],
        max_results: int,
        *,
        lookback_days: int | None = None,
    ) -> list[ArxivPaper]:
        return []


class FakeRss:
    def fetch(self, categories: list[str], max_results: int) -> list[ArxivPaper]:
        return [
            ArxivPaper(
                external_id="2607.00001",
                title="Multimodal medical imaging",
                abstract="A multimodal medical imaging method.",
                authors=["Researcher"],
                url="https://arxiv.org/abs/2607.00001",
                pdf_url="https://arxiv.org/pdf/2607.00001.pdf",
                categories=["cs.CV"],
                published_at=datetime.now(UTC),
                raw={"doi": "10.1000/shared"},
            )
        ]


class FakeLlm:
    def select_arxiv_categories(self, members: list[MemberContext]) -> list[str]:
        return ["cs.CV"]

    def screen_papers(
        self,
        papers: list[PaperCandidate],
        members: list[MemberContext],
        on_batch_complete=None,
    ) -> PaperScreeningOutcome:
        if on_batch_complete:
            on_batch_complete(1, 1)
        return PaperScreeningOutcome(
            ranked=[(paper, 90 - index, "ok") for index, paper in enumerate(papers)],
            errors=[],
        )


class FakeExtraSource(PaperSource):
    source_type = "semantic_scholar"

    def __init__(self, papers: list[PaperCandidate], error: Exception | None = None) -> None:
        self.papers = papers
        self.error = error
        self.calls = 0

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        self.calls += 1
        if self.error:
            raise self.error
        return self.papers[:max_results]

    def search(self, query: str, max_results: int = 10) -> list[PaperCandidate]:
        return []

    def enrich(self, paper: PaperCandidate) -> PaperCandidate:
        paper.raw["citation_count"] = 7
        return paper


class FakePubMed(PaperSource):
    source_type = "pubmed"

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        return []

    def search(self, query: str, max_results: int = 10) -> list[PaperCandidate]:
        return []


def make_service() -> PipelineService:
    pipeline = PipelineService(
        cast(Mock, Mock()),
        settings=Settings(_env_file=None, openai_model="fake"),
        arxiv_service=cast(object, FakeSearch()),  # type: ignore[arg-type]
        arxiv_rss_service=cast(object, FakeRss()),  # type: ignore[arg-type]
        llm_service=cast(object, FakeLlm()),  # type: ignore[arg-type]
    )
    # Avoid real PubMed HTTP when medical profiles enable the source.
    pipeline._sources["pubmed"] = FakePubMed()
    return pipeline


def medical_contexts() -> list[MemberContext]:
    return [
        MemberContext(
            member_profile_id=1,
            open_id="ou_test",
            research_direction="医学影像",
            keywords=["multimodal"],
        )
    ]


def non_medical_contexts() -> list[MemberContext]:
    return [
        MemberContext(
            member_profile_id=1,
            open_id="ou_test",
            research_direction="图神经网络",
            keywords=["GNN"],
        )
    ]


def test_medical_profile_enables_pubmed() -> None:
    service = make_service()
    service._sources = {"semantic_scholar": FakeExtraSource([])}
    enabled = service._resolve_extra_sources(medical_contexts())
    assert "semantic_scholar" in enabled
    assert "pubmed" in enabled
    assert "pubmed" in service._sources


def test_non_medical_profile_skips_pubmed() -> None:
    service = make_service()
    service._sources = {"semantic_scholar": FakeExtraSource([])}
    enabled = service._resolve_extra_sources(non_medical_contexts())
    assert enabled == ["semantic_scholar"]
    assert "pubmed" not in service._sources


def test_mixed_group_pubmed_only_for_medical_contexts() -> None:
    """PubMed must not be enabled when resolving extras for non-medical members alone."""
    service = make_service()
    service._sources = {"semantic_scholar": FakeExtraSource([])}
    mixed = medical_contexts() + non_medical_contexts()
    assert "pubmed" in service._resolve_extra_sources(mixed)
    assert "pubmed" not in service._resolve_extra_sources(non_medical_contexts())
    medical_only = [c for c in mixed if "医学" in c.research_direction]
    assert "pubmed" in service._resolve_extra_sources(medical_only)


def test_direction_config_can_disable_pubmed() -> None:
    service = make_service()
    service._sources = {"semantic_scholar": FakeExtraSource([])}
    enabled = service._resolve_extra_sources(
        medical_contexts(),
        direction_config={"sources": {"pubmed": False}},
    )
    assert "pubmed" not in enabled
    assert "semantic_scholar" in enabled


def test_direction_config_can_force_pubmed() -> None:
    service = make_service()
    service._sources = {"semantic_scholar": FakeExtraSource([])}
    enabled = service._resolve_extra_sources(
        non_medical_contexts(),
        direction_config={"sources": {"pubmed": True}},
    )
    assert "pubmed" in enabled


def test_multi_source_discovery_dedupes_shared_doi() -> None:
    service = make_service()
    semantic = FakeExtraSource(
        [
            PaperCandidate(
                source="semantic_scholar",
                external_id="ss-shared",
                title="Multimodal medical imaging",
                authors=["Other"],
                abstract="duplicate doi paper",
                url="https://www.semanticscholar.org/paper/ss-shared",
                doi="10.1000/shared",
            ),
            PaperCandidate(
                source="semantic_scholar",
                external_id="ss-only",
                title="Unique semantic paper",
                authors=["Other"],
                abstract="unique",
                url="https://www.semanticscholar.org/paper/ss-only",
                doi="10.1000/unique",
            ),
        ]
    )
    service._sources = {
        "semantic_scholar": semantic,
        "pubmed": FakePubMed(),
    }
    result = service._discover_candidates("feishu_digest", medical_contexts(), None, 10)
    ids = {(item.source, item.external_id) for item in result.candidates}
    assert ("arxiv", "2607.00001") in ids
    assert ("semantic_scholar", "ss-shared") not in ids
    assert ("semantic_scholar", "ss-only") in ids
    assert result.source == "multi_source"
    assert semantic.calls == 1


def test_extra_source_failure_does_not_break_arxiv() -> None:
    service = make_service()
    service._sources = {
        "semantic_scholar": FakeExtraSource([], error=RuntimeError("rate limited")),
    }
    result = service._discover_candidates("feishu_digest", non_medical_contexts(), None, 10)
    assert len(result.candidates) == 1
    assert result.candidates[0].source == "arxiv"
    # Semantic Scholar is attempted (and fails); discovery still returns arXiv RSS hits.
    assert result.source in {"arxiv_rss", "multi_source"}


def test_persist_paper_writes_source_and_doi() -> None:
    stored: dict[str, object] = {}

    class FakeSession:
        def scalar(self, statement):  # type: ignore[no-untyped-def]
            stored["statement"] = statement
            return 42

        def get(self, model, paper_id):  # type: ignore[no-untyped-def]
            assert model is Paper
            assert paper_id == 42
            return Paper(
                id=42,
                source="semantic_scholar",
                external_id="ss1",
                title="Title",
                abstract="Abstract",
                authors=["A"],
                url="https://example.com",
                pdf_url=None,
                doi="10.1000/ss",
                categories=[],
                published_at=datetime.now(UTC),
                raw={},
            )

    service = PipelineService(
        cast(object, FakeSession()),  # type: ignore[arg-type]
        settings=Settings(_env_file=None, openai_model="fake"),
        arxiv_service=cast(object, FakeSearch()),  # type: ignore[arg-type]
        arxiv_rss_service=cast(object, FakeRss()),  # type: ignore[arg-type]
        llm_service=cast(object, FakeLlm()),  # type: ignore[arg-type]
    )
    service._sources = {}
    candidate = PaperCandidate(
        source="semantic_scholar",
        external_id="ss1",
        title="Title",
        authors=["A"],
        abstract="Abstract",
        url="https://example.com",
        doi="10.1000/ss",
        published_at=datetime.now(UTC),
    )
    record = service._persist_paper(candidate)
    assert record.source == "semantic_scholar"
    assert record.doi == "10.1000/ss"
    assert "statement" in stored
