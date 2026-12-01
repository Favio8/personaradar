from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    FeishuChat,
    MemberChatSubscription,
    MemberDigestRun,
    MemberProfile,
    MemberRecommendation,
    PushLog,
)
from app.db.session import engine
from app.schemas.llm import MatchAssessment, PaperAnalysis
from app.services.arxiv_service import ArxivPaper
from app.services.jobs import create_job
from app.services.llm_service import PaperScreeningOutcome
from app.services.pipeline import PipelineService
from app.services.sources.base import PaperCandidate


class FakeArxivService:
    def search(
        self,
        terms: list[str],
        max_results: int,
        *,
        lookback_days: int | None = None,
    ) -> list[ArxivPaper]:
        return [
            ArxivPaper(
                external_id="9999.00001",
                title="Multimodal learning for medical images",
                abstract="A multimodal method for robust medical image analysis.",
                authors=["Researcher"],
                url="https://arxiv.org/abs/9999.00001",
                pdf_url="https://arxiv.org/pdf/9999.00001",
                categories=["cs.CV"],
                published_at=datetime.now(UTC),
                raw={},
            )
        ][:max_results]


class FakeArxivRssService:
    def fetch(self, categories: list[str], max_results: int) -> list[ArxivPaper]:
        return FakeArxivService().search(categories, max_results)


class FakeLlmService:
    def model_in_use(self) -> str:
        return "fake-model"

    def generate_search_terms(self, members: list[object]) -> list[str]:
        return ["multimodal medical imaging"]

    def select_arxiv_categories(self, members: list[object]) -> list[str]:
        return ["cs.CV", "eess.IV"]

    def screen_papers(
        self,
        papers: list[PaperCandidate],
        members: list[object],
        on_batch_complete: Callable[[int, int], None] | None = None,
    ) -> PaperScreeningOutcome:
        if on_batch_complete:
            on_batch_complete(1, 1)
        return PaperScreeningOutcome(
            ranked=[(paper, 90, "relevant") for paper in papers],
            errors=[],
        )

    def analyze_paper(self, paper: PaperCandidate, members: list[object]) -> PaperAnalysis:
        return PaperAnalysis(
            summary_zh="提出一种多模态医学影像分析方法。",
            contributions=["融合多种医学影像模态"],
            method="多模态学习",
            limitations="仅依据摘要无法确认完整局限。",
            keywords=["multimodal", "medical imaging"],
            matches=[
                MatchAssessment(
                    member_profile_id=member.member_profile_id,  # type: ignore[attr-defined]
                    score=90,
                    reason="与多模态医学影像方向高度相关",
                    matched_keywords=["multimodal", "medical imaging"],
                )
                for member in members
            ],
        )


class FakeFeishuService:
    def __init__(self) -> None:
        self.cards: list[dict[str, object]] = []
        self.dm_cards: list[tuple[str, dict[str, object]]] = []

    def send_card(self, chat_id: str, card: dict[str, object]) -> str:
        self.cards.append(card)
        return "om_test_message"

    def send_card_to_user(self, open_id: str, card: dict[str, object]) -> str:
        self.dm_cards.append((open_id, card))
        return f"om_dm_{len(self.dm_cards)}"


@pytest.mark.integration
def test_pipeline_persists_pushes_and_deduplicates() -> None:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        session.add(
            FeishuChat(
                chat_id="oc_integration",
                direction_config={"sources": {"pubmed": False, "semantic_scholar": False}},
                push_config={"night_silence": {"enabled": False}, "min_interval_minutes": 0},
            )
        )
        session.flush()
        session.add(
            MemberProfile(
                primary_chat_id="oc_integration",
                open_id="ou_integration",
                research_direction="多模态医学影像",
                keywords=["multimodal medical imaging"],
            )
        )
        session.add(
            MemberProfile(
                primary_chat_id="oc_integration",
                open_id="ou_integration_2",
                research_direction="医学图像分割",
                keywords=["medical image segmentation"],
            )
        )
        session.flush()
        session.add_all(
            [
                MemberChatSubscription(
                    chat_id="oc_integration", member_profile_id=profile.id
                )
                for profile in session.query(MemberProfile)
                .filter_by(primary_chat_id="oc_integration")
                .all()
            ]
        )
        session.flush()
        job = create_job(session, "integration", "oc_integration")
        session.commit()

        fake_feishu = FakeFeishuService()
        settings = Settings(_env_file=None, openai_model="fake-model")
        service = PipelineService(
            session,
            settings=settings,
            arxiv_service=FakeArxivService(),  # type: ignore[arg-type]
            arxiv_rss_service=FakeArxivRssService(),  # type: ignore[arg-type]
            llm_service=FakeLlmService(),  # type: ignore[arg-type]
            feishu_service=fake_feishu,  # type: ignore[arg-type]
        )
        service._sources = {}
        prepared = service.prepare(job)
        first_push = service.push(job, prepared)
        second_push = service.push(job, prepared)

        assert prepared["prepared"] == 1
        assert prepared["eligible_members"] == 2
        assert prepared["covered_members"] == 2
        assert first_push["push"]["oc_integration"]["count"] == 1  # type: ignore[index]
        assert second_push["push"]["oc_integration"]["count"] == 0  # type: ignore[index]
        assert len(fake_feishu.cards) == 1
        assert session.query(MemberDigestRun).filter_by(job_id=job.id).count() == 2
        assert session.query(MemberRecommendation).filter_by(job_id=job.id).count() == 2
        assert (
            session.query(PushLog).filter_by(chat_id="oc_integration", status="success").count()
            == 1
        )
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.mark.integration
def test_pipeline_direct_mode_sends_private_messages() -> None:
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        session.add(
            FeishuChat(
                chat_id="oc_direct",
                direction_config={"sources": {"pubmed": False, "semantic_scholar": False}},
                push_config={
                    "push_mode": "direct",
                    "night_silence": {"enabled": False},
                    "min_interval_minutes": 0,
                },
            )
        )
        session.flush()
        session.add(
            MemberProfile(
                primary_chat_id="oc_direct",
                open_id="ou_direct",
                research_direction="多模态医学影像",
                keywords=["multimodal medical imaging"],
            )
        )
        session.add(
            MemberProfile(
                primary_chat_id="oc_direct",
                open_id="ou_direct_2",
                research_direction="医学图像分割",
                keywords=["medical image segmentation"],
            )
        )
        session.flush()
        session.add_all(
            [
                MemberChatSubscription(chat_id="oc_direct", member_profile_id=profile.id)
                for profile in session.query(MemberProfile)
                .filter_by(primary_chat_id="oc_direct")
                .all()
            ]
        )
        session.flush()
        job = create_job(session, "integration", "oc_direct")
        session.commit()

        fake_feishu = FakeFeishuService()
        settings = Settings(_env_file=None, openai_model="fake-model")
        service = PipelineService(
            session,
            settings=settings,
            arxiv_service=FakeArxivService(),  # type: ignore[arg-type]
            arxiv_rss_service=FakeArxivRssService(),  # type: ignore[arg-type]
            llm_service=FakeLlmService(),  # type: ignore[arg-type]
            feishu_service=fake_feishu,  # type: ignore[arg-type]
        )
        service._sources = {}
        prepared = service.prepare(job)
        pushed = service.push(job, prepared)

        entry = pushed["push"]["oc_direct"]  # type: ignore[index]
        assert entry["mode"] == "direct"  # type: ignore[index]
        assert entry["count"] == 1  # type: ignore[index]
        assert {open_id for open_id, _ in fake_feishu.dm_cards} == {"ou_direct", "ou_direct_2"}
        assert not fake_feishu.cards  # no group card in direct mode
        for _, card in fake_feishu.dm_cards:
            assert "<at" not in str(card)
        log = session.query(PushLog).filter_by(chat_id="oc_direct", status="success").one()
        assert set(log.pushed_to_open_ids) == {"ou_direct", "ou_direct_2"}
        recommendations = session.query(MemberRecommendation).filter_by(job_id=job.id).all()
        assert recommendations
        assert all(rec.status == "pushed" for rec in recommendations)
    finally:
        session.close()
        transaction.rollback()
        connection.close()
