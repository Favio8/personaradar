"""Add topic reports, deliveries and discussions.

Revision ID: e1f6a2b3c4d5
Revises: d0e5a1b2c3f4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e1f6a2b3c4d5"
down_revision: str | Sequence[str] | None = "d0e5a1b2c3f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "topic_reports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_key", sa.String(160), nullable=False),
        sa.Column("owner_name", sa.String(255), nullable=False),
        sa.Column("topic", sa.String(200), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("source_types", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("stage", sa.String(100), nullable=False),
        sa.Column("queries", postgresql.JSONB(), nullable=False),
        sa.Column("sources", postgresql.JSONB(), nullable=False),
        sa.Column("report", postgresql.JSONB(), nullable=False),
        sa.Column("warnings", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("generation", sa.Integer(), nullable=False),
        *_timestamps(),
    )
    op.create_table(
        "topic_deliveries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "report_id",
            sa.String(36),
            sa.ForeignKey("topic_reports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target_type", sa.String(10), nullable=False),
        sa.Column("target_id", sa.String(128), nullable=False),
        sa.Column("target_name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("message_id", sa.String(128)),
        sa.Column("error", sa.Text()),
        sa.Column("generation", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint(
            "report_id", "target_type", "target_id", name="uq_topic_delivery_target"
        ),
    )
    op.create_table(
        "topic_discussions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "report_id",
            sa.String(36),
            sa.ForeignKey("topic_reports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author_key", sa.String(160), nullable=False),
        sa.Column("author_name", sa.String(255), nullable=False),
        sa.Column("author_role", sa.String(10), nullable=False),
        sa.Column(
            "parent_id", sa.String(36), sa.ForeignKey("topic_discussions.id", ondelete="CASCADE")
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("answer", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("generation", sa.Integer(), nullable=False),
        *_timestamps(),
    )
    for table, columns in {
        "topic_reports": ["owner_key", "status"],
        "topic_deliveries": ["report_id", "status"],
        "topic_discussions": ["report_id", "parent_id", "status"],
    }.items():
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    op.drop_table("topic_discussions")
    op.drop_table("topic_deliveries")
    op.drop_table("topic_reports")
