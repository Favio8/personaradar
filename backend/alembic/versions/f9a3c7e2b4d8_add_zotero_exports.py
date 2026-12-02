"""Add member Zotero settings and export receipts."""

import sqlalchemy as sa

from alembic import op

revision = "f9a3c7e2b4d8"
down_revision = "e6b8d1f3a5c7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "zotero_settings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "member_profile_id",
            sa.BigInteger(),
            sa.ForeignKey("member_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("default_collection_key", sa.String(64), nullable=True),
        sa.Column("auto_export_must_read", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("local_server_id", sa.String(128), nullable=True),
        sa.Column("local_api_key", sa.String(256), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_zotero_settings_member_profile_id",
        "zotero_settings",
        ["member_profile_id"],
        unique=True,
    )
    op.create_table(
        "zotero_exports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "member_profile_id",
            sa.BigInteger(),
            sa.ForeignKey("member_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "paper_id",
            sa.BigInteger(),
            sa.ForeignKey("papers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("library_id", sa.String(64), server_default="", nullable=False),
        sa.Column("collection_key", sa.String(64), nullable=False),
        sa.Column("collection_path", sa.String(512), server_default="", nullable=False),
        sa.Column("trigger", sa.String(16), server_default="manual", nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("dedupe_key", sa.String(128), nullable=False),
        sa.Column("note_version", sa.String(64), server_default="v1", nullable=False),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("item_key", sa.String(64), nullable=True),
        sa.Column("note_key", sa.String(64), nullable=True),
        sa.Column("retryable", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("feedback_recorded", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("mode IN ('local', 'web')", name="ck_zotero_export_mode"),
        sa.CheckConstraint("trigger IN ('manual', 'auto')", name="ck_zotero_export_trigger"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed')",
            name="ck_zotero_export_status",
        ),
    )
    op.create_index("ix_zotero_exports_member_profile_id", "zotero_exports", ["member_profile_id"])
    op.create_index("ix_zotero_exports_paper_id", "zotero_exports", ["paper_id"])
    op.create_index("ix_zotero_exports_dedupe_key", "zotero_exports", ["dedupe_key"])
    op.create_index("ix_zotero_exports_status", "zotero_exports", ["status"])
    op.create_index(
        "uq_zotero_export_member_idem",
        "zotero_exports",
        ["member_profile_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "ix_zotero_exports_member_dedupe", "zotero_exports", ["member_profile_id", "dedupe_key"]
    )
    op.create_index(
        "ix_zotero_exports_member_paper", "zotero_exports", ["member_profile_id", "paper_id"]
    )


def downgrade() -> None:
    op.execute("LOCK TABLE zotero_settings, zotero_exports IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM zotero_settings) OR EXISTS (SELECT 1 FROM zotero_exports)"
        )
    ):
        raise RuntimeError(
            "Zotero settings or exports contain data. Roll back the application instead."
        )
    op.drop_table("zotero_exports")
    op.drop_table("zotero_settings")
