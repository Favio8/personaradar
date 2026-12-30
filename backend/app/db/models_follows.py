"""Followed authors/venues/sources and per-person subscriptions (M1 schema).

The tables are global entities plus per-open_id follows so the same follow
survives across chats and can later be submitted for group-level approval.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class FollowedEntity(Base):
    __tablename__ = "followed_entities"
    __table_args__ = (
        UniqueConstraint("kind", "canonical_key", name="uq_followed_entity_kind_key"),
        CheckConstraint(
            "kind IN ('author', 'venue', 'source')",
            name="ck_followed_entities_kind",
        ),
        CheckConstraint(
            "status IN ('active', 'archived')",
            name="ck_followed_entities_status",
        ),
        Index("ix_followed_entities_kind_status", "kind", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(20))
    canonical_key: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(255))
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    metadata_json: Mapped[dict[str, object]] = mapped_column(
        "metadata", JSONB, default=dict, server_default="{}"
    )
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    created_by_open_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class MemberFollow(Base):
    __tablename__ = "member_follows"
    __table_args__ = (
        UniqueConstraint("open_id", "entity_id", name="uq_member_follow_entity"),
        CheckConstraint(
            "source IN ('self', 'migrated', 'group')",
            name="ck_member_follows_source",
        ),
        Index("ix_member_follows_open_id_enabled", "open_id", "enabled"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    open_id: Mapped[str] = mapped_column(String(128))
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("followed_entities.id", ondelete="CASCADE"), index=True
    )
    weight: Mapped[float] = mapped_column(Float, default=1.0, server_default="1.0")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    source: Mapped[str] = mapped_column(String(20), default="self", server_default="self")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class FollowSubmission(Base):
    __tablename__ = "follow_submissions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_follow_submissions_status",
        ),
        Index("ix_follow_submissions_chat_status", "chat_id", "status"),
        Index(
            "uq_follow_submission_pending",
            "chat_id",
            "entity_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="CASCADE"), index=True
    )
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("followed_entities.id", ondelete="CASCADE"), index=True
    )
    requested_by_open_id: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewer_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    review_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class FollowGroupBinding(Base):
    __tablename__ = "follow_group_bindings"
    __table_args__ = (
        UniqueConstraint("chat_id", "entity_id", name="uq_follow_group_binding"),
        Index("ix_follow_group_bindings_chat_id", "chat_id"),
        Index("ix_follow_group_bindings_entity_id", "entity_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="CASCADE")
    )
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("followed_entities.id", ondelete="CASCADE")
    )
    approved_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class MemberPaperSourcePref(Base):
    __tablename__ = "member_paper_source_prefs"
    __table_args__ = (
        UniqueConstraint("open_id", "source", name="uq_member_paper_source_pref"),
        CheckConstraint(
            "source IN ('arxiv', 'semantic_scholar', 'pubmed', 'openalex')",
            name="ck_member_paper_source_pref_source",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    open_id: Mapped[str] = mapped_column(String(128), index=True)
    source: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class WebSourceWatch(Base):
    __tablename__ = "web_source_watches"
    __table_args__ = (
        UniqueConstraint("entity_id", name="uq_web_source_watch_entity"),
        UniqueConstraint("feed_id", name="uq_web_source_watch_feed"),
        Index("ix_web_source_watches_enabled_checked", "enabled", "last_checked_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("followed_entities.id", ondelete="CASCADE")
    )
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("news_feeds.id", ondelete="CASCADE")
    )
    url: Mapped[str] = mapped_column(String(1000))
    last_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
