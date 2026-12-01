"""Lab-wide direction catalog and shared academic materials (PRD 2026-10-20).

Imported at the end of app.db.models so Alembic sees the tables. These tables
are deliberately independent from the personal research-direction model: the
latter is a recommendation profile, while this catalog is a shared, long-lived
library owned by the lab.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

DIRECTION_PENDING = "pending"
DIRECTION_ACTIVE = "active"
DIRECTION_REJECTED = "rejected"
DIRECTION_WITHDRAWN = "withdrawn"
DIRECTION_ARCHIVED = "archived"

KIND_PAPER = "paper"
KIND_BLOG = "blog"
KIND_NEWS = "news"
KIND_REPORT = "report"
KIND_OTHER = "other"

SOURCE_PDF_UPLOAD = "pdf_upload"
SOURCE_URL = "url"
SOURCE_MANUAL = "manual"
SOURCE_LIBRARY = "library"

PROCESSING_UPLOADED = "uploaded"
PROCESSING_EXTRACTING = "extracting"
PROCESSING_READY = "ready"
PROCESSING_FAILED = "failed"

AI_PENDING = "pending"
AI_RUNNING = "running"
AI_SUCCEEDED = "succeeded"
AI_FAILED = "failed"
AI_SKIPPED = "skipped"

ACTOR_ADMIN = "admin"
ACTOR_MEMBER = "member"
ACTOR_SYSTEM = "system"


class LabDirection(Base):
    """A lab-level research direction with one accountable owner."""

    __tablename__ = "lab_directions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'active', 'rejected', 'withdrawn', 'archived')",
            name="ck_lab_directions_status",
        ),
        # Only live directions reserve a name; rejected/withdrawn names may be
        # submitted again after review.
        Index(
            "uq_lab_directions_live_name",
            "name_key",
            unique=True,
            postgresql_where=text("status IN ('pending', 'active')"),
        ),
        Index("ix_lab_directions_status_updated", "status", "updated_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_key: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    profile_status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    profile_input_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")
    profile_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    profile_overrides: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    status: Mapped[str] = mapped_column(
        String(20), default=DIRECTION_PENDING, server_default=DIRECTION_PENDING, nullable=False
    )
    # The PhD owner is required before a direction becomes active. The account
    # may be deleted later, so the FK is SET NULL rather than CASCADE.
    owner_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    created_by_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class LabDirectionMaterial(Base):
    """One paper, blog, news item, report or other item in a direction."""

    __tablename__ = "lab_direction_materials"
    __table_args__ = (
        # Only live rows reserve a dedupe key, so a removed material can be
        # added again before its file is physically cleaned up.
        Index(
            "uq_lab_material_direction_dedupe",
            "direction_id",
            "dedupe_key",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
        CheckConstraint(
            "kind IN ('paper', 'blog', 'news', 'report', 'other')",
            name="ck_lab_materials_kind",
        ),
        CheckConstraint(
            "source_kind IN ('pdf_upload', 'url', 'manual', 'library')",
            name="ck_lab_materials_source",
        ),
        CheckConstraint(
            "processing_status IN ('uploaded', 'extracting', 'ready', 'failed')",
            name="ck_lab_materials_processing",
        ),
        CheckConstraint(
            "ai_status IN ('pending', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_lab_materials_ai_status",
        ),
        Index(
            "ix_lab_materials_direction_created",
            "direction_id",
            "removed_at",
            "created_at",
        ),
        Index("ix_lab_materials_direction_status", "direction_id", "processing_status"),
        Index("ix_lab_materials_direction_kind", "direction_id", "kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("lab_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    kind: Mapped[str] = mapped_column(
        String(20), default=KIND_PAPER, server_default=KIND_PAPER, nullable=False
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    authors: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    venue: Mapped[str | None] = mapped_column(String(255), nullable=True)
    doi: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    arxiv_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    abstract: Mapped[str | None] = mapped_column(Text, nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_zh: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    source_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    processing_status: Mapped[str] = mapped_column(
        String(20), default=PROCESSING_UPLOADED, server_default=PROCESSING_UPLOADED, nullable=False
    )
    ai_status: Mapped[str] = mapped_column(
        String(20), default=AI_PENDING, server_default=AI_PENDING, nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    duplicate_of_material_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    paper_id: Mapped[int | None] = mapped_column(
        ForeignKey("papers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Deliberately not a FK: materials and files reference each other, and both
    # sides are nullable so the first insert never deadlocks on a cycle.
    file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    contributed_by_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    extracted_payload: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    ai_meta: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_by_account_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class LabMaterialFile(Base):
    """Permanent PDF bytes for a shared material (not the 24h private store)."""

    __tablename__ = "lab_material_files"
    __table_args__ = (
        # A soft-deleted file must not block re-uploading the same bytes.
        Index(
            "uq_lab_material_file_direction_sha",
            "direction_id",
            "sha256",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    material_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("lab_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mime: Mapped[str] = mapped_column(
        String(100), default="application/pdf", server_default="application/pdf", nullable=False
    )
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    original_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uploaded_by_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabDirectionEvent(Base):
    """Append-only event trail for directions and their materials."""

    __tablename__ = "lab_direction_events"
    __table_args__ = (
        Index("ix_lab_direction_events_direction_created", "direction_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("lab_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    material_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    actor_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_account_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    actor_admin_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
