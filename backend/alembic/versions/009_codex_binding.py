"""Account-bound local Codex chats and durable dispatch receipts."""
from alembic import op
import sqlalchemy as sa

from app.db.types import GUID

revision = "009_codex_binding"
down_revision = "008_plan_origin"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "codex_bindings",
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", GUID(), nullable=False, unique=True),
        sa.Column("project_id", sa.String(255), nullable=False),
        sa.Column("thread_id", sa.String(255), nullable=False),
        sa.Column("project_name", sa.Text(), nullable=False),
        sa.Column("thread_name", sa.Text(), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "codex_messages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("client_message_id", GUID(), nullable=False),
        sa.Column("request_id", GUID(), unique=True, nullable=False),
        sa.Column("binding_id", GUID(), nullable=False),
        sa.Column("project_id", sa.String(255), nullable=False),
        sa.Column("thread_id", sa.String(255), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reply", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "client_message_id", name="uq_codex_user_request"),
        if_not_exists=True,
    )
    op.create_index("ix_codex_message_history", "codex_messages", ["user_id", "project_id", "thread_id", "id"],
                    if_not_exists=True)


def downgrade():
    op.drop_table("codex_messages")
    op.drop_table("codex_bindings")
