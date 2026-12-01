from sqlalchemy import UniqueConstraint

from app.db import models  # noqa: F401
from app.db.base import Base


def _table(name: str):
    return Base.metadata.tables[name]


def test_m1_person_profile_tables_and_columns() -> None:
    profiles = _table("member_profiles")
    assert "primary_chat_id" in profiles.c

    subscriptions = _table("member_chat_subscriptions")
    assert {"chat_id", "member_profile_id", "enabled", "source"} <= set(subscriptions.c.keys())
    assert any(
        isinstance(c, UniqueConstraint)
        and c.name == "uq_member_chat_subscription"
        and [col.name for col in c.columns] == ["chat_id", "member_profile_id"]
        for c in subscriptions.constraints
    )


def test_m1_follow_tables_and_keys() -> None:
    entities = _table("followed_entities")
    assert {"kind", "canonical_key", "display_name", "aliases", "metadata"} <= set(
        entities.c.keys()
    )
    assert any(i.name == "ix_followed_entities_kind_status" for i in entities.indexes)

    follows = _table("member_follows")
    assert {"open_id", "entity_id", "weight", "enabled", "source"} <= set(follows.c.keys())
    assert any(i.name == "ix_member_follows_open_id_enabled" for i in follows.indexes)


def test_m1_paper_and_group_dimension_columns() -> None:
    papers = _table("papers")
    assert "authors_norm" in papers.c
    assert "venue_key" in papers.c
    assert any(i.name == "ix_papers_authors_norm" for i in papers.indexes)

    assert "chat_id" in _table("paper_comments").c
    assert "chat_id" in _table("member_feedback").c
    assert "evidence_chat_id" in _table("paper_matches").c

    news_feeds = _table("news_feeds")
    assert "owner_open_id" in news_feeds.c
    assert "visibility" in news_feeds.c


def test_m1_recommendation_unique_key_includes_chat() -> None:
    recommendations = _table("member_recommendations")
    unique = [
        c
        for c in recommendations.constraints
        if isinstance(c, UniqueConstraint) and c.name == "uq_member_recommended_paper_chat"
    ]
    assert len(unique) == 1
    assert [col.name for col in unique[0].columns] == [
        "chat_id",
        "member_profile_id",
        "paper_id",
    ]
