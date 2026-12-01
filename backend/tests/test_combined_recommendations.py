from types import SimpleNamespace

import pytest

from app.schemas.llm import DirectionHit, LabDirectionContext, MatchAssessment, MemberContext
from app.services.combined_recommendations import combine, fingerprint, priority


def context() -> MemberContext:
    return MemberContext(
        member_profile_id=1,
        open_id="synthetic-member",
        research_direction="robotics",
        keywords=["robotics"],
        lab_directions=[
            LabDirectionContext(
                direction_id=7,
                version_id=3,
                version_no=1,
                name="材料",
                overview="材料科学",
                membership_revision=1,
                source_hash="hash",
            )
        ],
    )


@pytest.mark.parametrize(
    "personal,lab,expected,kind",
    [(90, 10, 90, "personal"), (10, 90, 90, "lab"), (85, 90, 90, "joint"), (40, 40, 40, "none")],
)
def test_or_eligibility_and_joint_class(personal: int, lab: int, expected: int, kind: str) -> None:
    assessment = MatchAssessment(
        member_profile_id=1,
        score=max(personal, lab),
        personal_score=personal,
        personal_reason="个人机器人兴趣",
        reason="模型总评",
        lab_direction_hits=[
            DirectionHit(direction_id=7, direction_version_id=3, score=lab, reason="符合材料方向")
        ],
    )
    score, reason, evidence = combine(context(), assessment, "robotic materials", 80)
    assert score == expected
    assert evidence["match_class"] == kind
    if kind == "joint":
        assert "均相关" in reason
    if kind == "lab":
        assert "已加入方向" in reason


def test_local_exclusion_does_not_cancel_personal_or_other_direction() -> None:
    c = context()
    c.lab_directions[0].excluded_topics = ["finance"]
    c.lab_directions.append(
        LabDirectionContext(
            direction_id=8,
            version_id=5,
            version_no=1,
            name="金融",
            membership_revision=1,
            source_hash="b",
        )
    )
    a = MatchAssessment(
        member_profile_id=1,
        score=95,
        personal_score=90,
        reason="independent",
        lab_direction_hits=[
            DirectionHit(direction_id=7, direction_version_id=3, score=99),
            DirectionHit(direction_id=8, direction_version_id=5, score=95),
        ],
    )
    score, _, evidence = combine(c, a, "finance", 80)
    assert score == 95
    assert [h["direction_id"] for h in evidence["lab_hits"]] == [8]
    assert evidence["match_class"] == "joint"


def test_unknown_direction_and_wrong_version_cannot_raise_score() -> None:
    a = MatchAssessment(
        member_profile_id=1,
        score=99,
        personal_score=10,
        reason="x",
        lab_direction_hits=[
            DirectionHit(direction_id=7, direction_version_id=99, score=99),
            DirectionHit(direction_id=888, direction_version_id=3, score=99),
        ],
    )
    score, _, ev = combine(context(), a, "materials", 80)
    assert score == 10 and ev["lab_hits"] == []


def test_joined_direction_count_never_sums_scores() -> None:
    c = context()
    c.lab_directions.append(c.lab_directions[0].model_copy(update={"direction_id": 8}))
    a = MatchAssessment(
        member_profile_id=1,
        score=100,
        personal_score=20,
        reason="x",
        lab_direction_hits=[
            DirectionHit(direction_id=i, direction_version_id=3, score=50) for i in (7, 8)
        ],
    )
    score, _, ev = combine(c, a, "materials", 80)
    assert score == 50 and ev["match_class"] == "none"


def test_personal_fingerprint_is_independent_from_membership() -> None:
    c = context()
    before = fingerprint(c)
    personal = fingerprint(c, personal=True)
    c.lab_directions = []
    assert fingerprint(c) != before
    assert fingerprint(c, personal=True) == personal
    assert priority(SimpleNamespace(combined_evidence={"match_class": "joint"})) == 1
    assert priority(SimpleNamespace(combined_evidence={})) == 0


def test_generated_profile_requires_known_sources_per_item():
    from app.services.lab_memberships import grounded_payload

    result = grounded_payload(
        {
            "overview": "来自方向资料",
            "keywords": ["事件相机", "无效术语"],
            "field_sources": {
                "overview": [7],
                "keywords:事件相机": [7],
                "keywords:无效术语": [999],
            },
        },
        [{"id": 7}],
        "视觉",
        "视觉方向",
    )
    assert result["keywords"] == ["事件相机"]
    assert result["_field_sources"]["keywords:事件相机"] == [7]
