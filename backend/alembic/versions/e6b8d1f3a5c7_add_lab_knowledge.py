"""Add direction knowledge entries and immutable published versions."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "e6b8d1f3a5c7"
down_revision = "b5d7f9a1c3e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lab_knowledge_entries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "direction_id",
            sa.BigInteger(),
            sa.ForeignKey("lab_directions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_key", sa.String(80), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("direction_id", "request_key"),
    )
    op.create_index(
        "ix_lab_knowledge_entries_direction_id", "lab_knowledge_entries", ["direction_id"]
    )
    op.create_table(
        "lab_knowledge_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "entry_id",
            sa.String(36),
            sa.ForeignKey("lab_knowledge_entries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("request_key", sa.String(80), nullable=False),
        sa.Column(
            "requester_id",
            sa.BigInteger(),
            sa.ForeignKey("member_accounts.id", ondelete="SET NULL"),
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("sources", JSONB(), nullable=False),
        sa.Column("evidence", JSONB(), nullable=False),
        sa.Column("content", JSONB(), nullable=False),
        sa.Column("usage", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(36)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
        sa.Column(
            "published_by",
            sa.BigInteger(),
            sa.ForeignKey("member_accounts.id", ondelete="SET NULL"),
        ),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("entry_id", "number"),
        sa.UniqueConstraint("entry_id", "request_key"),
    )
    op.create_index("ix_lab_knowledge_versions_status", "lab_knowledge_versions", ["status"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM lab_knowledge_entries)")):
        raise RuntimeError("Direction knowledge contains data. Roll back the application instead.")
    op.drop_table("lab_knowledge_versions")
    op.drop_table("lab_knowledge_entries")
