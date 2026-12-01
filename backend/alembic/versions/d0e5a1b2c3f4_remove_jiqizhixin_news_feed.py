"""remove closed jiqizhixin public rss feed

Revision ID: d0e5a1b2c3f4
Revises: c8f2a1b0d3e4
Create Date: 2026-09-06 14:20:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d0e5a1b2c3f4"
down_revision: str | Sequence[str] | None = "c8f2a1b0d3e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JIQIZHIXIN_URL = "https://www.jiqizhixin.com/rss"


def upgrade() -> None:
    op.execute(f"DELETE FROM news_feeds WHERE url = '{_JIQIZHIXIN_URL}'")


def downgrade() -> None:
    op.execute(
        """
        INSERT INTO news_feeds (name, url, homepage, source_kind, enabled)
        SELECT '机器之心', '{url}', 'https://www.jiqizhixin.com/', 'official_rss', false
        WHERE NOT EXISTS (SELECT 1 FROM news_feeds WHERE url = '{url}')
        """.format(url=_JIQIZHIXIN_URL)
    )
