"""add web source watches (P2)

Revision ID: b2d4e6f8a0c1
Revises: a1b3c5d7e9f2
Create Date: 2026-11-04 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b2d4e6f8a0c1"
down_revision: str | Sequence[str] | None = "a1b3c5d7e9f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "web_source_watches",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("entity_id", sa.BigInteger(), nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("url", sa.String(length=1000), nullable=False),
        sa.Column("last_hash", sa.String(length=64), nullable=True),
        sa.Column("last_title", sa.String(length=500), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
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
        sa.ForeignKeyConstraint(
            ["entity_id"], ["followed_entities.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["feed_id"], ["news_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entity_id", name="uq_web_source_watch_entity"),
        sa.UniqueConstraint("feed_id", name="uq_web_source_watch_feed"),
    )
    op.create_index(
        "ix_web_source_watches_enabled_checked",
        "web_source_watches",
        ["enabled", "last_checked_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_web_source_watches_enabled_checked", table_name="web_source_watches"
    )
    op.drop_table("web_source_watches")
