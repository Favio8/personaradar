"""add push throttling fields and night queue

Revision ID: c9f6a3b4d5e7
Revises: b8e5f2a3c4d6
Create Date: 2026-07-17 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c9f6a3b4d5e7"
down_revision: str | Sequence[str] | None = "b8e5f2a3c4d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "feishu_chats",
        sa.Column(
            "push_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_table(
        "night_queue",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("message_type", sa.String(length=30), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["chat_id"], ["feishu_chats.chat_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["job_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_night_queue_chat_id", "night_queue", ["chat_id"])
    op.create_index("ix_night_queue_job_id", "night_queue", ["job_id"])
    op.create_index("ix_night_queue_due", "night_queue", ["scheduled_at", "sent_at"])


def downgrade() -> None:
    op.drop_index("ix_night_queue_due", table_name="night_queue")
    op.drop_index("ix_night_queue_job_id", table_name="night_queue")
    op.drop_index("ix_night_queue_chat_id", table_name="night_queue")
    op.drop_table("night_queue")
    op.drop_column("feishu_chats", "push_config")
