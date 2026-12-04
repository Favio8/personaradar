"""Lease desktop notices until their delivery is confirmed."""

import sqlalchemy as sa

from alembic import op

revision = "607bca5c0a21"
down_revision = "52ad3107bf6c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("desktop_notices", sa.Column("desktop_lease_token", sa.String(32)))
    op.add_column("desktop_notices", sa.Column("desktop_lease_until", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("desktop_notices", "desktop_lease_until")
    op.drop_column("desktop_notices", "desktop_lease_token")
