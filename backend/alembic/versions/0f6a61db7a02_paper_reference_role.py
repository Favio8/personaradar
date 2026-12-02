"""Distinguish representative work from research background in academic profiles."""

import sqlalchemy as sa
from alembic import op

revision = "0f6a61db7a02"
down_revision = "f9a3c7e2b4d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "direction_paper_references",
        sa.Column("reference_role", sa.String(16), nullable=False, server_default="representative"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM direction_paper_references WHERE reference_role <> 'representative'"
        )
    ):
        raise RuntimeError("Preserve background-paper roles before downgrading")
    op.drop_column("direction_paper_references", "reference_role")
