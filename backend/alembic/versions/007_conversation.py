"""Store each user's conversation with idempotent receipts."""
from alembic import op
import sqlalchemy as sa

from app.db.types import GUID

revision = "007_conversation"
down_revision = "006_knowledge"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("client_message_id", GUID(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("reply", sa.JSON(), nullable=False),
        sa.Column("pending", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "client_message_id", name="uq_conversation_user_request"),
        if_not_exists=True,
    )
    op.create_index("ix_conversation_user_id_cursor", "conversation_messages", ["user_id", "id"], if_not_exists=True)


def downgrade():
    op.drop_table("conversation_messages")
