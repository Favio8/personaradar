"""add academic research mode and knowledge base

Revision ID: a9e1c3d5f7b2
Revises: f1a2b3c4d5e6
Create Date: 2026-10-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a9e1c3d5f7b2"
down_revision: str | Sequence[str] | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "topic_reports",
        sa.Column("mode", sa.String(length=16), server_default="web", nullable=False),
    )
    op.add_column(
        "topic_reports",
        sa.Column(
            "academic_config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "topic_reports",
        sa.Column(
            "coverage",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("report_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=255), server_default="", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="ready", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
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
        sa.ForeignKeyConstraint(["report_id"], ["topic_reports.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("report_id", name="uq_knowledge_base_report"),
    )
    op.create_index("ix_knowledge_bases_report_id", "knowledge_bases", ["report_id"])
    op.create_table(
        "kb_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("kb_id", sa.String(length=36), nullable=False),
        sa.Column("category", sa.String(length=30), server_default="concept", nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("short_answer", sa.Text(), server_default="", nullable=False),
        sa.Column("answer_md", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "citations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("confidence", sa.String(length=10), server_default="medium", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="ready", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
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
        sa.ForeignKeyConstraint(["kb_id"], ["knowledge_bases.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kb_entries_kb_id", "kb_entries", ["kb_id"])
    op.create_index("ix_kb_entries_kb_category", "kb_entries", ["kb_id", "category"])


def downgrade() -> None:
    op.drop_index("ix_kb_entries_kb_category", table_name="kb_entries")
    op.drop_index("ix_kb_entries_kb_id", table_name="kb_entries")
    op.drop_table("kb_entries")
    op.drop_index("ix_knowledge_bases_report_id", table_name="knowledge_bases")
    op.drop_table("knowledge_bases")
    op.drop_column("topic_reports", "coverage")
    op.drop_column("topic_reports", "academic_config")
    op.drop_column("topic_reports", "mode")
