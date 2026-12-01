from app.db.models import Paper
from app.services.follow_service import (
    FollowKeys,
    apply_follow_boost,
    extract_venue_key,
    normalize_author,
    normalize_venue,
)


def test_author_normalization_handles_order_case_and_punctuation() -> None:
    assert normalize_author("Wei Li") == normalize_author("Li, Wei")
    assert normalize_author("JANE  DOE") == normalize_author("Doe, Jane")
    assert normalize_author("José  Ángel") == normalize_author("Ángel José")


def test_venue_normalization_handles_aliases_and_years() -> None:
    assert normalize_venue("NeurIPS 2025") == "neurips"
    assert normalize_venue("NIPS") == "neurips"
    assert normalize_venue("Advances in Neural Information Processing Systems") == "neurips"
    assert normalize_venue("CVPR 2025") == "cvpr"
    assert (
        normalize_venue(
            "Proceedings of the IEEE/CVF Conference on Computer Vision and Pattern Recognition"
        )
        == "cvpr"
    )


def test_extract_venue_key_reads_arxiv_comment() -> None:
    assert extract_venue_key({"comment": "Accepted at CVPR 2025"}) == "cvpr"
    assert extract_venue_key({"journal_ref": "NeurIPS 2024"}) == "neurips"
    assert extract_venue_key({"venue": "International Conference on Machine Learning"}) == "icml"


def test_follow_boost_adds_reason_and_evidence() -> None:
    paper = Paper(
        id=1,
        source="arxiv",
        external_id="x",
        title="Test",
        abstract="Abstract",
        authors=["Wei Li"],
        authors_norm=["li wei"],
        venue_key="cvpr",
        url="https://example.com",
        categories=[],
        published_at=None,
        raw={},
    )
    keys = FollowKeys(
        author_keys=frozenset({"li wei"}),
        venue_keys=frozenset({"cvpr"}),
        author_names={"li wei": "Wei Li"},
        venue_names={"cvpr": "CVPR"},
    )
    score, reason, keywords, evidence, hit = apply_follow_boost(
        paper,
        keys,
        score=40,
        reason="方向相关",
        matched_keywords=["event camera"],
        combined_evidence={},
    )
    assert hit is True
    assert score == 60  # 40 + author 15 + venue 12, capped at +20
    assert "关注作者『Wei Li』" in reason
    assert "关注会议/期刊『CVPR』" in reason
    assert "author:li wei" in keywords
    assert "venue:cvpr" in keywords
    assert evidence["follow_hits"] == [
        {"kind": "author", "key": "li wei", "display_name": "Wei Li", "name_only": False},
        {"kind": "venue", "key": "cvpr", "display_name": "CVPR"},
    ]
    assert evidence["follow_base_score"] == 40
