"""Audit tables for the one-time profile merge (M3)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MemberProfileMergeArchive(Base):
    __tablename__ = "member_profile_merge_archive"
    __table_args__ = (
        Index("ix_member_profile_merge_archive_open_id", "open_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    open_id: Mapped[str] = mapped_column(String(128))
    kept_profile_id: Mapped[int] = mapped_column(BigInteger)
    profiles_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB)
    downstream_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB)
    moved_counts: Mapped[dict[str, object]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class MemberProfileMergeMap(Base):
    __tablename__ = "member_profile_merge_map"

    old_profile_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    new_profile_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
