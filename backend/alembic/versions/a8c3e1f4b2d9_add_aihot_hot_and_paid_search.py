"""Add AIHOT news fields, source notices, events, paid search, and hot rankings.

Downgrade drops the new tables and columns. It does not delete existing news
feeds or historical news items, including an AIHOT feed inserted by upgrade.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a8c3e1f4b2d9"
down_revision: str | Sequence[str] | None = "f2a7b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("news_feeds", sa.Column("etag", sa.Text(), nullable=True))
    op.add_column("news_feeds", sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("news_feeds", sa.Column("next_fetch_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "news_feeds",
        sa.Column("fetch_failures", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_news_feeds_fetch_failures_nonneg", "news_feeds", "fetch_failures >= 0"
    )
    op.create_index("ix_news_feeds_next_fetch_at", "news_feeds", ["next_fetch_at"])

    op.add_column("news_items", sa.Column("original_url", sa.Text(), nullable=True))
    op.add_column("news_items", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("news_items", sa.Column("hot_processed_hash", sa.String(length=64), nullable=True))
    op.add_column(
        "news_push_logs",
        sa.Column(
            "presentation",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "source_notices",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("external_kind", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("reference_url", sa.Text(), nullable=True),
        sa.Column("actor_key", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider", "external_kind", "external_id", name="uq_source_notice_identity"
        ),
    )

    op.create_table(
        "content_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("external_namespace", sa.String(length=64), nullable=True),
        sa.Column("external_id", sa.String(length=255), nullable=True),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latest_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("external_namespace", "external_id", name="uq_content_event_external"),
    )
    op.create_table(
        "content_facts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("facts", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("rule_version", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["content_events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", "fingerprint", name="uq_content_fact_fingerprint"),
    )
    op.create_index("ix_content_facts_event_id", "content_facts", ["event_id"])
    op.create_table(
        "content_identities",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("namespace", sa.String(length=32), nullable=False),
        sa.Column("identity_hash", sa.String(length=64), nullable=False),
        sa.Column("identity_value", sa.Text(), nullable=False),
        sa.Column("fact_id", sa.String(length=36), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["fact_id"], ["content_facts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("namespace", "identity_hash", name="uq_content_identity"),
    )
    op.create_index("ix_content_identities_fact_id", "content_identities", ["fact_id"])
    op.add_column("news_items", sa.Column("event_fact_id", sa.String(length=36), nullable=True))
    op.create_index("ix_news_items_event_fact_id", "news_items", ["event_fact_id"])
    op.create_foreign_key(
        "fk_news_items_event_fact_id",
        "news_items",
        "content_facts",
        ["event_fact_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "paid_search_receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="tavily"),
        sa.Column("report_id", sa.String(length=36), nullable=True),
        sa.Column("report_key", sa.String(length=36), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("request_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("budget_date", sa.Date(), nullable=False),
        sa.Column("reserved_credits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("actual_credits", sa.Integer(), nullable=True),
        sa.Column("cost_basis", sa.String(length=16), nullable=False, server_default="unknown"),
        sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("provider_request_id", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("reused_count", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("reserved_credits >= 0", name="ck_paid_receipt_reserved_nonneg"),
        sa.CheckConstraint("actual_credits IS NULL OR actual_credits >= 0", name="ck_paid_receipt_actual_nonneg"),
        sa.CheckConstraint("reused_count >= 0", name="ck_paid_receipt_reused_nonneg"),
        sa.ForeignKeyConstraint(["report_id"], ["topic_reports.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "report_key", "request_hash", name="uq_paid_search_receipt"),
    )
    op.create_index("ix_paid_search_receipts_report_id", "paid_search_receipts", ["report_id"])
    op.create_index("ix_paid_search_receipts_report_key", "paid_search_receipts", ["report_key"])
    op.create_index("ix_paid_search_receipts_status", "paid_search_receipts", ["status"])
    op.create_index("ix_paid_search_receipts_requested_at", "paid_search_receipts", ["requested_at"])
    op.create_index("ix_paid_search_receipts_budget_date", "paid_search_receipts", ["budget_date"])
    op.create_index(
        "ix_paid_search_receipts_status_requested",
        "paid_search_receipts",
        ["status", "requested_at"],
    )

    op.create_table(
        "paid_search_daily_budgets",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("budget_date", sa.Date(), nullable=False),
        sa.Column("limit_credits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved_credits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("settled_credits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unknown_credits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("blocked_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("limit_credits >= 0", name="ck_paid_budget_limit_nonneg"),
        sa.CheckConstraint("reserved_credits >= 0", name="ck_paid_budget_reserved_nonneg"),
        sa.CheckConstraint("settled_credits >= 0", name="ck_paid_budget_settled_nonneg"),
        sa.CheckConstraint("unknown_credits >= 0", name="ck_paid_budget_unknown_nonneg"),
        sa.CheckConstraint("request_count >= 0", name="ck_paid_budget_requests_nonneg"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "budget_date", name="uq_paid_search_budget_day"),
    )
    op.create_index("ix_paid_search_daily_budgets_budget_date", "paid_search_daily_budgets", ["budget_date"])

    op.create_table(
        "hot_observations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("news_item_id", sa.BigInteger(), nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("fact_id", sa.String(length=36), nullable=True),
        sa.Column("canonical_key", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("publisher_key", sa.String(length=128), nullable=True),
        sa.Column("source_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("category", sa.String(length=32), nullable=False, server_default="other"),
        sa.Column("source_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("time_basis", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("eligible", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("exclusion_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["fact_id"], ["content_facts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["feed_id"], ["news_feeds.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["news_item_id"], ["news_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("news_item_id"),
    )
    op.create_index("ix_hot_observations_feed_id", "hot_observations", ["feed_id"])
    op.create_index("ix_hot_observations_feed_source_at", "hot_observations", ["feed_id", "source_at"])
    op.create_index("ix_hot_observations_fact_source_at", "hot_observations", ["fact_id", "source_at"])

    op.create_table(
        "hot_publisher_first_seen",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("publisher_key", sa.String(length=128), nullable=False),
        sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_source_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("bootstrap", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.ForeignKeyConstraint(["event_id"], ["content_events.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["feed_id"], ["news_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", "feed_id", "publisher_key", name="uq_hot_publisher_first_seen"),
    )
    op.create_index("ix_hot_publisher_first_seen_event_id", "hot_publisher_first_seen", ["event_id"])

    op.create_table(
        "hot_feed_checkpoints",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("slot_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_interval_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("healthy", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("pending_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("rule_fingerprint", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["feed_id"], ["news_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("feed_id", "slot_at", "rule_fingerprint", name="uq_hot_feed_checkpoint"),
    )
    op.create_index("ix_hot_feed_checkpoints_feed_id", "hot_feed_checkpoints", ["feed_id"])
    op.create_index("ix_hot_feed_checkpoints_slot_at", "hot_feed_checkpoints", ["slot_at"])

    op.create_table(
        "hot_ranking_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("scope_hash", sa.String(length=64), nullable=False),
        sa.Column("feed_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("filter", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("slot_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rule_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("input_version", sa.String(length=64), nullable=False),
        sa.Column("entries", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("coverage", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="complete"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "scope_hash", "slot_at", "rule_fingerprint", "input_version", name="uq_hot_ranking_snapshot"
        ),
    )
    op.create_index("ix_hot_ranking_snapshots_scope_hash", "hot_ranking_snapshots", ["scope_hash"])
    op.create_index("ix_hot_ranking_snapshots_slot_at", "hot_ranking_snapshots", ["slot_at"])

    op.create_table(
        "hot_event_hourly",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("scope_hash", sa.String(length=64), nullable=False),
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("hour_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rule_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("input_version", sa.String(length=64), nullable=False),
        sa.Column("heat_raw", sa.Float(), nullable=True),
        sa.Column("heat_index", sa.Numeric(12, 1), nullable=True),
        sa.Column("source_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["event_id"], ["content_events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "scope_hash",
            "event_id",
            "hour_at",
            "rule_fingerprint",
            "input_version",
            name="uq_hot_event_hourly",
        ),
    )
    op.create_index("ix_hot_event_hourly_scope_hash", "hot_event_hourly", ["scope_hash"])
    op.create_index("ix_hot_event_hourly_event_id", "hot_event_hourly", ["event_id"])
    op.create_index("ix_hot_event_hourly_hour_at", "hot_event_hourly", ["hour_at"])

    op.create_table(
        "hot_deliveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_key", sa.String(length=160), nullable=False),
        sa.Column("client_request_id", sa.String(length=36), nullable=False),
        sa.Column("preview_token_hash", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=10), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("event_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("approved_item_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("card_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_version", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message_id", sa.String(length=128), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_key",
            "client_request_id",
            "target_type",
            "target_id",
            name="uq_hot_delivery_request",
        ),
        sa.UniqueConstraint(
            "preview_token_hash", "target_type", "target_id", name="uq_hot_delivery_preview"
        ),
    )
    op.create_index("ix_hot_deliveries_owner_key", "hot_deliveries", ["owner_key"])
    op.create_index("ix_hot_deliveries_status_next", "hot_deliveries", ["status", "next_attempt_at"])

    op.execute(
        """
        INSERT INTO news_feeds (name, url, homepage, source_kind, enabled, fetch_failures)
        SELECT 'AIHOT 精选', 'https://aihot.news/feed.xml', 'https://aihot.news',
               'official_rss', true, 0
        WHERE NOT EXISTS (
            SELECT 1 FROM news_feeds WHERE url = 'https://aihot.news/feed.xml'
        )
        """
    )


def downgrade() -> None:
    op.drop_index("ix_hot_deliveries_status_next", table_name="hot_deliveries")
    op.drop_index("ix_hot_deliveries_owner_key", table_name="hot_deliveries")
    op.drop_table("hot_deliveries")
    op.drop_index("ix_hot_event_hourly_hour_at", table_name="hot_event_hourly")
    op.drop_index("ix_hot_event_hourly_event_id", table_name="hot_event_hourly")
    op.drop_index("ix_hot_event_hourly_scope_hash", table_name="hot_event_hourly")
    op.drop_table("hot_event_hourly")
    op.drop_index("ix_hot_ranking_snapshots_slot_at", table_name="hot_ranking_snapshots")
    op.drop_index("ix_hot_ranking_snapshots_scope_hash", table_name="hot_ranking_snapshots")
    op.drop_table("hot_ranking_snapshots")
    op.drop_index("ix_hot_feed_checkpoints_slot_at", table_name="hot_feed_checkpoints")
    op.drop_index("ix_hot_feed_checkpoints_feed_id", table_name="hot_feed_checkpoints")
    op.drop_table("hot_feed_checkpoints")
    op.drop_index("ix_hot_publisher_first_seen_event_id", table_name="hot_publisher_first_seen")
    op.drop_table("hot_publisher_first_seen")
    op.drop_index("ix_hot_observations_fact_source_at", table_name="hot_observations")
    op.drop_index("ix_hot_observations_feed_source_at", table_name="hot_observations")
    op.drop_index("ix_hot_observations_feed_id", table_name="hot_observations")
    op.drop_table("hot_observations")
    op.drop_index("ix_paid_search_daily_budgets_budget_date", table_name="paid_search_daily_budgets")
    op.drop_table("paid_search_daily_budgets")
    op.drop_index("ix_paid_search_receipts_status_requested", table_name="paid_search_receipts")
    op.drop_index("ix_paid_search_receipts_budget_date", table_name="paid_search_receipts")
    op.drop_index("ix_paid_search_receipts_requested_at", table_name="paid_search_receipts")
    op.drop_index("ix_paid_search_receipts_status", table_name="paid_search_receipts")
    op.drop_index("ix_paid_search_receipts_report_key", table_name="paid_search_receipts")
    op.drop_index("ix_paid_search_receipts_report_id", table_name="paid_search_receipts")
    op.drop_table("paid_search_receipts")
    op.drop_constraint("fk_news_items_event_fact_id", "news_items", type_="foreignkey")
    op.drop_index("ix_news_items_event_fact_id", table_name="news_items")
    op.drop_column("news_items", "event_fact_id")
    op.drop_index("ix_content_identities_fact_id", table_name="content_identities")
    op.drop_table("content_identities")
    op.drop_index("ix_content_facts_event_id", table_name="content_facts")
    op.drop_table("content_facts")
    op.drop_table("content_events")
    op.drop_table("source_notices")
    op.drop_column("news_push_logs", "presentation")
    op.drop_column("news_items", "hot_processed_hash")
    op.drop_column("news_items", "content_hash")
    op.drop_column("news_items", "original_url")
    op.drop_index("ix_news_feeds_next_fetch_at", table_name="news_feeds")
    op.drop_constraint("ck_news_feeds_fetch_failures_nonneg", "news_feeds", type_="check")
    op.drop_column("news_feeds", "fetch_failures")
    op.drop_column("news_feeds", "next_fetch_at")
    op.drop_column("news_feeds", "last_success_at")
    op.drop_column("news_feeds", "etag")
