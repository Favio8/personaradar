"""add admin console tables and scheduling metadata

Revision ID: b92db4061ec3
Revises: 940a82e1116b
Create Date: 2026-07-15 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b92db4061ec3"
down_revision: str | Sequence[str] | None = "940a82e1116b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "admin_users",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("token_version", sa.Integer(), server_default="1", nullable=False),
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
    op.create_index(op.f("ix_admin_users_username"), "admin_users", ["username"], unique=True)
    op.create_table(
        "admin_audit_logs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("admin_user_id", sa.BigInteger(), nullable=True),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column(
            "before_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "after_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["admin_user_id"], ["admin_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_admin_audit_logs_action"), "admin_audit_logs", ["action"])
    op.create_index(
        op.f("ix_admin_audit_logs_admin_user_id"), "admin_audit_logs", ["admin_user_id"]
    )
    op.create_index(op.f("ix_admin_audit_logs_created_at"), "admin_audit_logs", ["created_at"])
    op.create_index(
        op.f("ix_admin_audit_logs_resource_type"), "admin_audit_logs", ["resource_type"]
    )
    op.add_column(
        "job_runs",
        sa.Column(
            "parameters",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.add_column("job_runs", sa.Column("scheduled_for", sa.DateTime(timezone=True)))
    op.create_index(op.f("ix_job_runs_scheduled_for"), "job_runs", ["scheduled_for"])
    op.create_unique_constraint(
        "uq_job_chat_kind_scheduled_for", "job_runs", ["chat_id", "kind", "scheduled_for"]
    )
    op.execute("UPDATE feishu_chats SET push_time = '14:00:00'")


def downgrade() -> None:
    op.execute("UPDATE feishu_chats SET push_time = '09:00:00' WHERE push_time = '14:00:00'")
    op.drop_constraint("uq_job_chat_kind_scheduled_for", "job_runs", type_="unique")
    op.drop_index(op.f("ix_job_runs_scheduled_for"), table_name="job_runs")
    op.drop_column("job_runs", "scheduled_for")
    op.drop_column("job_runs", "parameters")
    op.drop_index(op.f("ix_admin_audit_logs_resource_type"), table_name="admin_audit_logs")
    op.drop_index(op.f("ix_admin_audit_logs_created_at"), table_name="admin_audit_logs")
    op.drop_index(op.f("ix_admin_audit_logs_admin_user_id"), table_name="admin_audit_logs")
    op.drop_index(op.f("ix_admin_audit_logs_action"), table_name="admin_audit_logs")
    op.drop_table("admin_audit_logs")
    op.drop_index(op.f("ix_admin_users_username"), table_name="admin_users")
    op.drop_table("admin_users")
