"""add explore recommendation fields

Revision ID: b8e5f2a3c4d6
Revises: a7d4e1f2b3c5
Create Date: 2026-07-17 23:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b8e5f2a3c4d6"
down_revision: str | Sequence[str] | None = "a7d4e1f2b3c5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "paper_matches",
        sa.Column(
            "match_type",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'precise'"),
        ),
    )
    op.add_column(
        "member_profiles",
        sa.Column(
            "explore_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("member_profiles", "explore_config")
    op.drop_column("paper_matches", "match_type")
