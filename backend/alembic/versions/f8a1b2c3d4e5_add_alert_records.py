"""add alert records

Revision ID: f8a1b2c3d4e5
Revises: 1b21582a9056
Create Date: 2026-07-18 19:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f8a1b2c3d4e5"
down_revision: str | Sequence[str] | None = "1b21582a9056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alert_records",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("digest_date", sa.Date(), nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=True),
        sa.Column("metric_value", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "notified", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint("kind", "digest_date", name="uq_alert_kind_date"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_alert_records_kind"), "alert_records", ["kind"])
    op.create_index(
        op.f("ix_alert_records_digest_date"), "alert_records", ["digest_date"]
    )
    op.create_index(op.f("ix_alert_records_chat_id"), "alert_records", ["chat_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_alert_records_chat_id"), table_name="alert_records")
    op.drop_index(op.f("ix_alert_records_digest_date"), table_name="alert_records")
    op.drop_index(op.f("ix_alert_records_kind"), table_name="alert_records")
    op.drop_table("alert_records")
