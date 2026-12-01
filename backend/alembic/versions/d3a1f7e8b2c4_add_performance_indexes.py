"""add performance indexes

Revision ID: d3a1f7e8b2c4
Revises: c4f7a2d19e30
Create Date: 2026-07-16 12:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d3a1f7e8b2c4"
down_revision: str | Sequence[str] | None = "c4f7a2d19e30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_job_runs_status", "job_runs", ["status"])
    op.create_index("ix_job_runs_created_at", "job_runs", ["created_at"])
    op.create_index(
        "ix_job_runs_chat_kind_status",
        "job_runs",
        ["chat_id", "kind", "status", "created_at"],
    )
    op.create_index("ix_job_papers_status", "job_papers", ["status"])
    op.create_index("ix_member_digest_runs_status", "member_digest_runs", ["status"])
    op.create_index("ix_member_digest_runs_created_at", "member_digest_runs", ["created_at"])
    op.create_index("ix_member_recommendations_status", "member_recommendations", ["status"])
    op.create_index("ix_push_logs_status", "push_logs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_push_logs_status", table_name="push_logs")
    op.drop_index("ix_member_recommendations_status", table_name="member_recommendations")
    op.drop_index("ix_member_digest_runs_created_at", table_name="member_digest_runs")
    op.drop_index("ix_member_digest_runs_status", table_name="member_digest_runs")
    op.drop_index("ix_job_papers_status", table_name="job_papers")
    op.drop_index("ix_job_runs_chat_kind_status", table_name="job_runs")
    op.drop_index("ix_job_runs_created_at", table_name="job_runs")
    op.drop_index("ix_job_runs_status", table_name="job_runs")
