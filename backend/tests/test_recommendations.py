from app.db.models import PaperMatch
from app.services.recommendations import select_member_matches


def match(paper_id: int, score: int, match_type: str = "precise") -> PaperMatch:
    return PaperMatch(
        paper_id=paper_id,
        member_profile_id=1,
        score=score,
        reason="相关",
        matched_keywords=[],
        match_type=match_type,
    )


def test_member_selection_uses_top_three_and_skips_pushed_papers() -> None:
    selected = select_member_matches(
        [match(1, 90), match(2, 75), match(3, 88), match(4, 70), match(5, 95)],
        {5},
        3,
    )

    assert [(item.paper_id, item.score) for item in selected] == [
        (1, 90),
        (3, 88),
        (2, 75),
    ]


def test_member_selection_returns_fewer_when_candidates_are_insufficient() -> None:
    selected = select_member_matches([match(1, 82)], set(), 3)

    assert [item.paper_id for item in selected] == [1]
