"""Add current focus and versioned material candidates."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b5d7f9a1c3e6"
down_revision = "a4c6e8f0b2d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "member_current_focus",
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("keywords", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_key", sa.String(80), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("member_profile_id"),
    )
    op.create_table(
        "material_recommendation_candidates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("material_id", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("direction_id", sa.BigInteger(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("submitted_by", sa.BigInteger(), nullable=True),
        sa.Column(
            "submitted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("paper_id", sa.BigInteger(), nullable=True),
        sa.Column("news_item_id", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("request_key", sa.String(80), nullable=False),
        sa.ForeignKeyConstraint(
            ["material_id"], ["lab_direction_materials.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["direction_id"], ["lab_directions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["submitted_by"], ["member_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["job_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["news_item_id"], ["news_items.id"], ondelete="SET NULL"),
    )
    for name in ("direction_id", "status", "paper_id", "news_item_id"):
        op.create_index(
            "ix_material_recommendation_candidates_" + name,
            "material_recommendation_candidates",
            [name],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if any(
        bind.scalar(sa.text("SELECT count(*) FROM " + table))
        for table in ("member_current_focus", "material_recommendation_candidates")
    ):
        raise RuntimeError("Research update data exists. Restore the matching database backup.")
    op.drop_table("material_recommendation_candidates")
    op.drop_table("member_current_focus")
