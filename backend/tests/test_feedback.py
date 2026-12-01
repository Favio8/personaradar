from app.db.models import MemberProfile, Paper, PaperSummary
from app.services.feedback import (
    PROFILE_LEARNING_ACTIONS,
    resolve_member_for_feedback,
    topics_for_paper,
)


def test_topics_for_paper_merges_categories_and_keywords() -> None:
    class FakeSession:
        def __init__(self, summary: PaperSummary | None) -> None:
            self.summary = summary

        def scalar(self, statement):  # type: ignore[no-untyped-def]
            return self.summary

    paper = Paper(
        id=1,
        source="arxiv",
        external_id="1",
        title="t",
        abstract="a",
        authors=[],
        url="https://example.com",
        categories=["cs.CV", "cs.LG"],
        raw={},
    )
    summary = PaperSummary(
        paper_id=1,
        summary_zh="摘要",
        contributions=[],
        method="",
        limitations="",
        keywords=["医学影像", "cs.CV"],
        model="fake",
    )
    topics = topics_for_paper(FakeSession(summary), paper)  # type: ignore[arg-type]
    assert topics == ["cs.CV", "cs.LG", "医学影像"]


def test_resolve_member_prefers_recommendation_match() -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.calls = 0
            self.member = MemberProfile(id=9, primary_chat_id="c", open_id="ou_x", enabled=True)

        def scalar(self, statement):  # type: ignore[no-untyped-def]
            self.calls += 1
            if self.calls == 1:
                return self.member
            return None

    session = FakeSession()
    member = resolve_member_for_feedback(session, "ou_x", 3)  # type: ignore[arg-type]
    assert member is not None
    assert member.id == 9


def test_profile_learning_actions() -> None:
    assert "interested" in PROFILE_LEARNING_ACTIONS
    assert "deep_dive" in PROFILE_LEARNING_ACTIONS
    assert "not_relevant" in PROFILE_LEARNING_ACTIONS
    assert "read_later" not in PROFILE_LEARNING_ACTIONS
