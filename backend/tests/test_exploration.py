from datetime import UTC, datetime

from app.db.models import MemberProfile, Paper, PaperMatch
from app.services.exploration import (
    EXPLORE_MIN_SCORE,
    explore_ratio_for,
    find_explore_signals,
    is_sparse,
    partition_matches,
    select_with_explore_slots,
)


def _profile(**kwargs) -> MemberProfile:
    data = {
        "primary_chat_id": "chat",
        "open_id": "user",
        "research_direction": "medical image segmentation",
        "keywords": ["segmentation", "MRI"],
        "negative_keywords": [],
        "profile_data": {},
        "explore_config": {},
    }
    data.update(kwargs)
    return MemberProfile(**data)


def _paper(**kwargs) -> Paper:
    data = {
        "source": "arxiv",
        "external_id": "1",
        "title": "Deep Learning for MRI Segmentation",
        "abstract": "We propose a method for organ segmentation in MRI scans.",
        "authors": [],
        "url": "https://example.com",
        "pdf_url": None,
        "categories": ["cs.CV", "eess.IV"],
        "published_at": datetime.now(UTC),
        "raw": {},
    }
    data.update(kwargs)
    return Paper(**data)


def _match(
    paper_id: int,
    score: int,
    *,
    match_type: str = "precise",
    member_profile_id: int = 1,
) -> PaperMatch:
    return PaperMatch(
        paper_id=paper_id,
        member_profile_id=member_profile_id,
        score=score,
        reason="test",
        matched_keywords=[],
        match_type=match_type,
    )


def test_is_sparse_when_direction_missing() -> None:
    assert is_sparse(_profile(research_direction=""))
    assert is_sparse(_profile(research_direction="AI"))
    assert not is_sparse(_profile(research_direction="medical imaging"))


def test_explore_ratio_sparse_and_config() -> None:
    assert explore_ratio_for(_profile(research_direction="")) == 0.0
    assert explore_ratio_for(_profile(explore_config={"ratio": 0.2})) == 0.0
    assert explore_ratio_for(_profile(explore_config={})) == 0.0


def test_explore_signals_from_title_keyword() -> None:
    paper = _paper(
        title="Deep Learning for MRI Segmentation",
        abstract="We propose a method for organ analysis.",
        categories=["cs.CV"],
    )
    profile = _profile(keywords=["segmentation"], research_direction="vision")
    signals = find_explore_signals(paper, profile)
    assert any("segmentation" in s.casefold() for s in signals)


def test_explore_ignores_generic_english_tokens() -> None:
    """Broken space-split keywords must not match unrelated medical papers."""
    paper = _paper(
        title="Inferior alveolar nerve dissection during SSRO reconstruction",
        abstract="Surgical reconstruction of the mandible with imaging guidance.",
        categories=["q-bio.QM"],
    )
    profile = _profile(
        research_direction="Event Camera 3D/4D Reconstruction",
        keywords=["Event", "Camera", "3D/4D", "Reconstruction"],
    )
    assert find_explore_signals(paper, profile) == []


def test_explore_matches_specific_event_camera_phrase() -> None:
    paper = _paper(
        title="Event Camera based 3D Reconstruction for High-Speed Scenes",
        abstract="We use an event camera for neuromorphic 3D reconstruction.",
        categories=["cs.CV"],
    )
    profile = _profile(
        research_direction="Event Camera 3D/4D Reconstruction",
        keywords=["Event Camera", "event-based vision"],
    )
    signals = find_explore_signals(paper, profile)
    assert any("event camera" in s.casefold() for s in signals)


def test_explore_blocked_by_negative_keyword() -> None:
    paper = _paper(
        external_id="2",
        title="Blockchain for MRI Segmentation",
        abstract="ledger and segmentation",
        categories=["cs.CR"],
    )
    profile = _profile(
        keywords=["segmentation"],
        negative_keywords=["blockchain"],
    )
    assert find_explore_signals(paper, profile) == []


def test_high_relevance_selection_uses_all_slots_for_qualified_papers() -> None:
    precise = [_match(1, 90), _match(2, 80), _match(3, 70)]
    explore = [_match(10, 50, match_type="explore"), _match(11, 45, match_type="explore")]
    selected = select_with_explore_slots(precise, explore, limit=3, is_sparse_profile=False)
    paper_ids = [m.paper_id for m in selected]
    assert len(selected) == 3
    assert paper_ids == [1, 2, 3]


def test_sparse_profile_does_not_receive_low_relevance_fillers() -> None:
    precise = [_match(1, 90)]
    explore = [
        _match(10, 50, match_type="explore"),
        _match(11, 48, match_type="explore"),
        _match(12, 46, match_type="explore"),
    ]
    selected = select_with_explore_slots(precise, explore, limit=3, is_sparse_profile=True)
    explore_ids = {m.paper_id for m in selected if m.match_type == "explore"}
    assert 1 in {m.paper_id for m in selected}
    assert len(explore_ids) == 0


def test_explore_below_threshold_excluded_from_partition() -> None:
    matches = [
        _match(1, 90, match_type="precise"),
        _match(2, 50, match_type="explore"),
        _match(3, 30, match_type="explore"),
    ]
    precise, explore = partition_matches(matches, precise_threshold=65)
    assert [m.paper_id for m in precise] == [1]
    assert explore == []
    assert all(m.score >= EXPLORE_MIN_SCORE for m in explore)


def test_insufficient_candidates_result_in_fewer_recommendations() -> None:
    precise = [_match(1, 70)]
    explore = [_match(10, 50, match_type="explore"), _match(11, 45, match_type="group_popular")]
    selected = select_with_explore_slots(precise, explore, limit=3, is_sparse_profile=False)
    assert [m.paper_id for m in selected] == [1]
