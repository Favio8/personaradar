"""add person profile and follow schema (M1)

Revision ID: b4e7c1a9d2f3
Revises: 6036d5523a3c
Create Date: 2026-11-03 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b4e7c1a9d2f3"
down_revision: str | Sequence[str] | None = "6036d5523a3c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- person profile / chat subscriptions -------------------------------
    op.add_column(
        "member_profiles",
        sa.Column("primary_chat_id", sa.String(length=128), nullable=True),
    )
    op.create_foreign_key(
        "fk_member_profiles_primary_chat_id",
        "member_profiles",
        "feishu_chats",
        ["primary_chat_id"],
        ["chat_id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_member_profiles_primary_chat_id",
        "member_profiles",
        ["primary_chat_id"],
        unique=False,
    )
    op.create_table(
        "member_chat_subscriptions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "source",
            sa.String(length=20),
            server_default="feishu_sync",
            nullable=False,
        ),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('feishu_sync', 'message', 'admin', 'migration')",
            name="ck_member_chat_subscription_source",
        ),
        sa.ForeignKeyConstraint(["chat_id"], ["feishu_chats.chat_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "chat_id", "member_profile_id", name="uq_member_chat_subscription"
        ),
    )
    op.create_index(
        "ix_member_chat_subscriptions_member_profile_id",
        "member_chat_subscriptions",
        ["member_profile_id"],
        unique=False,
    )
    op.create_index(
        "ix_member_chat_subscriptions_chat_enabled",
        "member_chat_subscriptions",
        ["chat_id", "enabled"],
        unique=False,
    )

    # --- follow keys on papers / matches -----------------------------------
    op.add_column(
        "papers",
        sa.Column(
            "authors_norm",
            postgresql.ARRAY(sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.add_column("papers", sa.Column("venue_key", sa.String(length=255), nullable=True))
    op.create_index(
        "ix_papers_authors_norm",
        "papers",
        ["authors_norm"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index("ix_papers_venue_key", "papers", ["venue_key"], unique=False)
    op.add_column(
        "paper_matches",
        sa.Column("evidence_chat_id", sa.String(length=128), nullable=True),
    )
    op.create_foreign_key(
        "fk_paper_matches_evidence_chat_id",
        "paper_matches",
        "feishu_chats",
        ["evidence_chat_id"],
        ["chat_id"],
        ondelete="SET NULL",
    )

    # --- per-chat recommendation dedupe ------------------------------------
    op.drop_constraint("uq_member_recommended_paper", "member_recommendations", type_="unique")
    op.create_unique_constraint(
        "uq_member_recommended_paper_chat",
        "member_recommendations",
        ["chat_id", "member_profile_id", "paper_id"],
    )

    # --- feedback / comments carry source chat ------------------------------
    op.add_column(
        "member_feedback",
        sa.Column("chat_id", sa.String(length=128), nullable=True),
    )
    op.create_foreign_key(
        "fk_member_feedback_chat_id",
        "member_feedback",
        "feishu_chats",
        ["chat_id"],
        ["chat_id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_member_feedback_chat_id", "member_feedback", ["chat_id"], unique=False)
    op.add_column(
        "paper_comments",
        sa.Column("chat_id", sa.String(length=128), nullable=True),
    )
    op.create_foreign_key(
        "fk_paper_comments_chat_id",
        "paper_comments",
        "feishu_chats",
        ["chat_id"],
        ["chat_id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_paper_comments_chat_id", "paper_comments", ["chat_id"], unique=False)
    op.create_index(
        "ix_paper_comments_paper_chat",
        "paper_comments",
        ["paper_id", "chat_id"],
        unique=False,
    )

    # --- news feed visibility ----------------------------------------------
    op.add_column(
        "news_feeds",
        sa.Column("owner_open_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "news_feeds",
        sa.Column(
            "visibility",
            sa.String(length=20),
            server_default="official",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_news_feeds_visibility",
        "news_feeds",
        "visibility IN ('official', 'private', 'group')",
    )
    op.create_index(
        "ix_news_feeds_owner_open_id", "news_feeds", ["owner_open_id"], unique=False
    )
    op.create_index("ix_news_feeds_visibility", "news_feeds", ["visibility"], unique=False)

    # --- followed entities / personal follows ------------------------------
    op.create_table(
        "followed_entities",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("canonical_key", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column(
            "aliases",
            postgresql.ARRAY(sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("created_by_open_id", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('author', 'venue', 'source')",
            name="ck_followed_entities_kind",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'archived')",
            name="ck_followed_entities_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kind", "canonical_key", name="uq_followed_entity_kind_key"),
    )
    op.create_index(
        "ix_followed_entities_kind_status",
        "followed_entities",
        ["kind", "status"],
        unique=False,
    )
    op.create_table(
        "member_follows",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("open_id", sa.String(length=128), nullable=False),
        sa.Column("entity_id", sa.BigInteger(), nullable=False),
        sa.Column("weight", sa.Float(), server_default="1.0", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("source", sa.String(length=20), server_default="self", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('self', 'migrated', 'group')",
            name="ck_member_follows_source",
        ),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["followed_entities.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("open_id", "entity_id", name="uq_member_follow_entity"),
    )
    op.create_index(
        "ix_member_follows_entity_id", "member_follows", ["entity_id"], unique=False
    )
    op.create_index(
        "ix_member_follows_open_id_enabled",
        "member_follows",
        ["open_id", "enabled"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_member_follows_open_id_enabled", table_name="member_follows")
    op.drop_index("ix_member_follows_entity_id", table_name="member_follows")
    op.drop_table("member_follows")

    op.drop_index("ix_followed_entities_kind_status", table_name="followed_entities")
    op.drop_table("followed_entities")

    op.drop_index("ix_news_feeds_visibility", table_name="news_feeds")
    op.drop_index("ix_news_feeds_owner_open_id", table_name="news_feeds")
    op.drop_constraint("ck_news_feeds_visibility", "news_feeds", type_="check")
    op.drop_column("news_feeds", "visibility")
    op.drop_column("news_feeds", "owner_open_id")

    op.drop_index("ix_paper_comments_paper_chat", table_name="paper_comments")
    op.drop_index("ix_paper_comments_chat_id", table_name="paper_comments")
    op.drop_constraint("fk_paper_comments_chat_id", "paper_comments", type_="foreignkey")
    op.drop_column("paper_comments", "chat_id")

    op.drop_index("ix_member_feedback_chat_id", table_name="member_feedback")
    op.drop_constraint("fk_member_feedback_chat_id", "member_feedback", type_="foreignkey")
    op.drop_column("member_feedback", "chat_id")

    op.drop_constraint(
        "uq_member_recommended_paper_chat", "member_recommendations", type_="unique"
    )
    op.create_unique_constraint(
        "uq_member_recommended_paper",
        "member_recommendations",
        ["member_profile_id", "paper_id"],
    )

    op.drop_constraint(
        "fk_paper_matches_evidence_chat_id", "paper_matches", type_="foreignkey"
    )
    op.drop_column("paper_matches", "evidence_chat_id")

    op.drop_index("ix_papers_venue_key", table_name="papers")
    op.drop_index("ix_papers_authors_norm", table_name="papers")
    op.drop_column("papers", "venue_key")
    op.drop_column("papers", "authors_norm")

    op.drop_index(
        "ix_member_chat_subscriptions_chat_enabled",
        table_name="member_chat_subscriptions",
    )
    op.drop_index(
        "ix_member_chat_subscriptions_member_profile_id",
        table_name="member_chat_subscriptions",
    )
    op.drop_table("member_chat_subscriptions")

    op.drop_index("ix_member_profiles_primary_chat_id", table_name="member_profiles")
    op.drop_constraint(
        "fk_member_profiles_primary_chat_id", "member_profiles", type_="foreignkey"
    )
    op.drop_column("member_profiles", "primary_chat_id")
