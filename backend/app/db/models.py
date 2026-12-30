from datetime import date, datetime, time
from enum import StrEnum
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class FeishuChat(TimestampMixin, Base):
    __tablename__ = "feishu_chats"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    chat_name: Mapped[str | None] = mapped_column(String(255))
    tenant_key: Mapped[str | None] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai")
    push_time: Mapped[time] = mapped_column(Time, default=time(hour=14))
    news_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    news_push_time: Mapped[time] = mapped_column(Time, default=time(hour=10))
    push_config: Mapped[dict[str, object] | None] = mapped_column(
        JSONB, nullable=True, server_default="{}"
    )
    # Group-level research DNA: keywords, arxiv_categories, sources, template_id.
    direction_config: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )


class MemberProfile(TimestampMixin, Base):
    __tablename__ = "member_profiles"
    __table_args__ = (Index("uq_member_profiles_open_id", "open_id", unique=True),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Migration-only hint for the person's original chat. Runtime code must use
    # member_chat_subscriptions for group membership; this column is not a
    # group filter once profiles become one-row-per-open_id.
    primary_chat_id: Mapped[str | None] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="SET NULL"), nullable=True, index=True
    )
    open_id: Mapped[str] = mapped_column(String(128))
    classic_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    user_id: Mapped[str | None] = mapped_column(String(128))
    name: Mapped[str | None] = mapped_column(String(255))
    research_direction: Mapped[str] = mapped_column(Text, default="", server_default="")
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    negative_keywords: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    profile_data: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    explore_config: Mapped[dict[str, object] | None] = mapped_column(
        JSONB, nullable=True, server_default="{}"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class MemberChatSubscription(TimestampMixin, Base):
    """Person × chat membership; replaces chat_id as the runtime group roster."""

    __tablename__ = "member_chat_subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "chat_id", "member_profile_id", name="uq_member_chat_subscription"
        ),
        CheckConstraint(
            "source IN ('feishu_sync', 'message', 'admin', 'migration')",
            name="ck_member_chat_subscription_source",
        ),
        Index("ix_member_chat_subscriptions_member_profile_id", "member_profile_id"),
        Index("ix_member_chat_subscriptions_chat_enabled", "chat_id", "enabled"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="CASCADE")
    )
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    source: Mapped[str] = mapped_column(
        String(20), default="feishu_sync", server_default="feishu_sync"
    )
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProfileEvent(Base):
    __tablename__ = "profile_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class Paper(Base):
    __tablename__ = "papers"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_paper_source_external"),
        Index("ix_papers_authors_norm", "authors_norm", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32), default="arxiv", index=True)
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(Text)
    abstract: Mapped[str] = mapped_column(Text)
    authors: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    authors_norm: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    venue_key: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    url: Mapped[str] = mapped_column(Text)
    pdf_url: Mapped[str | None] = mapped_column(Text)
    doi: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    categories: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    raw: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaperSummary(Base):
    __tablename__ = "paper_summaries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    paper_id: Mapped[int] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), unique=True, index=True
    )
    summary_zh: Mapped[str] = mapped_column(Text)
    contributions: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    method: Mapped[str] = mapped_column(Text, default="", server_default="")
    limitations: Mapped[str] = mapped_column(Text, default="", server_default="")
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    model: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaperMatch(Base):
    __tablename__ = "paper_matches"
    combined_evidence: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    __table_args__ = (
        UniqueConstraint("paper_id", "member_profile_id", name="uq_paper_member_match"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    evidence_chat_id: Mapped[str | None] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="SET NULL"), nullable=True
    )
    score: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    matched_keywords: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    match_type: Mapped[str] = mapped_column(String(20), default="precise", server_default="precise")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class JobRun(Base):
    __tablename__ = "job_runs"
    __table_args__ = (
        UniqueConstraint("chat_id", "kind", "scheduled_for", name="uq_job_chat_kind_scheduled_for"),
        Index("ix_job_runs_chat_kind_status", "chat_id", "kind", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    kind: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(
        String(20),
        default=JobStatus.PENDING.value,
        server_default=JobStatus.PENDING.value,
        index=True,
    )
    chat_id: Mapped[str | None] = mapped_column(String(128), index=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    digest_date: Mapped[date | None] = mapped_column(Date, index=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    progress: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    parameters: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    result: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class PushLog(Base):
    __tablename__ = "push_logs"
    __table_args__ = (
        UniqueConstraint("job_id", "chat_id", "paper_id", name="uq_push_job_chat_paper"),
        Index("ix_push_logs_chat_channel_pushed", "chat_id", "channel", "pushed_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str | None] = mapped_column(ForeignKey("job_runs.id", ondelete="SET NULL"))
    message_id: Mapped[str | None] = mapped_column(String(128))
    pushed_to_open_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    channel: Mapped[str] = mapped_column(
        String(20), default="digest", server_default="digest", index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", index=True
    )
    error: Mapped[str | None] = mapped_column(Text)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class JobPaper(Base):
    __tablename__ = "job_papers"
    __table_args__ = (UniqueConstraint("job_id", "paper_id", name="uq_job_paper"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("job_runs.id", ondelete="CASCADE"), index=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", index=True
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(64), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemberDigestRun(Base):
    __tablename__ = "member_digest_runs"
    __table_args__ = (UniqueConstraint("job_id", "member_profile_id", name="uq_digest_job_member"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("job_runs.id", ondelete="CASCADE"), index=True)
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    digest_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", index=True
    )
    profile_snapshot: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    candidate_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    selected_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemberRecommendation(Base):
    __tablename__ = "member_recommendations"
    combined_evidence: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    __table_args__ = (
        UniqueConstraint(
            "chat_id",
            "member_profile_id",
            "paper_id",
            name="uq_member_recommended_paper_chat",
        ),
        Index(
            "ix_member_rec_channel_pushed",
            "member_profile_id",
            "channel",
            "status",
            "pushed_at",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    digest_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("member_digest_runs.id", ondelete="SET NULL"), index=True
    )
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("job_runs.id", ondelete="SET NULL"), index=True
    )
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    content_lane: Mapped[str] = mapped_column(String(16), default="recent", server_default="recent")
    review_id: Mapped[str | None] = mapped_column(
        ForeignKey("paper_reviews.id", ondelete="SET NULL"), nullable=True, index=True
    )
    classic_week: Mapped[date | None] = mapped_column(Date, nullable=True)
    score: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    direction_evidence: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    rank: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(
        String(20), default="digest", server_default="digest", index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default="selected", server_default="selected", index=True
    )
    recommended_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    feedback: Mapped[str | None] = mapped_column(String(20), nullable=True)


class MemberFeedback(Base):
    __tablename__ = "member_feedback"
    __table_args__ = (
        UniqueConstraint(
            "member_profile_id", "paper_id", "action", name="uq_feedback_member_paper_action"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[str | None] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="SET NULL"), nullable=True, index=True
    )
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(20))
    source_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("job_runs.id", ondelete="SET NULL"), nullable=True
    )
    card_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class MemberBookmark(Base):
    __tablename__ = "member_bookmarks"

    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    paper_id: Mapped[int] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaperComment(TimestampMixin, Base):
    """Free-text review of a pushed paper, shared within the research group.

    ``content`` is the member's original text and is never overwritten by
    analysis results; ``topics`` / ``sentiment`` are derived fields backfilled
    asynchronously (LLM extraction with a rule-based fallback).
    """

    __tablename__ = "paper_comments"
    __table_args__ = (
        Index("ix_paper_comments_created_at", "created_at"),
        Index("ix_paper_comments_paper_chat", "paper_id", "chat_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[str] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="CASCADE"), index=True
    )
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(Text)
    sentiment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    topics: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    analysis_status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default="pending"
    )


class NightQueue(Base):
    __tablename__ = "night_queue"
    __table_args__ = (Index("ix_night_queue_due", "scheduled_at", "sent_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[str | None] = mapped_column(
        ForeignKey("job_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    message_type: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DigestMetrics(Base):
    __tablename__ = "digest_metrics"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("job_runs.id", ondelete="CASCADE"), unique=True, index=True
    )
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    digest_date: Mapped[date] = mapped_column(Date, index=True)
    eligible_members: Mapped[int] = mapped_column(Integer, default=0)
    covered_members: Mapped[int] = mapped_column(Integer, default=0)
    explore_impressions: Mapped[int] = mapped_column(Integer, default=0)
    llm_total: Mapped[int] = mapped_column(Integer, default=0)
    llm_failures: Mapped[int] = mapped_column(Integer, default=0)
    model_in_use: Mapped[str] = mapped_column(String(64), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AlertRecord(Base):
    __tablename__ = "alert_records"
    __table_args__ = (UniqueConstraint("kind", "digest_date", name="uq_alert_kind_date"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # coverage_drop | llm_failure_spike
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # warning | critical
    severity: Mapped[str] = mapped_column(String(16))
    digest_date: Mapped[date] = mapped_column(Date, index=True)
    chat_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    metric_value: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    message: Mapped[str] = mapped_column(Text)
    notified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SupervisorWeeklyReport(Base):
    __tablename__ = "supervisor_weekly_reports"
    __table_args__ = (UniqueConstraint("chat_id", "week_start", name="uq_weekly_report_chat_week"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(
        ForeignKey("feishu_chats.chat_id", ondelete="CASCADE"), index=True
    )
    week_start: Mapped[date] = mapped_column(Date, index=True)
    week_end: Mapped[date] = mapped_column(Date)
    report_data: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DesktopNotice(Base):
    __tablename__ = "desktop_notices"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dedupe_key: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(String(360))
    items: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    desktop_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    desktop_lease_token: Mapped[str | None] = mapped_column(String(32))
    desktop_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DesktopReadingState(Base):
    __tablename__ = "desktop_reading_states"

    kind: Mapped[str] = mapped_column(String(12), primary_key=True)
    identity: Mapped[str] = mapped_column(String(64), primary_key=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    feedback: Mapped[str | None] = mapped_column(String(12))


class DesktopNewsTopic(Base):
    __tablename__ = "desktop_news_topics"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    label: Mapped[str] = mapped_column(String(120))
    preference: Mapped[str] = mapped_column(String(12))


class DesktopPaperAnalysis(Base):
    __tablename__ = "desktop_paper_analyses"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class NewsFeed(TimestampMixin, Base):
    __tablename__ = "news_feeds"
    __table_args__ = (
        CheckConstraint("fetch_failures >= 0", name="ck_news_feeds_fetch_failures_nonneg"),
        CheckConstraint(
            "visibility IN ('official', 'private', 'group')",
            name="ck_news_feeds_visibility",
        ),
        Index("ix_news_feeds_next_fetch_at", "next_fetch_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(1000), unique=True, index=True)
    homepage: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    source_kind: Mapped[str] = mapped_column(
        String(32), default="official_rss", server_default="official_rss"
    )
    owner_open_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    visibility: Mapped[str] = mapped_column(
        String(20), default="official", server_default="official", index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    etag: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_fetch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    desktop_baseline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetch_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class NewsItem(Base):
    __tablename__ = "news_items"
    __table_args__ = (UniqueConstraint("feed_id", "external_id", name="uq_news_feed_external"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("news_feeds.id", ondelete="CASCADE"), index=True
    )
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    summary_zh: Mapped[str] = mapped_column(Text, default="", server_default="")
    url: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(255), default="", server_default="")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    raw: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    original_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    desktop_key: Mapped[str | None] = mapped_column(String(64), index=True)
    event_fact_id: Mapped[str | None] = mapped_column(
        ForeignKey("content_facts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    hot_processed_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class NewsMatch(Base):
    __tablename__ = "news_matches"
    combined_evidence: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'")
    )
    __table_args__ = (
        UniqueConstraint("news_item_id", "member_profile_id", name="uq_news_item_member_match"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    news_item_id: Mapped[int] = mapped_column(
        ForeignKey("news_items.id", ondelete="CASCADE"), index=True
    )
    member_profile_id: Mapped[int] = mapped_column(
        ForeignKey("member_profiles.id", ondelete="CASCADE"), index=True
    )
    score: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    matched_keywords: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class NewsPushLog(Base):
    __tablename__ = "news_push_logs"
    __table_args__ = (
        UniqueConstraint("job_id", "chat_id", "news_item_id", name="uq_news_push_job_chat_item"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    news_item_id: Mapped[int] = mapped_column(
        ForeignKey("news_items.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[str | None] = mapped_column(ForeignKey("job_runs.id", ondelete="SET NULL"))
    message_id: Mapped[str | None] = mapped_column(String(128))
    pushed_to_open_ids: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", index=True
    )
    error: Mapped[str | None] = mapped_column(Text)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    presentation: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MemberNewsFeedPref(Base):
    """Per-person RSS subscription. Any row means the member customized defaults."""

    __tablename__ = "member_news_feed_prefs"
    __table_args__ = (UniqueConstraint("open_id", "feed_id", name="uq_member_news_feed_pref"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    open_id: Mapped[str] = mapped_column(String(128), index=True)
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("news_feeds.id", ondelete="CASCADE"), index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    customized_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CommandLog(Base):
    __tablename__ = "command_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    chat_id: Mapped[str] = mapped_column(String(128), index=True)
    open_id: Mapped[str] = mapped_column(String(128), index=True)
    command: Mapped[str] = mapped_column(String(64))
    raw_message: Mapped[str] = mapped_column(Text)
    response: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="received", server_default="received")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AdminUser(TimestampMixin, Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text)
    token_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemberAccount(TimestampMixin, Base):
    """Pre-provisioned portal account for a group member.

    ``username`` is the student ID assigned by the admin; ``open_id`` binds the
    account to a Feishu person so every ``MemberProfile`` across chats is
    aggregated automatically.
    """

    __tablename__ = "member_accounts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text)
    open_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(255))
    token_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TopicReport(TimestampMixin, Base):
    __tablename__ = "topic_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_key: Mapped[str] = mapped_column(String(160), index=True)
    owner_name: Mapped[str] = mapped_column(String(255))
    topic: Mapped[str] = mapped_column(String(200))
    instructions: Mapped[str] = mapped_column(Text)
    source_types: Mapped[list[str]] = mapped_column(JSONB)
    mode: Mapped[str] = mapped_column(String(16), default="web", server_default="web")
    academic_config: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    coverage: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(100), default="等待调研")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    search_diagnostics: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    queries: Mapped[list[str]] = mapped_column(JSONB, default=list)
    sources: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)
    report: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    warnings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    generation: Mapped[int] = mapped_column(Integer, default=1)


class TopicDelivery(TimestampMixin, Base):
    __tablename__ = "topic_deliveries"
    __table_args__ = (
        UniqueConstraint("report_id", "target_type", "target_id", name="uq_topic_delivery_target"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    report_id: Mapped[str] = mapped_column(
        ForeignKey("topic_reports.id", ondelete="CASCADE"), index=True
    )
    target_type: Mapped[str] = mapped_column(String(10))
    target_id: Mapped[str] = mapped_column(String(128))
    target_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    message_id: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    generation: Mapped[int] = mapped_column(Integer, default=1)


class TopicDiscussion(TimestampMixin, Base):
    __tablename__ = "topic_discussions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    report_id: Mapped[str] = mapped_column(
        ForeignKey("topic_reports.id", ondelete="CASCADE"), index=True
    )
    author_key: Mapped[str] = mapped_column(String(160))
    author_name: Mapped[str] = mapped_column(String(255))
    author_role: Mapped[str] = mapped_column(String(10))
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("topic_discussions.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    answer: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="completed", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    generation: Mapped[int] = mapped_column(Integer, default=1)


class KnowledgeBase(TimestampMixin, Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (UniqueConstraint("report_id", name="uq_knowledge_base_report"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    report_id: Mapped[str] = mapped_column(
        ForeignKey("topic_reports.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(255), default="", server_default="")
    status: Mapped[str] = mapped_column(String(20), default="ready", server_default="ready")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class KbEntry(TimestampMixin, Base):
    __tablename__ = "kb_entries"
    __table_args__ = (Index("ix_kb_entries_kb_category", "kb_id", "category"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    kb_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(30), default="concept", server_default="concept")
    question: Mapped[str] = mapped_column(Text)
    short_answer: Mapped[str] = mapped_column(Text, default="", server_default="")
    answer_md: Mapped[str] = mapped_column(Text, default="", server_default="")
    citations: Mapped[list[int]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    confidence: Mapped[str] = mapped_column(String(10), default="medium", server_default="medium")
    status: Mapped[str] = mapped_column(String(20), default="ready", server_default="ready")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class SourceNotice(TimestampMixin, Base):
    """Known correction or withdrawal for an upstream item or story."""

    __tablename__ = "source_notices"
    __table_args__ = (
        UniqueConstraint(
            "provider", "external_kind", "external_id", name="uq_source_notice_identity"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    provider: Mapped[str] = mapped_column(String(32))
    external_kind: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(16))
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    reference_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_key: Mapped[str] = mapped_column(String(160), default="", server_default="")


class ContentEvent(TimestampMixin, Base):
    __tablename__ = "content_events"
    __table_args__ = (
        UniqueConstraint("external_namespace", "external_id", name="uq_content_event_external"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    external_namespace: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title: Mapped[str] = mapped_column(Text, default="", server_default="")
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ContentFact(TimestampMixin, Base):
    __tablename__ = "content_facts"
    __table_args__ = (
        UniqueConstraint("event_id", "fingerprint", name="uq_content_fact_fingerprint"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    event_id: Mapped[str] = mapped_column(
        ForeignKey("content_events.id", ondelete="CASCADE"), index=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64))
    facts: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    rule_version: Mapped[str] = mapped_column(String(64), default="", server_default="")


class ContentIdentity(Base):
    __tablename__ = "content_identities"
    __table_args__ = (UniqueConstraint("namespace", "identity_hash", name="uq_content_identity"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    namespace: Mapped[str] = mapped_column(String(32))
    identity_hash: Mapped[str] = mapped_column(String(64))
    identity_value: Mapped[str] = mapped_column(Text)
    fact_id: Mapped[str] = mapped_column(
        ForeignKey("content_facts.id", ondelete="CASCADE"), index=True
    )
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PaidSearchReceipt(Base):
    __tablename__ = "paid_search_receipts"
    __table_args__ = (
        UniqueConstraint(
            "provider", "scope_kind", "report_key", "request_hash", name="uq_paid_search_receipt"
        ),
        Index("ix_paid_search_receipts_status_requested", "status", "requested_at"),
        CheckConstraint("reserved_credits >= 0", name="ck_paid_receipt_reserved_nonneg"),
        CheckConstraint(
            "actual_credits IS NULL OR actual_credits >= 0",
            name="ck_paid_receipt_actual_nonneg",
        ),
        CheckConstraint("reused_count >= 0", name="ck_paid_receipt_reused_nonneg"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    provider: Mapped[str] = mapped_column(String(32), default="tavily", server_default="tavily")
    report_id: Mapped[str | None] = mapped_column(
        ForeignKey("topic_reports.id", ondelete="SET NULL"), nullable=True, index=True
    )
    report_key: Mapped[str] = mapped_column(String(36), index=True)
    scope_kind: Mapped[str] = mapped_column(
        String(32), default="topic_report", server_default="topic_report", index=True
    )
    scope_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    request_hash: Mapped[str] = mapped_column(String(64))
    request_summary: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    status: Mapped[str] = mapped_column(String(20), index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    budget_date: Mapped[date] = mapped_column(Date, index=True)
    reserved_credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    actual_credits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_basis: Mapped[str] = mapped_column(String(16), default="unknown", server_default="unknown")
    response: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reused_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class PaidSearchDailyBudget(TimestampMixin, Base):
    __tablename__ = "paid_search_daily_budgets"
    __table_args__ = (
        UniqueConstraint("provider", "budget_date", name="uq_paid_search_budget_day"),
        CheckConstraint("limit_credits >= 0", name="ck_paid_budget_limit_nonneg"),
        CheckConstraint("reserved_credits >= 0", name="ck_paid_budget_reserved_nonneg"),
        CheckConstraint("settled_credits >= 0", name="ck_paid_budget_settled_nonneg"),
        CheckConstraint("unknown_credits >= 0", name="ck_paid_budget_unknown_nonneg"),
        CheckConstraint("request_count >= 0", name="ck_paid_budget_requests_nonneg"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(32))
    budget_date: Mapped[date] = mapped_column(Date, index=True)
    limit_credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reserved_credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    settled_credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unknown_credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    request_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    blocked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotObservation(TimestampMixin, Base):
    __tablename__ = "hot_observations"
    __table_args__ = (
        Index("ix_hot_observations_feed_source_at", "feed_id", "source_at"),
        Index("ix_hot_observations_fact_source_at", "fact_id", "source_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    news_item_id: Mapped[int] = mapped_column(
        ForeignKey("news_items.id", ondelete="CASCADE"), unique=True
    )
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("news_feeds.id", ondelete="CASCADE"), index=True
    )
    fact_id: Mapped[str | None] = mapped_column(
        ForeignKey("content_facts.id", ondelete="SET NULL"), nullable=True
    )
    canonical_key: Mapped[str] = mapped_column(String(64), default="", server_default="")
    publisher_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    category: Mapped[str] = mapped_column(String(32), default="other", server_default="other")
    source_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    time_basis: Mapped[str] = mapped_column(String(32), default="", server_default="")
    content_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")
    eligible: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    exclusion_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotPublisherFirstSeen(Base):
    __tablename__ = "hot_publisher_first_seen"
    __table_args__ = (
        UniqueConstraint(
            "event_id", "feed_id", "publisher_key", name="uq_hot_publisher_first_seen"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("content_events.id", ondelete="CASCADE"), index=True
    )
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("news_feeds.id", ondelete="CASCADE"), index=True
    )
    publisher_key: Mapped[str] = mapped_column(String(128))
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_source_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    bootstrap: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class HotFeedCheckpoint(Base):
    __tablename__ = "hot_feed_checkpoints"
    __table_args__ = (
        UniqueConstraint("feed_id", "slot_at", "rule_fingerprint", name="uq_hot_feed_checkpoint"),
        Index("ix_hot_feed_checkpoints_slot_at", "slot_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("news_feeds.id", ondelete="CASCADE"), index=True
    )
    slot_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_interval_minutes: Mapped[int] = mapped_column(
        Integer, default=60, server_default="60"
    )
    healthy: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    pending_items: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    rule_fingerprint: Mapped[str] = mapped_column(String(64))


class HotRankingSnapshot(Base):
    __tablename__ = "hot_ranking_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "scope_hash",
            "slot_at",
            "rule_fingerprint",
            "input_version",
            name="uq_hot_ranking_snapshot",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    scope_hash: Mapped[str] = mapped_column(String(64), index=True)
    feed_ids: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")
    filter: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    slot_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rule_fingerprint: Mapped[str] = mapped_column(String(64))
    input_version: Mapped[str] = mapped_column(String(64))
    entries: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    coverage: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), default="complete", server_default="complete")


class HotEventHourly(Base):
    __tablename__ = "hot_event_hourly"
    __table_args__ = (
        UniqueConstraint(
            "scope_hash",
            "event_id",
            "hour_at",
            "rule_fingerprint",
            "input_version",
            name="uq_hot_event_hourly",
        ),
        Index("ix_hot_event_hourly_hour_at", "hour_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope_hash: Mapped[str] = mapped_column(String(64), index=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("content_events.id", ondelete="CASCADE"), index=True
    )
    hour_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rule_fingerprint: Mapped[str] = mapped_column(String(64))
    input_version: Mapped[str] = mapped_column(String(64))
    heat_raw: Mapped[float | None] = mapped_column(Float, nullable=True)
    heat_index: Mapped[float | None] = mapped_column(Numeric(12, 1), nullable=True)
    source_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    complete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class HotDelivery(TimestampMixin, Base):
    __tablename__ = "hot_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "owner_key",
            "client_request_id",
            "target_type",
            "target_id",
            name="uq_hot_delivery_request",
        ),
        UniqueConstraint(
            "preview_token_hash", "target_type", "target_id", name="uq_hot_delivery_preview"
        ),
        Index("ix_hot_deliveries_status_next", "status", "next_attempt_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_key: Mapped[str] = mapped_column(String(160), index=True)
    client_request_id: Mapped[str] = mapped_column(String(36))
    preview_token_hash: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(10))
    target_id: Mapped[str] = mapped_column(String(128))
    event_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    approved_item_ids: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")
    card_snapshot: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    source_version: Mapped[str] = mapped_column(String(64), default="", server_default="")
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    admin_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL"), index=True
    )
    actor: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(64), index=True)
    resource_type: Mapped[str] = mapped_column(String(64), index=True)
    resource_id: Mapped[str | None] = mapped_column(String(128))
    before_data: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    after_data: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    ip_address: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


# Research-direction tables live in their own module to keep this file from
# growing without bound; importing them registers the mappers for Alembic.
# Register independent library/membership models for Alembic.
from app.db import models_follows as _models_follows  # noqa: E402, F401
from app.db import models_libraries as _models_libraries  # noqa: E402, F401
from app.db import models_paper_insights as _models_paper_insights  # noqa: E402, F401
from app.db import models_profile_merge as _models_profile_merge  # noqa: E402, F401
from app.db import models_research_updates as _models_research_updates  # noqa: E402, F401
from app.db import models_support as _models_support  # noqa: E402, F401
from app.db.models_follows import (  # noqa: E402,F401
    FollowedEntity,
    FollowGroupBinding,
    FollowSubmission,
    MemberFollow,
    MemberPaperSourcePref,
    WebSourceWatch,
)
from app.db.models_lab_directions import (  # noqa: E402,F401
    LabDirection,
    LabDirectionEvent,
    LabDirectionMaterial,
    LabMaterialFile,
)
from app.db.models_lab_knowledge import LabKnowledgeEntry, LabKnowledgeVersion  # noqa: E402,F401
from app.db.models_profile_merge import (  # noqa: E402,F401
    MemberProfileMergeArchive,
    MemberProfileMergeMap,
)
from app.db.models_research_directions import (  # noqa: E402,F401
    DirectionFile,
    DirectionGenerationTask,
    DirectionPaperReference,
    DirectionRevisionEvent,
    PaperMatchDirection,
    ResearchDirection,
    ResearchDirectionVersion,
)
from app.db.models_zotero import ZoteroExport, ZoteroSetting  # noqa: E402,F401
