"""Keep automatic archives bound to the selected library and queued note."""

import sqlalchemy as sa
from alembic import op

revision = "37dd65ed39af"
down_revision = "0f6a61db7a02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("zotero_settings", sa.Column("destination_library", sa.String(160)))
    op.add_column("zotero_exports", sa.Column("note_html", sa.Text()))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM zotero_settings WHERE destination_library IS NOT NULL) OR "
            "EXISTS (SELECT FROM zotero_exports WHERE note_html IS NOT NULL)"
        )
    ):
        raise RuntimeError("Preserve library bindings and reading notes before downgrading")
    op.drop_column("zotero_exports", "note_html")
    op.drop_column("zotero_settings", "destination_library")
