"""Add lab-wide directions, shared materials, files and event trail.

Downgrade drops only the new tables. Personal research directions, papers,
profiles, recommendations and the private 24h upload store are untouched.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "c2d5e8f3a4b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lab_directions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("name_key", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("owner_account_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_account_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_admin_id", sa.BigInteger(), nullable=True),
        sa.Column("approved_by_admin_id", sa.BigInteger(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.String(length=500), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'rejected', 'withdrawn', 'archived')",
            name="ck_lab_directions_status",
        ),
        sa.ForeignKeyConstraint(["owner_account_id"], ["member_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["created_by_account_id"], ["member_accounts.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["created_by_admin_id"], ["admin_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["approved_by_admin_id"], ["admin_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lab_directions_status_updated", "lab_directions", ["status", "updated_at"]
    )
    op.create_index(
        "ix_lab_directions_owner_account_id", "lab_directions", ["owner_account_id"]
    )
    op.create_index(
        "uq_lab_directions_live_name",
        "lab_directions",
        ["name_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'active')"),
    )

    op.create_table(
        "lab_direction_materials",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False, server_default="paper"),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column(
            "authors",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("venue", sa.String(length=255), nullable=True),
        sa.Column("doi", sa.String(length=128), nullable=True),
        sa.Column("arxiv_id", sa.String(length=64), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("abstract", sa.Text(), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("summary_zh", sa.Text(), nullable=True),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("source_kind", sa.String(length=20), nullable=False),
        sa.Column("processing_status", sa.String(length=20), nullable=False, server_default="uploaded"),
        sa.Column("ai_status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("dedupe_key", sa.String(length=300), nullable=False),
        sa.Column("duplicate_of_material_id", sa.BigInteger(), nullable=True),
        sa.Column("paper_id", sa.BigInteger(), nullable=True),
        sa.Column("file_id", sa.BigInteger(), nullable=True),
        sa.Column("contributed_by_account_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "extracted_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "ai_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by_account_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "kind IN ('paper', 'blog', 'news', 'report', 'other')",
            name="ck_lab_materials_kind",
        ),
        sa.CheckConstraint(
            "source_kind IN ('pdf_upload', 'url', 'manual', 'library')",
            name="ck_lab_materials_source",
        ),
        sa.CheckConstraint(
            "processing_status IN ('uploaded', 'extracting', 'ready', 'failed')",
            name="ck_lab_materials_processing",
        ),
        sa.CheckConstraint(
            "ai_status IN ('pending', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_lab_materials_ai_status",
        ),
        sa.ForeignKeyConstraint(["direction_id"], ["lab_directions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["contributed_by_account_id"], ["member_accounts.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_lab_material_direction_dedupe",
        "lab_direction_materials",
        ["direction_id", "dedupe_key"],
        unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
    )
    op.create_index(
        "ix_lab_direction_materials_direction_id", "lab_direction_materials", ["direction_id"]
    )
    op.create_index("ix_lab_direction_materials_doi", "lab_direction_materials", ["doi"])
    op.create_index("ix_lab_direction_materials_paper_id", "lab_direction_materials", ["paper_id"])
    op.create_index(
        "ix_lab_direction_materials_contributed_by_account_id",
        "lab_direction_materials",
        ["contributed_by_account_id"],
    )
    op.create_index(
        "ix_lab_materials_direction_created",
        "lab_direction_materials",
        ["direction_id", "removed_at", "created_at"],
    )
    op.create_index(
        "ix_lab_materials_direction_status",
        "lab_direction_materials",
        ["direction_id", "processing_status"],
    )
    op.create_index(
        "ix_lab_materials_direction_kind",
        "lab_direction_materials",
        ["direction_id", "kind"],
    )

    op.create_table(
        "lab_material_files",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("material_id", sa.BigInteger(), nullable=True),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False, server_default="application/pdf"),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("uploaded_by_account_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["direction_id"], ["lab_directions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["uploaded_by_account_id"], ["member_accounts.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_lab_material_file_direction_sha",
        "lab_material_files",
        ["direction_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_lab_material_files_material_id", "lab_material_files", ["material_id"])
    op.create_index("ix_lab_material_files_direction_id", "lab_material_files", ["direction_id"])

    op.create_table(
        "lab_direction_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("material_id", sa.BigInteger(), nullable=True),
        sa.Column("actor_kind", sa.String(length=20), nullable=False),
        sa.Column("actor_account_id", sa.BigInteger(), nullable=True),
        sa.Column("actor_admin_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["direction_id"], ["lab_directions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lab_direction_events_direction_id", "lab_direction_events", ["direction_id"]
    )
    op.create_index(
        "ix_lab_direction_events_direction_created",
        "lab_direction_events",
        ["direction_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_lab_direction_events_direction_created", table_name="lab_direction_events")
    op.drop_index("ix_lab_direction_events_direction_id", table_name="lab_direction_events")
    op.drop_table("lab_direction_events")

    op.drop_index("ix_lab_material_files_direction_id", table_name="lab_material_files")
    op.drop_index("ix_lab_material_files_material_id", table_name="lab_material_files")
    op.drop_index("uq_lab_material_file_direction_sha", table_name="lab_material_files")
    op.drop_table("lab_material_files")

    op.drop_index("ix_lab_materials_direction_kind", table_name="lab_direction_materials")
    op.drop_index("ix_lab_materials_direction_status", table_name="lab_direction_materials")
    op.drop_index("ix_lab_materials_direction_created", table_name="lab_direction_materials")
    op.drop_index("uq_lab_material_direction_dedupe", table_name="lab_direction_materials")
    op.drop_index(
        "ix_lab_direction_materials_contributed_by_account_id",
        table_name="lab_direction_materials",
    )
    op.drop_index("ix_lab_direction_materials_paper_id", table_name="lab_direction_materials")
    op.drop_index("ix_lab_direction_materials_doi", table_name="lab_direction_materials")
    op.drop_index(
        "ix_lab_direction_materials_direction_id", table_name="lab_direction_materials"
    )
    op.drop_table("lab_direction_materials")

    op.drop_index("uq_lab_directions_live_name", table_name="lab_directions")
    op.drop_index("ix_lab_directions_owner_account_id", table_name="lab_directions")
    op.drop_index("ix_lab_directions_status_updated", table_name="lab_directions")
    op.drop_table("lab_directions")
