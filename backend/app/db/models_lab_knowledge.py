"""Versioned research findings backed by shared direction materials."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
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


class LabKnowledgeEntry(Base):
    __tablename__ = "lab_knowledge_entries"
    __table_args__ = (UniqueConstraint("direction_id", "request_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    direction_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("lab_directions.id", ondelete="CASCADE"), index=True
    )
    request_key: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LabKnowledgeVersion(Base):
    __tablename__ = "lab_knowledge_versions"
    __table_args__ = (
        UniqueConstraint("entry_id", "number"),
        UniqueConstraint("entry_id", "request_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    entry_id: Mapped[str] = mapped_column(
        ForeignKey("lab_knowledge_entries.id", ondelete="CASCADE")
    )
    number: Mapped[int] = mapped_column(Integer)
    request_key: Mapped[str] = mapped_column(String(80))
    requester_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL")
    )
    question: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True)
    sources: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    evidence: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    content: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    usage: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    published_by: Mapped[int | None] = mapped_column(
        ForeignKey("member_accounts.id", ondelete="SET NULL")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
