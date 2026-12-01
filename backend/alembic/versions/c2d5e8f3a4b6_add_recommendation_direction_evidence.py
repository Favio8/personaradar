"""Preserve immutable direction evidence on each recommendation.

Revision ID: c2d5e8f3a4b6
Revises: b1c4d7e2f3a5
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "c2d5e8f3a4b6"
down_revision = "b1c4d7e2f3a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "member_recommendations",
        sa.Column(
            "direction_evidence",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("member_recommendations", "direction_evidence")
