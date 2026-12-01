from datetime import UTC, datetime

from app.db.models import MemberProfile
from app.services.pipeline import is_excluded, personalized_profiles_for_job
from app.services.sources.base import PaperCandidate


def test_negative_keyword_excludes_paper() -> None:
    profile = MemberProfile(
        primary_chat_id="chat",
        open_id="user",
        negative_keywords=["blockchain"],
        profile_data={},
    )
    paper = PaperCandidate(
        source="arxiv",
        external_id="1",
        title="Blockchain for everything",
        abstract="An unrelated paper",
        authors=[],
        url="https://example.com",
        pdf_url=None,
        categories=[],
        published_at=datetime.now(UTC),
        raw={},
    )

    assert is_excluded(paper, profile)


def test_inferred_negative_topic_excludes_paper() -> None:
    profile = MemberProfile(
        primary_chat_id="chat",
        open_id="user",
        negative_keywords=[],
        profile_data={
            "explicit": {"directions": [], "negative_topics": []},
            "inferred": {
                "directions": [],
                "negative_topics": [{"name": "blockchain", "weight": 0.5}],
            },
            "temporary": {"directions": []},
        },
    )
    paper = PaperCandidate(
        source="arxiv",
        external_id="2",
        title="Blockchain for everything",
        abstract="ledger",
        authors=[],
        url="https://example.com",
        pdf_url=None,
        categories=[],
        published_at=datetime.now(UTC),
        raw={},
    )
    assert is_excluded(paper, profile)


def test_personalized_member_job_only_keeps_its_target_profile() -> None:
    first = MemberProfile(id=1, primary_chat_id="chat", open_id="first")
    second = MemberProfile(id=2, primary_chat_id="chat", open_id="second")

    assert personalized_profiles_for_job([first, second], {"member_profile_id": 2}) == [second]
    assert personalized_profiles_for_job([first, second], {}) == [first, second]
