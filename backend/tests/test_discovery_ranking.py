from app.schemas.llm import MemberContext
from app.services.discovery_ranking import (
    cluster_member_contexts,
    eligible_member_ids_for_analysis,
    merge_screen_with_lexical,
    parse_paper_screen_scores,
    select_lexical_shortlist,
)
from app.services.sources.base import PaperCandidate


def _context(member_id: int, direction: str, *keywords: str) -> MemberContext:
    return MemberContext(
        member_profile_id=member_id,
        open_id=f"ou_{member_id}",
        research_direction=direction,
        keywords=list(keywords),
    )


def _paper(external_id: str, title: str) -> PaperCandidate:
    return PaperCandidate(
        source="arxiv",
        external_id=external_id,
        title=title,
        abstract=title,
        authors=[],
        url=f"https://arxiv.org/abs/{external_id}",
    )


def test_cluster_merges_shared_tokens_then_caps() -> None:
    members = [
        _context(1, "Event Camera Reconstruction", "Event Camera"),
        _context(2, "event-based detection", "event-based"),
        _context(3, "medical imaging", "CT"),
        _context(4, "quantum optics", "photonics"),
        _context(5, "protein folding", "alphafold"),
    ]
    clusters = cluster_member_contexts(members, max_clusters=3)
    assert len(clusters) == 3
    event_ids = {
        member.member_profile_id
        for cluster in clusters
        for member in cluster.members
        if member.member_profile_id in {1, 2}
    }
    assert event_ids == {1, 2}


def test_lexical_shortlist_keeps_minority_and_caps() -> None:
    papers = [
        _paper("m1", "Medical multimodal LLM"),
        _paper("m2", "CT report generation"),
        _paper("m3", "Clinical VLM"),
        _paper("e1", "Event camera 3D reconstruction"),
        _paper("u1", "Unrelated stock trading"),
    ]
    members = [
        _context(7, "medical imaging", "medical", "CT"),
        _context(16, "Event Camera Reconstruction", "Event Camera"),
    ]
    shortlist, scores, zero_hit = select_lexical_shortlist(
        papers, members, min_per_member=1, limit=3
    )
    ids = {paper.external_id for paper in shortlist}
    assert "e1" in ids
    assert len(shortlist) == 3
    assert not zero_hit
    assert scores["e1"][16] > 0


def test_zero_hit_member_is_reported() -> None:
    papers = [_paper("m1", "Medical multimodal LLM")]
    members = [
        _context(7, "medical imaging", "medical"),
        _context(16, "UniqueQuarkPlasmaXYZ", "UniqueQuarkPlasmaXYZ"),
    ]
    _shortlist, _scores, zero_hit = select_lexical_shortlist(
        papers, members, min_per_member=2, limit=8
    )
    assert zero_hit == [16]


def test_llm_scores_override_lexical_gaps() -> None:
    merged = merge_screen_with_lexical(
        {"p1": {1: 90}},
        {"p1": {1: 20, 2: 55}, "p2": {2: 40}},
    )
    assert merged["p1"][1] == 90
    assert merged["p1"][2] == 55
    assert merged["p2"][2] == 40


def test_eligible_members_prefer_screen_floor() -> None:
    chosen = eligible_member_ids_for_analysis(
        [1, 2, 3, 4],
        {1: 90, 2: 41, 3: 10, 4: 80},
        floor=40,
        max_members=3,
    )
    assert chosen == [1, 4, 2]


def test_eligible_members_fall_back_to_positive_lexical() -> None:
    chosen = eligible_member_ids_for_analysis(
        [1, 2, 3],
        {1: 10, 2: 0, 3: 8},
        floor=40,
        max_members=8,
    )
    assert chosen == [1, 3]


def test_parse_paper_screen_scores_accepts_string_keys() -> None:
    scores = parse_paper_screen_scores({"12": {"7": 88, "16": 12}}, 12)
    assert scores == {7: 88, 16: 12}
