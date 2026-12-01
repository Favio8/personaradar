"""add paper comments

Revision ID: a3f9c7d2e8b5
Revises: a9c4e7f2d1b3
Create Date: 2026-08-25 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a3f9c7d2e8b5"
down_revision: str | Sequence[str] | None = "a9c4e7f2d1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paper_comments",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("paper_id", sa.BigInteger(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sentiment", sa.String(length=16), nullable=True),
        sa.Column(
            "topics",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column(
            "analysis_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_paper_comments_member_profile_id"),
        "paper_comments",
        ["member_profile_id"],
        unique=False,
    )
    op.create_index(op.f("ix_paper_comments_paper_id"), "paper_comments", ["paper_id"], unique=False)
    op.create_index(
        op.f("ix_paper_comments_created_at"), "paper_comments", ["created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_paper_comments_created_at"), table_name="paper_comments")
    op.drop_index(op.f("ix_paper_comments_paper_id"), table_name="paper_comments")
    op.drop_index(op.f("ix_paper_comments_member_profile_id"), table_name="paper_comments")
    op.drop_table("paper_comments")
