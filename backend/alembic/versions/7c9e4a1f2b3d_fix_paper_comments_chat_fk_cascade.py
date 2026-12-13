"""Change paper_comments.chat_id FK ondelete from SET NULL to CASCADE."""

from alembic import op

revision = "7c9e4a1f2b3d"
down_revision = "607bca5c0a21"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("fk_paper_comments_chat_id", "paper_comments", type_="foreignkey")
    op.create_foreign_key(
        "fk_paper_comments_chat_id",
        "paper_comments",
        "feishu_chats",
        ["chat_id"],
        ["chat_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_paper_comments_chat_id", "paper_comments", type_="foreignkey")
    op.create_foreign_key(
        "fk_paper_comments_chat_id",
        "paper_comments",
        "feishu_chats",
        ["chat_id"],
        ["chat_id"],
        ondelete="SET NULL",
    )
