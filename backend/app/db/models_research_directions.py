"""Research-direction tables for the personal academic profile feature.

Imported by app.db.models at the end of the file so Alembic's target_metadata
sees every table while models.py stays the single import surface.  The tables
intentionally live outside MemberProfile: the PRD forbids a second profile
master table, and the profile is an aggregate over confirmed, immutable
direction versions.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# Editable state of the draft. Whether a direction has an active version is
# stored separately (active_version_id) per PRD 2.8.
DRAFT_STATUS_DRAFT = "draft"
DRAFT_STATUS_GENERATING = "generating"
DRAFT_STATUS_READY = "ready"
DRAFT_STATUS_FAILED = "failed"

RELATION_PRIMARY = "primary"
RELATION_FOCUS = "focus"

PARSE_PENDING = "pending"
PARSE_RESOLVED = "resolved"
PARSE_AMBIGUOUS = "ambiguous"
PARSE_FAILED = "failed"
PARSE_USER_ONLY = "user_only"

TASK_QUEUED = "queued"
TASK_RUNNING = "running"
TASK_SUCCEEDED = "succeeded"
TASK_FAILED = "failed"
TASK_EXPIRED = "expired"


class ResearchDirection(Base):
    """One research interest owned by a portal account (PRD 3.8)."""

    __tablename__ = "research_directions"
    __table_args__ = (
        Index("ix_research_directions_owner_archived", "owner_account_id", "archived_at"),
        # At most one active primary direction per account. The flag is kept in
        # sync with the active version inside the confirmation transaction; the
        # partial unique index is the database-level backstop (3.8, AC08).
        Index(
            "uq_research_directions_active_primary",
            "owner_account_id",
            unique=True,
            postgresql_where=text("is_active_primary"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_account_id: Mapped[int] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Draft payload: name, description, relation_type, excluded_topics,
    # structured description, source markers, generated_revision.
    draft_payload: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    draft_revision: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    draft_status: Mapped[str] = mapped_column(
        String(20), default=DRAFT_STATUS_DRAFT, server_default=DRAFT_STATUS_DRAFT
    )
    draft_material_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    generated_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Deliberately not a FK: directions <-> versions would be circular.
    active_version_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    is_active_primary: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class ResearchDirectionVersion(Base):
    """Immutable confirmed version (PRD 2.7, 3.8)."""

    __tablename__ = "research_direction_versions"
    __table_args__ = (
        UniqueConstraint("direction_id", "version_no", name="uq_direction_version_no"),
        CheckConstraint("version_no > 0", name="ck_direction_version_no_positive"),
        CheckConstraint(
            "relation_type IN ('primary', 'focus')", name="ck_direction_version_relation"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("research_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    relation_type: Mapped[str] = mapped_column(String(10), nullable=False)
    raw_input: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    structured: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    excluded_topics: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    material_snapshot: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    source_markers: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    generation_meta: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    confirmed_by_account_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class DirectionPaperReference(Base):
    """Representative paper attached to a draft revision or a sealed version."""

    __tablename__ = "direction_paper_references"
    __table_args__ = (
        UniqueConstraint("scope_key", "dedupe_key", name="uq_direction_paper_scope_dedupe"),
        CheckConstraint(
            "draft_revision IS NOT NULL OR version_id IS NOT NULL",
            name="ck_direction_paper_scope",
        ),
        CheckConstraint(
            "parse_status IN ('pending', 'resolved', 'ambiguous', 'failed', 'user_only')",
            name="ck_direction_paper_parse_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("research_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # A row belongs either to one draft revision or to one sealed version.
    draft_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    version_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_direction_versions.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    paper_id: Mapped[int | None] = mapped_column(
        ForeignKey("papers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    input_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    reference_role: Mapped[str] = mapped_column(String(16), server_default="representative")
    raw_input: Mapped[str] = mapped_column(Text, default="", server_default="")
    canonical_doi: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    canonical_arxiv: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    authors: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    abstract: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    material_level: Mapped[str] = mapped_column(
        String(20), default="title_only", server_default="title_only"
    )
    parse_status: Mapped[str] = mapped_column(
        String(20), default=PARSE_PENDING, server_default=PARSE_PENDING
    )
    parse_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    candidates: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    private_file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    user_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class DirectionFile(Base):
    """Private uploaded PDF; bytes expire after the retention window (3.11)."""

    __tablename__ = "direction_files"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_account_id: Mapped[int] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    mime: Mapped[str] = mapped_column(
        String(100), default="application/pdf", server_default="application/pdf"
    )
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    original_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DirectionRevisionEvent(Base):
    """Audit trail shown to the owner (PRD 2.9, 3.8)."""

    __tablename__ = "direction_revision_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("research_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    actor_account_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    from_version_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_version_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class DirectionGenerationTask(Base):
    """Async AI generation task bound to one draft revision and material hash."""

    __tablename__ = "direction_generation_tasks"
    __table_args__ = (
        # One in-flight task per (direction, input hash): repeated clicks reuse it.
        Index(
            "uq_direction_task_inflight",
            "direction_id",
            "input_hash",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("research_directions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    owner_account_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    input_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=TASK_QUEUED, server_default=TASK_QUEUED)
    phase: Mapped[str] = mapped_column(String(30), default="queued", server_default="queued")
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[str] = mapped_column(
        String(20), default="rd-v1", server_default="rd-v1"
    )
    result: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    result_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PaperMatchDirection(Base):
    """Per-direction evidence snapshot attached to one PaperMatch (3.7, 3.8)."""

    __tablename__ = "paper_match_directions"
    __table_args__ = (
        UniqueConstraint("match_id", "direction_id", name="uq_paper_match_direction"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    match_id: Mapped[int] = mapped_column(
        ForeignKey("paper_matches.id", ondelete="CASCADE"), index=True, nullable=False
    )
    direction_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    direction_version_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    direction_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    score: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hit_concepts: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
