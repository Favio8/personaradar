"""add chat direction_config for group DNA

Revision ID: c3e8f1a2b4d6
Revises: 2f04aa08d77a
Create Date: 2026-07-20

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c3e8f1a2b4d6"
down_revision: str | Sequence[str] | None = "2f04aa08d77a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "feishu_chats",
        sa.Column(
            "direction_config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("feishu_chats", "direction_config")
