"""Feedback tickets, private files, scoped agents and durable notifications."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models import TimestampMixin

ticket_number_sequence = Sequence("support_ticket_number_seq", metadata=Base.metadata)


class SupportTicket(TimestampMixin, Base):
    __tablename__ = "support_tickets"
    __table_args__ = (
        CheckConstraint("visibility IN ('public','private')", name="ck_support_visibility"),
        CheckConstraint(
            "status IN ('pending','processing','needs_info',"
            "'pending_verification','resolved','closed')",
            name="ck_support_status",
        ),
        CheckConstraint("issue_type IN ('bug','suggestion','other')", name="ck_support_issue_type"),
        CheckConstraint("priority IN ('P0','P1','P2','P3')", name="ck_support_priority"),
        Index("ix_support_visibility_activity", "visibility", "public_updated_at"),
        Index("ix_support_reporter_activity", "reporter_account_id", "updated_at"),
        Index("ix_support_status_priority", "status", "priority"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    number: Mapped[int] = mapped_column(
        BigInteger,
        ticket_number_sequence,
        server_default=ticket_number_sequence.next_value(),
        unique=True,
    )
    reporter_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL"), nullable=True
    )
    reporter_name: Mapped[str] = mapped_column(String(255), default="成员")
    creator_key: Mapped[str] = mapped_column(String(160))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text)
    issue_type: Mapped[str] = mapped_column(String(16), default="bug", server_default="bug")
    module: Mapped[str] = mapped_column(String(32), default="other", server_default="other")
    visibility: Mapped[str] = mapped_column(String(8), default="public", server_default="public")
    status: Mapped[str] = mapped_column(String(32), default="pending", server_default="pending")
    priority: Mapped[str] = mapped_column(String(2), default="P2", server_default="P2")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    handler_key: Mapped[str | None] = mapped_column(String(160))
    handler_name: Mapped[str | None] = mapped_column(String(255))
    reproduction: Mapped[str] = mapped_column(Text, default="", server_default="")
    expected_result: Mapped[str] = mapped_column(Text, default="", server_default="")
    actual_result: Mapped[str] = mapped_column(Text, default="", server_default="")
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    resolution: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    duplicate_ticket_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_tickets.id", ondelete="SET NULL")
    )
    close_reason: Mapped[str | None] = mapped_column(Text)
    public_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SupportEntry(Base):
    __tablename__ = "support_entries"
    __table_args__ = (
        UniqueConstraint("actor_key", "idempotency_key", name="uq_support_entry_request"),
        CheckConstraint("visibility IN ('public','internal')", name="ck_support_entry_visibility"),
        Index("ix_support_entry_ticket_created", "ticket_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    ticket_id: Mapped[str] = mapped_column(ForeignKey("support_tickets.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))
    visibility: Mapped[str] = mapped_column(String(8), default="public", server_default="public")
    actor_key: Mapped[str] = mapped_column(String(160))
    actor_name: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text, default="", server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupportUploadSession(Base):
    __tablename__ = "support_upload_sessions"
    __table_args__ = (
        Index("ix_support_upload_expiry", "expires_at"),
        Index("ix_support_upload_sessions_ticket_id", "ticket_id"),
        Index("ix_support_upload_sessions_result_ticket_id", "result_ticket_id"),
        Index("ix_support_upload_sessions_result_entry_id", "result_entry_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_key: Mapped[str] = mapped_column(String(160))
    ticket_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_tickets.id", ondelete="CASCADE")
    )
    purpose: Mapped[str] = mapped_column(String(16), default="ticket")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    result_ticket_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_tickets.id", ondelete="SET NULL")
    )
    result_entry_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_entries.id", ondelete="SET NULL")
    )
    request_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupportAttachment(Base):
    __tablename__ = "support_attachments"
    __table_args__ = (
        UniqueConstraint("upload_session_id", "sha256", name="uq_support_upload_content"),
        Index("ix_support_attachment_ticket", "ticket_id"),
        Index("ix_support_attachments_entry_id", "entry_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_key: Mapped[str] = mapped_column(String(160))
    upload_session_id: Mapped[str] = mapped_column(
        ForeignKey("support_upload_sessions.id", ondelete="CASCADE")
    )
    ticket_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_tickets.id", ondelete="CASCADE")
    )
    entry_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_entries.id", ondelete="CASCADE")
    )
    original_name: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(160))
    preview_key: Mapped[str | None] = mapped_column(String(160))
    mime: Mapped[str] = mapped_column(String(128))
    text_encoding: Mapped[str | None] = mapped_column(String(24))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupportNotificationSettings(TimestampMixin, Base):
    __tablename__ = "support_notification_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    recipient_open_id: Mapped[str | None] = mapped_column(String(128))
    recipient_name: Mapped[str | None] = mapped_column(String(255))
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    last_test: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    updated_by: Mapped[str | None] = mapped_column(String(160))


class SupportNotificationDelivery(Base):
    __tablename__ = "support_notification_deliveries"
    __table_args__ = (
        UniqueConstraint("entry_id", "recipient_role", name="uq_support_notification_role"),
        Index("ix_support_delivery_due", "status", "next_attempt_at"),
        Index("ix_support_delivery_ticket", "ticket_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    ticket_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_tickets.id", ondelete="CASCADE")
    )
    entry_id: Mapped[str | None] = mapped_column(
        ForeignKey("support_entries.id", ondelete="CASCADE")
    )
    recipient_role: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    recipient_open_id: Mapped[str | None] = mapped_column(String(128))
    config_revision: Mapped[int | None] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(String(36))
    message_id: Mapped[str | None] = mapped_column(String(128))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(String(512))
    automatic_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attempts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupportAgentToken(Base):
    __tablename__ = "support_agent_tokens"
    __table_args__ = (
        CheckConstraint("access_scope IN ('selected','all')", name="ck_support_agent_scope"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    permission: Mapped[str] = mapped_column(String(8), default="read")
    access_scope: Mapped[str] = mapped_column(String(16), default="selected")
    ticket_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
