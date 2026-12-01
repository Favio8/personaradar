"""add paper doi and source indexes

Revision ID: e5b2c8d4a1f6
Revises: d3a1f7e8b2c4
Create Date: 2026-07-17 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5b2c8d4a1f6"
down_revision: str | Sequence[str] | None = "d3a1f7e8b2c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("doi", sa.String(length=128), nullable=True))
    op.create_index("ix_papers_doi", "papers", ["doi"])
    op.create_index("ix_papers_source", "papers", ["source"])


def downgrade() -> None:
    op.drop_index("ix_papers_source", table_name="papers")
    op.drop_index("ix_papers_doi", table_name="papers")
    op.drop_column("papers", "doi")
