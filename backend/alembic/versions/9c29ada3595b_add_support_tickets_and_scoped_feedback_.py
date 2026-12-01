"""add support tickets and scoped feedback agents

Revision ID: 9c29ada3595b
Revises: c3d5e7f9a1b2
Create Date: 2026-11-09 15:14:46.834733
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9c29ada3595b"
down_revision: str | Sequence[str] | None = "c3d5e7f9a1b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(sa.schema.CreateSequence(sa.Sequence("support_ticket_number_seq")))
    op.create_table(
        "support_agent_tokens",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("permission", sa.String(length=8), nullable=False),
        sa.Column("access_scope", sa.String(length=16), nullable=False),
        sa.Column(
            "ticket_ids",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=160), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("access_scope IN ('selected','all')", name="ck_support_agent_scope"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_table(
        "support_notification_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("recipient_open_id", sa.String(length=128), nullable=True),
        sa.Column("recipient_name", sa.String(length=255), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "last_test",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("updated_by", sa.String(length=160), nullable=True),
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
    op.create_table(
        "support_tickets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "number",
            sa.BigInteger(),
            server_default=sa.text("nextval('support_ticket_number_seq')"),
            nullable=False,
        ),
        sa.Column("reporter_account_id", sa.BigInteger(), nullable=True),
        sa.Column("reporter_name", sa.String(length=255), nullable=False),
        sa.Column("creator_key", sa.String(length=160), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("issue_type", sa.String(length=16), server_default="bug", nullable=False),
        sa.Column("module", sa.String(length=32), server_default="other", nullable=False),
        sa.Column("visibility", sa.String(length=8), server_default="public", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("priority", sa.String(length=2), server_default="P2", nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("handler_key", sa.String(length=160), nullable=True),
        sa.Column("handler_name", sa.String(length=255), nullable=True),
        sa.Column("reproduction", sa.Text(), server_default="", nullable=False),
        sa.Column("expected_result", sa.Text(), server_default="", nullable=False),
        sa.Column("actual_result", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "context", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column(
            "resolution",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("duplicate_ticket_id", sa.String(length=36), nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.Column(
            "public_updated_at",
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
        sa.CheckConstraint(
            "issue_type IN ('bug','suggestion','other')", name="ck_support_issue_type"
        ),
        sa.CheckConstraint("priority IN ('P0','P1','P2','P3')", name="ck_support_priority"),
        sa.CheckConstraint(
            "status IN ('pending','processing','needs_info','pending_verification','resolved','closed')",
            name="ck_support_status",
        ),
        sa.CheckConstraint("visibility IN ('public','private')", name="ck_support_visibility"),
        sa.ForeignKeyConstraint(
            ["duplicate_ticket_id"], ["support_tickets.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["reporter_account_id"], ["member_accounts.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("number"),
    )
    op.create_index(
        "ix_support_reporter_activity",
        "support_tickets",
        ["reporter_account_id", "updated_at"],
        unique=False,
    )
    op.create_index(
        "ix_support_status_priority", "support_tickets", ["status", "priority"], unique=False
    )
    op.create_index(
        "ix_support_visibility_activity",
        "support_tickets",
        ["visibility", "public_updated_at"],
        unique=False,
    )
    op.create_table(
        "support_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("visibility", sa.String(length=8), server_default="public", nullable=False),
        sa.Column("actor_key", sa.String(length=160), nullable=False),
        sa.Column("actor_name", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "data", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("request_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "visibility IN ('public','internal')", name="ck_support_entry_visibility"
        ),
        sa.ForeignKeyConstraint(["ticket_id"], ["support_tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("actor_key", "idempotency_key", name="uq_support_entry_request"),
    )
    op.create_index(
        "ix_support_entry_ticket_created",
        "support_entries",
        ["ticket_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "support_notification_deliveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=True),
        sa.Column("entry_id", sa.String(length=36), nullable=True),
        sa.Column("recipient_role", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("recipient_open_id", sa.String(length=128), nullable=True),
        sa.Column("config_revision", sa.Integer(), nullable=True),
        sa.Column("request_id", sa.String(length=36), nullable=True),
        sa.Column("message_id", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=512), nullable=True),
        sa.Column("automatic_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "attempts", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
        ),
        sa.Column("lease_token", sa.String(length=36), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["entry_id"], ["support_entries.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ticket_id"], ["support_tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entry_id", "recipient_role", name="uq_support_notification_role"),
    )
    op.create_index(
        "ix_support_delivery_due",
        "support_notification_deliveries",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_support_delivery_ticket", "support_notification_deliveries", ["ticket_id"], unique=False
    )
    op.create_table(
        "support_upload_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=160), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=True),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result_ticket_id", sa.String(length=36), nullable=True),
        sa.Column("result_entry_id", sa.String(length=36), nullable=True),
        sa.Column("request_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["result_entry_id"], ["support_entries.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["result_ticket_id"], ["support_tickets.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ticket_id"], ["support_tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_support_upload_expiry", "support_upload_sessions", ["expires_at"], unique=False
    )
    op.create_table(
        "support_attachments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=160), nullable=False),
        sa.Column("upload_session_id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=True),
        sa.Column("entry_id", sa.String(length=36), nullable=True),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("storage_key", sa.String(length=160), nullable=False),
        sa.Column("preview_key", sa.String(length=160), nullable=True),
        sa.Column("mime", sa.String(length=128), nullable=False),
        sa.Column("text_encoding", sa.String(length=24), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["entry_id"], ["support_entries.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ticket_id"], ["support_tickets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["upload_session_id"], ["support_upload_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("upload_session_id", "sha256", name="uq_support_upload_content"),
    )
    op.create_index(
        "ix_support_attachment_ticket", "support_attachments", ["ticket_id"], unique=False
    )


def downgrade() -> None:
    bind = op.get_bind()
    for name in [
        "support_tickets",
        "support_entries",
        "support_attachments",
        "support_upload_sessions",
        "support_notification_deliveries",
        "support_agent_tokens",
    ]:
        if bind.scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {name} LIMIT 1)")):
            raise RuntimeError(
                "Feedback data exists; restore the matched database backup to roll back"
            )
    if bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM support_notification_settings WHERE enabled OR recipient_open_id IS NOT NULL)"
        )
    ):
        raise RuntimeError(
            "Feedback configuration exists; restore the matched database backup to roll back"
        )
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index("ix_support_attachment_ticket", table_name="support_attachments")
    op.drop_table("support_attachments")
    op.drop_index("ix_support_upload_expiry", table_name="support_upload_sessions")
    op.drop_table("support_upload_sessions")
    op.drop_index("ix_support_delivery_ticket", table_name="support_notification_deliveries")
    op.drop_index("ix_support_delivery_due", table_name="support_notification_deliveries")
    op.drop_table("support_notification_deliveries")
    op.drop_index("ix_support_entry_ticket_created", table_name="support_entries")
    op.drop_table("support_entries")
    op.drop_index("ix_support_visibility_activity", table_name="support_tickets")
    op.drop_index("ix_support_status_priority", table_name="support_tickets")
    op.drop_index("ix_support_reporter_activity", table_name="support_tickets")
    op.drop_table("support_tickets")
    op.drop_table("support_notification_settings")
    op.drop_table("support_agent_tokens")
    op.execute(sa.schema.DropSequence(sa.Sequence("support_ticket_number_seq")))
