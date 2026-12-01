"""add member feedback table

Revision ID: a7d4e1f2b3c5
Revises: f6c3d9e0a2b1
Create Date: 2026-07-17 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a7d4e1f2b3c5"
down_revision: str | Sequence[str] | None = "f6c3d9e0a2b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "member_feedback",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("paper_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("source_job_id", sa.String(length=36), nullable=True),
        sa.Column("card_message_id", sa.String(length=128), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_job_id"], ["job_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "member_profile_id", "paper_id", "action", name="uq_feedback_member_paper_action"
        ),
    )
    op.create_index(
        "ix_member_feedback_member_profile_id", "member_feedback", ["member_profile_id"]
    )
    op.create_index("ix_member_feedback_paper_id", "member_feedback", ["paper_id"])
    op.create_index("ix_member_feedback_created_at", "member_feedback", ["created_at"])
    op.add_column(
        "member_recommendations",
        sa.Column("feedback", sa.String(length=20), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("member_recommendations", "feedback")
    op.drop_index("ix_member_feedback_created_at", table_name="member_feedback")
    op.drop_index("ix_member_feedback_paper_id", table_name="member_feedback")
    op.drop_index("ix_member_feedback_member_profile_id", table_name="member_feedback")
    op.drop_table("member_feedback")
