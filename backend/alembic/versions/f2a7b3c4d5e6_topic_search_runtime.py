"""Persist report execution leases and search diagnostics."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "f2a7b3c4d5e6"
down_revision = "e1f6a2b3c4d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("topic_reports", sa.Column("started_at", sa.DateTime(timezone=True)))
    op.add_column("topic_reports", sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
    op.add_column(
        "topic_reports",
        sa.Column(
            "search_diagnostics",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.alter_column("topic_reports", "search_diagnostics", server_default=None)


def downgrade() -> None:
    op.drop_column("topic_reports", "search_diagnostics")
    op.drop_column("topic_reports", "heartbeat_at")
    op.drop_column("topic_reports", "started_at")
