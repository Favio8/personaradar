"""Unit tests for direction context conversion and recall budgets."""

from __future__ import annotations

from app.schemas.llm import DirectionContext, MatchAssessment, MemberContext
from app.services.pipeline import context_text, terms_from_context


def _context() -> MemberContext:
    return MemberContext(
        member_profile_id=1,
        open_id="ou_student",
        research_direction="",
        keywords=["event camera"],
        directions=[
            DirectionContext(
                direction_id=11,
                version_id=21,
                version_no=2,
                relation_type="primary",
                name="事件相机目标检测",
                keywords=["事件相机", "event camera", "低功耗"],
                matching_summary="边缘端低功耗目标检测",
                boundaries="不包含自动驾驶规划",
            ),
            DirectionContext(
                direction_id=12,
                version_id=22,
                version_no=1,
                relation_type="focus",
                name="神经形态视觉",
                keywords=["neuromorphic", "spiking"],
            ),
        ],
    )


def test_context_text_includes_structured_directions() -> None:
    text = context_text(_context())
    assert "事件相机目标检测" in text
    assert "neuromorphic" in text
    assert "不包含自动驾驶规划" in text


def test_recall_terms_are_budgeted_per_direction() -> None:
    terms = terms_from_context(_context())
    assert "事件相机目标检测" in terms
    assert "神经形态视觉" in terms
    assert len(terms) <= 6
    assert len({term.casefold() for term in terms}) == len(terms)


def test_match_assessment_accepts_direction_hits() -> None:
    assessment = MatchAssessment.model_validate(
        {
            "member_profile_id": 1,
            "score": 82,
            "reason": "与事件相机方向相关",
            "matched_keywords": ["event camera"],
            "direction_hits": [
                {
                    "direction_id": 11,
                    "direction_version_id": 21,
                    "score": 82,
                    "reason": "使用事件相机做边缘检测",
                    "hit_concepts": ["event camera", "edge"],
                }
            ],
        }
    )
    assert assessment.direction_hits[0].direction_id == 11
    assert assessment.direction_hits[0].score == 82


def test_direction_context_defaults_are_safe() -> None:
    direction = DirectionContext.model_validate(
        {"direction_id": 1, "version_id": 2, "version_no": 1}
    )
    assert direction.name == ""
    assert direction.excluded_topics == []
