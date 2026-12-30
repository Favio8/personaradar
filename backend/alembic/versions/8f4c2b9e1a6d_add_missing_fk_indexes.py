"""Add missing foreign key indexes for hot queries and cascade deletes.

Revision ID: 8f4c2b9e1a6d
Revises: 7c9e4a1f2b3d
Create Date: 2026-12-30 12:40:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8f4c2b9e1a6d"
down_revision: str | None = "7c9e4a1f2b3d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("ix_support_attachments_entry_id", "support_attachments", ["entry_id"]),
    ("ix_support_upload_sessions_ticket_id", "support_upload_sessions", ["ticket_id"]),
    (
        "ix_support_upload_sessions_result_ticket_id",
        "support_upload_sessions",
        ["result_ticket_id"],
    ),
    (
        "ix_support_upload_sessions_result_entry_id",
        "support_upload_sessions",
        ["result_entry_id"],
    ),
    ("ix_hot_publisher_first_seen_feed_id", "hot_publisher_first_seen", ["feed_id"]),
    ("ix_paper_reviews_document_id", "paper_reviews", ["document_id"]),
    ("ix_member_recommendations_review_id", "member_recommendations", ["review_id"]),
    ("ix_paper_classic_slots_member_profile_id", "paper_classic_slots", ["member_profile_id"]),
    ("ix_paper_classic_slots_recommendation_id", "paper_classic_slots", ["recommendation_id"]),
    ("ix_follow_group_bindings_entity_id", "follow_group_bindings", ["entity_id"]),
)


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns, unique=False, if_not_exists=True)


def downgrade() -> None:
    for name, table, _columns in reversed(_INDEXES):
        op.drop_index(name, table_name=table, if_exists=True)
