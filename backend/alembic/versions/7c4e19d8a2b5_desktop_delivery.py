"""Persist the desktop inbox and source baselines."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "7c4e19d8a2b5"
down_revision = "6b3f0a7c12e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("news_feeds", sa.Column("desktop_baseline_at", sa.DateTime(timezone=True)))
    op.create_table(
        "desktop_notices",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("dedupe_key", sa.String(128), nullable=False, unique=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("body", sa.String(360), nullable=False),
        sa.Column("items", JSONB, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("desktop_claimed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_desktop_notices_created_at", "desktop_notices", ["created_at"])


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM desktop_notices LIMIT 1")).first():
        raise RuntimeError("Back up the desktop inbox before reverting this migration")
    op.drop_table("desktop_notices")
    op.drop_column("news_feeds", "desktop_baseline_at")
