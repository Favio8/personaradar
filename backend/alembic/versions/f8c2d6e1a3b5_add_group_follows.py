"""add group follow submissions and bindings (P1)

Revision ID: f8c2d6e1a3b5
Revises: e7b1c5d9f2a4
Create Date: 2026-11-03 22:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f8c2d6e1a3b5"
down_revision: str | Sequence[str] | None = "e7b1c5d9f2a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "follow_submissions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("entity_id", sa.BigInteger(), nullable=False),
        sa.Column("requested_by_open_id", sa.String(length=128), nullable=False),
        sa.Column(
            "status", sa.String(length=20), server_default="pending", nullable=False
        ),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("reviewer_admin_id", sa.BigInteger(), nullable=True),
        sa.Column("review_note", sa.String(length=500), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_follow_submissions_status",
        ),
        sa.ForeignKeyConstraint(["chat_id"], ["feishu_chats.chat_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["followed_entities.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_admin_id"], ["admin_users.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_follow_submissions_chat_id", "follow_submissions", ["chat_id"], unique=False
    )
    op.create_index(
        "ix_follow_submissions_entity_id", "follow_submissions", ["entity_id"], unique=False
    )
    op.create_index(
        "ix_follow_submissions_requested_by_open_id",
        "follow_submissions",
        ["requested_by_open_id"],
        unique=False,
    )
    op.create_index(
        "ix_follow_submissions_chat_status",
        "follow_submissions",
        ["chat_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_follow_submission_pending",
        "follow_submissions",
        ["chat_id", "entity_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        "follow_group_bindings",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("entity_id", sa.BigInteger(), nullable=False),
        sa.Column("approved_by_admin_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(["chat_id"], ["feishu_chats.chat_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["followed_entities.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_admin_id"], ["admin_users.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id", "entity_id", name="uq_follow_group_binding"),
    )
    op.create_index(
        "ix_follow_group_bindings_chat_id",
        "follow_group_bindings",
        ["chat_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_follow_group_bindings_chat_id", table_name="follow_group_bindings"
    )
    op.drop_table("follow_group_bindings")
    op.drop_index("uq_follow_submission_pending", table_name="follow_submissions")
    op.drop_index("ix_follow_submissions_chat_status", table_name="follow_submissions")
    op.drop_index(
        "ix_follow_submissions_requested_by_open_id", table_name="follow_submissions"
    )
    op.drop_index("ix_follow_submissions_entity_id", table_name="follow_submissions")
    op.drop_index("ix_follow_submissions_chat_id", table_name="follow_submissions")
    op.drop_table("follow_submissions")
