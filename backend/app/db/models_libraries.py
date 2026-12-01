"""Topic resources and lab membership: independent permission boundaries."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class LabDirectionMembership(Base):
    __tablename__ = "lab_direction_memberships"
    __table_args__ = (UniqueConstraint("direction_id", "account_id", name="uq_lab_membership"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("lab_directions.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="CASCADE"), index=True
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabDirectionProfileVersion(Base):
    __tablename__ = "lab_direction_profile_versions"
    __table_args__ = (UniqueConstraint("direction_id", "version", name="uq_lab_profile_version"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    direction_id: Mapped[int] = mapped_column(
        ForeignKey("lab_directions.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    source_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    overrides: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    materials: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    coverage: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TopicKnowledgeVersion(Base):
    __tablename__ = "topic_knowledge_versions"
    __table_args__ = (UniqueConstraint("kb_id", "version", name="uq_topic_kb_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    kb_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    report_generation: Mapped[int] = mapped_column(Integer)
    source_hash: Mapped[str] = mapped_column(String(64))
    sources: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    report_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TopicKnowledgeResource(Base):
    __tablename__ = "topic_knowledge_resources"
    __table_args__ = (UniqueConstraint("version_id", "source_id", name="uq_topic_kb_resource"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    version_id: Mapped[str] = mapped_column(
        ForeignKey("topic_knowledge_versions.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20), default="article")
    title: Mapped[str] = mapped_column(String(1000))
    url: Mapped[str] = mapped_column(Text, default="")
    final_url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    content: Mapped[str] = mapped_column(Text, default="")
    segments: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    metadata_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    storage_key: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    file_format: Mapped[str | None] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TopicKnowledgeAnswer(Base):
    __tablename__ = "topic_knowledge_answers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    version_id: Mapped[str] = mapped_column(
        ForeignKey("topic_knowledge_versions.id", ondelete="CASCADE"), index=True
    )
    actor_key: Mapped[str] = mapped_column(String(160), index=True)
    question: Mapped[str] = mapped_column(String(500))
    answer: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    insufficient_evidence: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TopicImportJob(Base):
    __tablename__ = "topic_import_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    actor_key: Mapped[str] = mapped_column(String(160), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    format: Mapped[str] = mapped_column(String(30))
    items: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    errors: Mapped[list[str]] = mapped_column(JSONB, default=list)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
