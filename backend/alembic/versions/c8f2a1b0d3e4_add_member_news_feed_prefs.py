"""add member news feed subscription prefs

Revision ID: c8f2a1b0d3e4
Revises: b7e4c1a9d2f0
Create Date: 2026-09-06 11:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8f2a1b0d3e4"
down_revision: str | Sequence[str] | None = "b7e4c1a9d2f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "member_news_feed_prefs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("open_id", sa.String(length=128), nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "customized_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["feed_id"], ["news_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("open_id", "feed_id", name="uq_member_news_feed_pref"),
    )
    op.create_index(
        op.f("ix_member_news_feed_prefs_open_id"),
        "member_news_feed_prefs",
        ["open_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_member_news_feed_prefs_feed_id"),
        "member_news_feed_prefs",
        ["feed_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_member_news_feed_prefs_feed_id"), table_name="member_news_feed_prefs")
    op.drop_index(op.f("ix_member_news_feed_prefs_open_id"), table_name="member_news_feed_prefs")
    op.drop_table("member_news_feed_prefs")
