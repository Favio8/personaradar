"""add member daily recommendations

Revision ID: c4f7a2d19e30
Revises: b92db4061ec3
Create Date: 2026-07-15 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4f7a2d19e30"
down_revision: str | Sequence[str] | None = "b92db4061ec3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("job_runs", sa.Column("dedupe_key", sa.String(length=255), nullable=True))
    op.add_column("job_runs", sa.Column("digest_date", sa.Date(), nullable=True))
    op.create_index("ix_job_runs_dedupe_key", "job_runs", ["dedupe_key"], unique=True)
    op.create_index("ix_job_runs_digest_date", "job_runs", ["digest_date"], unique=False)

    op.drop_constraint("uq_push_chat_paper", "push_logs", type_="unique")
    op.create_unique_constraint(
        "uq_push_job_chat_paper", "push_logs", ["job_id", "chat_id", "paper_id"]
    )

    op.create_table(
        "job_papers",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("paper_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("celery_task_id", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["job_id"], ["job_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "paper_id", name="uq_job_paper"),
    )
    op.create_index("ix_job_papers_job_id", "job_papers", ["job_id"])
    op.create_index("ix_job_papers_paper_id", "job_papers", ["paper_id"])
    op.create_index("ix_job_papers_celery_task_id", "job_papers", ["celery_task_id"])

    op.create_table(
        "member_digest_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("digest_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column(
            "profile_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("candidate_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("selected_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["job_id"], ["job_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "member_profile_id", name="uq_digest_job_member"),
    )
    op.create_index("ix_member_digest_runs_job_id", "member_digest_runs", ["job_id"])
    op.create_index(
        "ix_member_digest_runs_member_profile_id", "member_digest_runs", ["member_profile_id"]
    )
    op.create_index("ix_member_digest_runs_digest_date", "member_digest_runs", ["digest_date"])

    op.create_table(
        "member_recommendations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("digest_run_id", sa.BigInteger(), nullable=True),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("member_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("paper_id", sa.BigInteger(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="selected", nullable=False),
        sa.Column(
            "recommended_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("pushed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["digest_run_id"], ["member_digest_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["job_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["member_profile_id"], ["member_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("member_profile_id", "paper_id", name="uq_member_recommended_paper"),
    )
    for column in ("digest_run_id", "job_id", "chat_id", "member_profile_id", "paper_id"):
        op.create_index(f"ix_member_recommendations_{column}", "member_recommendations", [column])

    op.execute(
        """
        INSERT INTO member_recommendations (
            job_id, chat_id, member_profile_id, paper_id, score, reason, rank,
            status, recommended_at, pushed_at
        )
        SELECT
            pl.job_id,
            pl.chat_id,
            mp.id,
            pl.paper_id,
            COALESCE(pm.score, 0),
            COALESCE(pm.reason, '历史推送记录'),
            1,
            'pushed',
            COALESCE(pl.pushed_at, pl.created_at),
            pl.pushed_at
        FROM push_logs AS pl
        CROSS JOIN LATERAL unnest(pl.pushed_to_open_ids) AS pushed_open_id
        JOIN member_profiles AS mp
          ON mp.chat_id = pl.chat_id AND mp.open_id = pushed_open_id
        LEFT JOIN paper_matches AS pm
          ON pm.paper_id = pl.paper_id AND pm.member_profile_id = mp.id
        WHERE pl.status = 'success'
        ON CONFLICT (member_profile_id, paper_id) DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_table("member_recommendations")
    op.drop_table("member_digest_runs")
    op.drop_table("job_papers")
    op.drop_constraint("uq_push_job_chat_paper", "push_logs", type_="unique")
    op.execute(
        """
        DELETE FROM push_logs AS older
        USING push_logs AS newer
        WHERE older.chat_id = newer.chat_id
          AND older.paper_id = newer.paper_id
          AND older.id < newer.id
        """
    )
    op.create_unique_constraint("uq_push_chat_paper", "push_logs", ["chat_id", "paper_id"])
    op.drop_index("ix_job_runs_digest_date", table_name="job_runs")
    op.drop_index("ix_job_runs_dedupe_key", table_name="job_runs")
    op.drop_column("job_runs", "digest_date")
    op.drop_column("job_runs", "dedupe_key")
