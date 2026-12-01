"""add member paper source preferences (P1)

Revision ID: a1b3c5d7e9f2
Revises: f8c2d6e1a3b5
Create Date: 2026-11-03 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a1b3c5d7e9f2"
down_revision: str | Sequence[str] | None = "f8c2d6e1a3b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "member_paper_source_prefs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("open_id", sa.String(length=128), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('arxiv', 'semantic_scholar', 'pubmed')",
            name="ck_member_paper_source_pref_source",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("open_id", "source", name="uq_member_paper_source_pref"),
    )
    op.create_index(
        "ix_member_paper_source_prefs_open_id",
        "member_paper_source_prefs",
        ["open_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_member_paper_source_prefs_open_id",
        table_name="member_paper_source_prefs",
    )
    op.drop_table("member_paper_source_prefs")
