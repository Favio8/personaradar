"""backfill person profile links (M2)

Revision ID: c5f8a2d3e4b6
Revises: b4e7c1a9d2f3
Create Date: 2026-11-03 18:30:00

Paper `authors_norm` / `venue_key` are intentionally left for
`scripts/backfill_paper_follow_keys.py`: normalization is Python-side and must
be re-runnable, not a half-correct SQL approximation.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c5f8a2d3e4b6"
down_revision: str | Sequence[str] | None = "b4e7c1a9d2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE member_profiles
        SET primary_chat_id = chat_id
        WHERE primary_chat_id IS NULL
        """
    )
    op.execute(
        """
        INSERT INTO member_chat_subscriptions (
            chat_id, member_profile_id, enabled, source, joined_at, created_at, updated_at
        )
        SELECT
            mp.chat_id,
            mp.id,
            mp.enabled,
            'migration',
            COALESCE(mp.created_at, now()),
            now(),
            now()
        FROM member_profiles mp
        ON CONFLICT (chat_id, member_profile_id) DO NOTHING
        """
    )
    op.execute(
        """
        UPDATE paper_comments pc
        SET chat_id = mp.chat_id
        FROM member_profiles mp
        WHERE pc.member_profile_id = mp.id
          AND pc.chat_id IS NULL
        """
    )
    op.execute(
        """
        UPDATE member_feedback mf
        SET chat_id = COALESCE(
            (
                SELECT mr.chat_id
                FROM member_recommendations mr
                WHERE mr.member_profile_id = mf.member_profile_id
                  AND mr.paper_id = mf.paper_id
                ORDER BY mr.recommended_at DESC
                LIMIT 1
            ),
            (
                SELECT mp.chat_id
                FROM member_profiles mp
                WHERE mp.id = mf.member_profile_id
            )
        )
        WHERE mf.chat_id IS NULL
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM member_chat_subscriptions WHERE source = 'migration'")
    op.execute("UPDATE member_profiles SET primary_chat_id = NULL")
    op.execute("UPDATE paper_comments SET chat_id = NULL")
    op.execute("UPDATE member_feedback SET chat_id = NULL")
