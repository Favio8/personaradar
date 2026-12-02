"""Store a source snapshot and a separate recommendation note for Zotero exports."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "49e8f7b2c1d3"
down_revision = "37dd65ed39af"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("zotero_exports", sa.Column("note_context", postgresql.JSONB()))
    op.add_column("zotero_exports", sa.Column("recommendation_note_html", sa.Text()))
    op.add_column("zotero_exports", sa.Column("recommendation_note_key", sa.String(64)))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM zotero_exports WHERE note_context IS NOT NULL "
            "OR recommendation_note_html IS NOT NULL OR recommendation_note_key IS NOT NULL)"
        )
    ):
        raise RuntimeError("Preserve paired Zotero notes before downgrading")
    op.drop_column("zotero_exports", "recommendation_note_key")
    op.drop_column("zotero_exports", "recommendation_note_html")
    op.drop_column("zotero_exports", "note_context")
