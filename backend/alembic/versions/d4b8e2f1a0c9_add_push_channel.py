"""add push channel for digest vs realtime

Revision ID: d4b8e2f1a0c9
Revises: c3e8f1a2b4d6
Create Date: 2026-07-21 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4b8e2f1a0c9"
down_revision: str | Sequence[str] | None = "c3e8f1a2b4d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "push_logs",
        sa.Column(
            "channel",
            sa.String(length=20),
            nullable=False,
            server_default="digest",
        ),
    )
    op.create_index("ix_push_logs_channel", "push_logs", ["channel"])
    op.create_index(
        "ix_push_logs_chat_channel_pushed",
        "push_logs",
        ["chat_id", "channel", "pushed_at"],
    )

    op.add_column(
        "member_recommendations",
        sa.Column(
            "channel",
            sa.String(length=20),
            nullable=False,
            server_default="digest",
        ),
    )
    op.create_index("ix_member_recommendations_channel", "member_recommendations", ["channel"])
    op.create_index(
        "ix_member_rec_channel_pushed",
        "member_recommendations",
        ["member_profile_id", "channel", "status", "pushed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_member_rec_channel_pushed", table_name="member_recommendations")
    op.drop_index("ix_member_recommendations_channel", table_name="member_recommendations")
    op.drop_column("member_recommendations", "channel")
    op.drop_index("ix_push_logs_chat_channel_pushed", table_name="push_logs")
    op.drop_index("ix_push_logs_channel", table_name="push_logs")
    op.drop_column("push_logs", "channel")
