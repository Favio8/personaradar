"""Add research directions, versions, paper evidence, and match snapshots.

Down-grade drops only the new tables; existing papers, profiles and
recommendations are untouched, so turning the feature off restores the old
pipeline without data loss.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b1c4d7e2f3a5"
down_revision: str | Sequence[str] | None = "a8c3e1f4b2d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_directions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_account_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "draft_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("draft_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("draft_status", sa.String(length=20), nullable=False, server_default="draft"),
        sa.Column("draft_material_hash", sa.String(length=64), nullable=True),
        sa.Column("generated_revision", sa.Integer(), nullable=True),
        sa.Column("active_version_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "is_active_primary", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.ForeignKeyConstraint(["owner_account_id"], ["member_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_research_directions_owner_account_id", "research_directions", ["owner_account_id"]
    )
    op.create_index(
        "ix_research_directions_active_version_id", "research_directions", ["active_version_id"]
    )
    op.create_index(
        "ix_research_directions_owner_archived",
        "research_directions",
        ["owner_account_id", "archived_at"],
    )
    op.create_index(
        "uq_research_directions_active_primary",
        "research_directions",
        ["owner_account_id"],
        unique=True,
        postgresql_where=sa.text("is_active_primary"),
    )

    op.create_table(
        "research_direction_versions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("relation_type", sa.String(length=10), nullable=False),
        sa.Column(
            "raw_input",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "structured",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "excluded_topics",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "material_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "source_markers",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "generation_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("confirmed_by_account_id", sa.BigInteger(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.ForeignKeyConstraint(
            ["direction_id"], ["research_directions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("direction_id", "version_no", name="uq_direction_version_no"),
        sa.CheckConstraint("version_no > 0", name="ck_direction_version_no_positive"),
        sa.CheckConstraint(
            "relation_type IN ('primary', 'focus')", name="ck_direction_version_relation"
        ),
    )
    op.create_index(
        "ix_research_direction_versions_direction_id",
        "research_direction_versions",
        ["direction_id"],
    )

    op.create_table(
        "direction_paper_references",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=True),
        sa.Column("version_id", sa.BigInteger(), nullable=True),
        sa.Column("paper_id", sa.BigInteger(), nullable=True),
        sa.Column("input_kind", sa.String(length=16), nullable=False),
        sa.Column("raw_input", sa.Text(), nullable=False, server_default=""),
        sa.Column("canonical_doi", sa.String(length=128), nullable=True),
        sa.Column("canonical_arxiv", sa.String(length=64), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column(
            "authors",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("abstract", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column(
            "material_level", sa.String(length=20), nullable=False, server_default="title_only"
        ),
        sa.Column("parse_status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("parse_error", sa.String(length=255), nullable=True),
        sa.Column("source", sa.String(length=20), nullable=False, server_default="manual"),
        sa.Column(
            "candidates",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("private_file_id", sa.BigInteger(), nullable=True),
        sa.Column("user_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dedupe_key", sa.String(length=255), nullable=False),
        sa.Column("scope_key", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.ForeignKeyConstraint(
            ["direction_id"], ["research_directions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["version_id"], ["research_direction_versions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scope_key", "dedupe_key", name="uq_direction_paper_scope_dedupe"),
        sa.CheckConstraint(
            "draft_revision IS NOT NULL OR version_id IS NOT NULL",
            name="ck_direction_paper_scope",
        ),
        sa.CheckConstraint(
            "parse_status IN ('pending', 'resolved', 'ambiguous', 'failed', 'user_only')",
            name="ck_direction_paper_parse_status",
        ),
    )
    op.create_index(
        "ix_direction_paper_references_direction_id",
        "direction_paper_references",
        ["direction_id"],
    )
    op.create_index(
        "ix_direction_paper_references_version_id",
        "direction_paper_references",
        ["version_id"],
    )
    op.create_index(
        "ix_direction_paper_references_paper_id", "direction_paper_references", ["paper_id"]
    )
    op.create_index(
        "ix_direction_paper_references_canonical_doi",
        "direction_paper_references",
        ["canonical_doi"],
    )
    op.create_index(
        "ix_direction_paper_references_canonical_arxiv",
        "direction_paper_references",
        ["canonical_arxiv"],
    )
    op.create_index(
        "ix_direction_paper_references_scope_key", "direction_paper_references", ["scope_key"]
    )

    op.create_table(
        "direction_files",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_account_id", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column(
            "mime", sa.String(length=100), nullable=False, server_default="application/pdf"
        ),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["owner_account_id"], ["member_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_direction_files_owner_account_id", "direction_files", ["owner_account_id"])

    op.create_table(
        "direction_revision_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("actor_account_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(length=30), nullable=False),
        sa.Column("from_version_no", sa.Integer(), nullable=True),
        sa.Column("to_version_no", sa.Integer(), nullable=True),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.ForeignKeyConstraint(
            ["direction_id"], ["research_directions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_direction_revision_events_direction_id",
        "direction_revision_events",
        ["direction_id"],
    )

    op.create_table(
        "direction_generation_tasks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("owner_account_id", sa.BigInteger(), nullable=False),
        sa.Column("input_revision", sa.Integer(), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("phase", sa.String(length=30), nullable=False, server_default="queued"),
        sa.Column("error_code", sa.String(length=50), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.String(length=20), nullable=False, server_default="rd-v1"),
        sa.Column(
            "result",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("result_revision", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["direction_id"], ["research_directions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_direction_generation_tasks_direction_id",
        "direction_generation_tasks",
        ["direction_id"],
    )
    op.create_index(
        "ix_direction_generation_tasks_owner_account_id",
        "direction_generation_tasks",
        ["owner_account_id"],
    )
    op.create_index(
        "uq_direction_task_inflight",
        "direction_generation_tasks",
        ["direction_id", "input_hash"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )

    op.create_table(
        "paper_match_directions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("match_id", sa.BigInteger(), nullable=False),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("direction_version_id", sa.BigInteger(), nullable=True),
        sa.Column("direction_name", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "hit_concepts",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.ForeignKeyConstraint(["match_id"], ["paper_matches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("match_id", "direction_id", name="uq_paper_match_direction"),
    )
    op.create_index("ix_paper_match_directions_match_id", "paper_match_directions", ["match_id"])


def downgrade() -> None:
    op.drop_table("paper_match_directions")
    op.drop_table("direction_generation_tasks")
    op.drop_table("direction_revision_events")
    op.drop_table("direction_files")
    op.drop_table("direction_paper_references")
    op.drop_table("research_direction_versions")
    op.drop_table("research_directions")
