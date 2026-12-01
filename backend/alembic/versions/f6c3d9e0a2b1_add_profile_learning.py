"""add profile learning tables

Revision ID: f6c3d9e0a2b1
Revises: e5b2c8d4a1f6
Create Date: 2026-07-17 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f6c3d9e0a2b1"
down_revision: str | Sequence[str] | None = "e5b2c8d4a1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "member_profiles",
        sa.Column(
            "profile_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_table(
        "profile_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.String(length=30), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_profile_events_member_profile_id",
        "profile_events",
        ["member_profile_id"],
    )
    op.create_index("ix_profile_events_created_at", "profile_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_profile_events_created_at", table_name="profile_events")
    op.drop_index("ix_profile_events_member_profile_id", table_name="profile_events")
    op.drop_table("profile_events")
    op.drop_column("member_profiles", "profile_data")
