"""add research news digest tables and chat news schedule

Revision ID: b7e4c1a9d2f0
Revises: a3f9c7d2e8b5
Create Date: 2026-09-06 10:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b7e4c1a9d2f0"
down_revision: str | Sequence[str] | None = "a3f9c7d2e8b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SEED_FEEDS: tuple[tuple[str, str, str], ...] = (
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "https://huggingface.co/blog"),
    ("OpenAI News", "https://openai.com/news/rss.xml", "https://openai.com/news"),
    (
        "Google DeepMind",
        "https://deepmind.google/blog/feed/basic/",
        "https://deepmind.google/blog/",
    ),
    (
        "Google AI Blog",
        "https://blog.google/technology/ai/rss/",
        "https://blog.google/technology/ai/",
    ),
    (
        "Google Research Blog",
        "https://research.google/blog/rss/",
        "https://research.google/blog/",
    ),
    (
        "MIT Technology Review AI",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed/",
        "https://www.technologyreview.com/topic/artificial-intelligence/",
    ),
    ("The Gradient", "https://thegradient.pub/rss/", "https://thegradient.pub/"),
)


def upgrade() -> None:
    op.add_column(
        "feishu_chats",
        sa.Column("news_enabled", sa.Boolean(), server_default="true", nullable=False),
    )
    op.add_column(
        "feishu_chats",
        sa.Column("news_push_time", sa.Time(), server_default="10:00:00", nullable=False),
    )

    op.create_table(
        "news_feeds",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("url", sa.String(length=1000), nullable=False),
        sa.Column("homepage", sa.String(length=1000), nullable=True),
        sa.Column(
            "source_kind",
            sa.String(length=32),
            server_default="official_rss",
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_news_feeds_url"), "news_feeds", ["url"], unique=True)

    op.create_table(
        "news_items",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("summary_zh", sa.Text(), server_default="", nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("author", sa.String(length=255), server_default="", nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "raw",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["feed_id"], ["news_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("feed_id", "external_id", name="uq_news_feed_external"),
    )
    op.create_index(op.f("ix_news_items_feed_id"), "news_items", ["feed_id"], unique=False)
    op.create_index(
        op.f("ix_news_items_published_at"), "news_items", ["published_at"], unique=False
    )

    op.create_table(
        "news_matches",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("news_item_id", sa.BigInteger(), nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "matched_keywords",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["news_item_id"], ["news_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("news_item_id", "member_profile_id", name="uq_news_item_member_match"),
    )
    op.create_index(
        op.f("ix_news_matches_news_item_id"), "news_matches", ["news_item_id"], unique=False
    )
    op.create_index(
        op.f("ix_news_matches_member_profile_id"),
        "news_matches",
        ["member_profile_id"],
        unique=False,
    )

    op.create_table(
        "news_push_logs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("news_item_id", sa.BigInteger(), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("message_id", sa.String(length=128), nullable=True),
        sa.Column(
            "pushed_to_open_ids",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["job_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["news_item_id"], ["news_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "chat_id", "news_item_id", name="uq_news_push_job_chat_item"),
    )
    op.create_index(op.f("ix_news_push_logs_chat_id"), "news_push_logs", ["chat_id"], unique=False)
    op.create_index(
        op.f("ix_news_push_logs_news_item_id"), "news_push_logs", ["news_item_id"], unique=False
    )
    op.create_index(op.f("ix_news_push_logs_status"), "news_push_logs", ["status"], unique=False)

    feeds = sa.table(
        "news_feeds",
        sa.column("name", sa.String),
        sa.column("url", sa.String),
        sa.column("homepage", sa.String),
        sa.column("source_kind", sa.String),
        sa.column("enabled", sa.Boolean),
    )
    op.bulk_insert(
        feeds,
        [
            {
                "name": name,
                "url": url,
                "homepage": homepage,
                "source_kind": "official_rss",
                "enabled": True,
            }
            for name, url, homepage in _SEED_FEEDS
        ],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_news_push_logs_status"), table_name="news_push_logs")
    op.drop_index(op.f("ix_news_push_logs_news_item_id"), table_name="news_push_logs")
    op.drop_index(op.f("ix_news_push_logs_chat_id"), table_name="news_push_logs")
    op.drop_table("news_push_logs")
    op.drop_index(op.f("ix_news_matches_member_profile_id"), table_name="news_matches")
    op.drop_index(op.f("ix_news_matches_news_item_id"), table_name="news_matches")
    op.drop_table("news_matches")
    op.drop_index(op.f("ix_news_items_published_at"), table_name="news_items")
    op.drop_index(op.f("ix_news_items_feed_id"), table_name="news_items")
    op.drop_table("news_items")
    op.drop_index(op.f("ix_news_feeds_url"), table_name="news_feeds")
    op.drop_table("news_feeds")
    op.drop_column("feishu_chats", "news_push_time")
    op.drop_column("feishu_chats", "news_enabled")
