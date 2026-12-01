"""add member accounts

Revision ID: a9c4e7f2d1b3
Revises: d4b8e2f1a0c9
Create Date: 2026-07-28 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9c4e7f2d1b3"
down_revision: str | Sequence[str] | None = "d4b8e2f1a0c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "member_accounts",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("open_id", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("token_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_member_accounts_username"), "member_accounts", ["username"], unique=True
    )
    op.create_index(
        op.f("ix_member_accounts_open_id"), "member_accounts", ["open_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_member_accounts_open_id"), table_name="member_accounts")
    op.drop_index(op.f("ix_member_accounts_username"), table_name="member_accounts")
    op.drop_table("member_accounts")
