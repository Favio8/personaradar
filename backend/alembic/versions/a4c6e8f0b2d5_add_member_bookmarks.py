"""Add personal bookmarks and backfill historical read-later feedback."""

import sqlalchemy as sa

from alembic import op

revision = "a4c6e8f0b2d5"
down_revision = "9c29ada3595b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "member_bookmarks",
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("paper_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("member_profile_id", "paper_id"),
    )
    op.execute(
        sa.text("""
        INSERT INTO member_bookmarks (member_profile_id, paper_id, created_at)
        SELECT member_profile_id, paper_id, MIN(created_at)
        FROM member_feedback WHERE action = 'read_later'
        GROUP BY member_profile_id, paper_id
        ON CONFLICT DO NOTHING
    """)
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM member_bookmarks")):
        raise RuntimeError("Bookmarks exist. Restore the matching backup to downgrade safely.")
    op.drop_table("member_bookmarks")
