"""Store local reading state, topic preferences and reusable paper analyses."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op
from app.services.content_events import desktop_news_key

revision = "52ad3107bf6c"
down_revision = "7c4e19d8a2b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "desktop_reading_states",
        sa.Column("kind", sa.String(12), primary_key=True),
        sa.Column("identity", sa.String(64), primary_key=True),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("feedback", sa.String(12)),
    )
    op.create_table(
        "desktop_news_topics",
        sa.Column("key", sa.String(120), primary_key=True),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("preference", sa.String(12), nullable=False),
    )
    op.create_table(
        "desktop_paper_analyses",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("result", JSONB, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_desktop_paper_analyses_created_at", "desktop_paper_analyses", ["created_at"]
    )
    op.add_column("news_items", sa.Column("desktop_key", sa.String(64)))
    bind = op.get_bind()
    last_id = 0
    while rows := bind.execute(
        sa.text("SELECT id,url,original_url FROM news_items WHERE id > :id ORDER BY id LIMIT 1000"),
        {"id": last_id},
    ).all():
        bind.execute(
            sa.text("UPDATE news_items SET desktop_key=:key WHERE id=:id"),
            [
                {"id": row.id, "key": desktop_news_key(row.original_url or row.url, row.id)}
                for row in rows
            ],
        )
        last_id = rows[-1].id
    op.create_index("ix_news_items_desktop_key", "news_items", ["desktop_key"])


def downgrade() -> None:
    bind = op.get_bind()
    if any(
        bind.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first()
        for table in ("desktop_news_topics", "desktop_reading_states")
    ):
        raise RuntimeError("Back up desktop reading state before reverting this migration")
    op.drop_index("ix_news_items_desktop_key", table_name="news_items")
    op.drop_column("news_items", "desktop_key")
    op.drop_table("desktop_paper_analyses")
    op.drop_table("desktop_news_topics")
    op.drop_table("desktop_reading_states")
