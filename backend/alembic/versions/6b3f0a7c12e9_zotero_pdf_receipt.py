"""Record Zotero PDF attachment receipts independently of the notes."""

import sqlalchemy as sa
from alembic import op

revision = "6b3f0a7c12e9"
down_revision = "49e8f7b2c1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("zotero_exports", sa.Column("pdf_status", sa.String(16)))
    op.add_column("zotero_exports", sa.Column("pdf_attachment_key", sa.String(64)))
    op.add_column("zotero_exports", sa.Column("pdf_md5", sa.String(32)))
    op.add_column("zotero_exports", sa.Column("pdf_detail", sa.Text()))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT FROM zotero_exports WHERE pdf_status IS NOT NULL "
            "OR pdf_attachment_key IS NOT NULL OR pdf_md5 IS NOT NULL OR pdf_detail IS NOT NULL)"
        )
    ):
        raise RuntimeError("Preserve Zotero attachment receipts before downgrading")
    op.drop_column("zotero_exports", "pdf_detail")
    op.drop_column("zotero_exports", "pdf_md5")
    op.drop_column("zotero_exports", "pdf_attachment_key")
    op.drop_column("zotero_exports", "pdf_status")
