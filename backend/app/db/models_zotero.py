"""Per-member Zotero settings and export receipts."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ZoteroSetting(Base):
    __tablename__ = "zotero_settings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    member_profile_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True, unique=True
    )
    default_collection_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    destination_library: Mapped[str | None] = mapped_column(String(160))
    auto_export_must_read: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    local_server_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    local_api_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ZoteroExport(Base):
    __tablename__ = "zotero_exports"
    __table_args__ = (
        CheckConstraint("mode IN ('local', 'web')", name="ck_zotero_export_mode"),
        CheckConstraint("trigger IN ('manual', 'auto')", name="ck_zotero_export_trigger"),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed')",
            name="ck_zotero_export_status",
        ),
        Index(
            "uq_zotero_export_member_idem",
            "member_profile_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_zotero_exports_member_dedupe", "member_profile_id", "dedupe_key"),
        Index("ix_zotero_exports_member_paper", "member_profile_id", "paper_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    member_profile_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    paper_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("papers.id", ondelete="CASCADE"), index=True
    )
    mode: Mapped[str] = mapped_column(String(16))
    library_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    collection_key: Mapped[str] = mapped_column(String(64))
    collection_path: Mapped[str] = mapped_column(String(512), default="", server_default="")
    trigger: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(128), index=True)
    note_version: Mapped[str] = mapped_column(String(64), default="v1", server_default="v1")
    note_html: Mapped[str | None] = mapped_column(Text)
    note_context: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    recommendation_note_html: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(16), default="queued", server_default="queued", index=True
    )
    item_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recommendation_note_key: Mapped[str | None] = mapped_column(String(64))
    pdf_status: Mapped[str | None] = mapped_column(String(16))
    pdf_attachment_key: Mapped[str | None] = mapped_column(String(64))
    pdf_md5: Mapped[str | None] = mapped_column(String(32))
    pdf_detail: Mapped[str | None] = mapped_column(Text)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    feedback_recorded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
