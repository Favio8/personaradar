"""drop legacy member_profiles.chat_id (M4)

Revision ID: e7b1c5d9f2a4
Revises: d6a9b3c4e5f7
Create Date: 2026-11-03 22:00:00

After M3 each person has exactly one profile; group membership lives in
member_chat_subscriptions. Keep primary_chat_id as the audit/fallback hint.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e7b1c5d9f2a4"
down_revision: str | Sequence[str] | None = "d6a9b3c4e5f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE member_profiles
        SET primary_chat_id = COALESCE(primary_chat_id, chat_id)
        WHERE primary_chat_id IS NULL
        """
    )
    op.drop_index("ix_member_profiles_chat_id", table_name="member_profiles")
    bind = op.get_bind()
    constraint = bind.execute(
        sa.text(
            """
            SELECT c.conname
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
            WHERE c.conrelid = 'member_profiles'::regclass
              AND c.contype = 'f'
              AND a.attname = 'chat_id'
            """
        )
    ).scalar()
    if constraint:
        op.drop_constraint(str(constraint), "member_profiles", type_="foreignkey")
    op.drop_column("member_profiles", "chat_id")


def downgrade() -> None:
    op.add_column(
        "member_profiles", sa.Column("chat_id", sa.String(length=128), nullable=True)
    )
    op.execute(
        """
        UPDATE member_profiles
        SET chat_id = primary_chat_id
        WHERE chat_id IS NULL
        """
    )
    op.alter_column(
        "member_profiles",
        "chat_id",
        existing_type=sa.String(length=128),
        nullable=False,
    )
    op.create_foreign_key(
        "member_profiles_chat_id_fkey",
        "member_profiles",
        "feishu_chats",
        ["chat_id"],
        ["chat_id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_member_profiles_chat_id",
        "member_profiles",
        ["chat_id"],
        unique=False,
    )
