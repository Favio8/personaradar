"""add supervisor weekly reports

Revision ID: d1a7b4c5e6f8
Revises: c9f6a3b4d5e7
Create Date: 2026-07-17 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d1a7b4c5e6f8"
down_revision: str | Sequence[str] | None = "c9f6a3b4d5e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "supervisor_weekly_reports",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("week_end", sa.Date(), nullable=False),
        sa.Column(
            "report_data",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["chat_id"], ["feishu_chats.chat_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id", "week_start", name="uq_weekly_report_chat_week"),
    )
    op.create_index("ix_supervisor_weekly_reports_chat_id", "supervisor_weekly_reports", ["chat_id"])
    op.create_index(
        "ix_supervisor_weekly_reports_week_start", "supervisor_weekly_reports", ["week_start"]
    )


def downgrade() -> None:
    op.drop_index("ix_supervisor_weekly_reports_week_start", table_name="supervisor_weekly_reports")
    op.drop_index("ix_supervisor_weekly_reports_chat_id", table_name="supervisor_weekly_reports")
    op.drop_table("supervisor_weekly_reports")
