"""Add the personal knowledge tree and its citations without modifying existing journal rows."""
from alembic import op
import sqlalchemy as sa

from app.db.types import GUID

revision = "006_knowledge"
down_revision = "005_deliverables"
branch_labels = None
depends_on = None


def upgrade():
    # The application's startup create_all may already have created these same
    # tables on a database still stamped 005. Preserve any data written there.
    op.create_table(
        "knowledge_nodes",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_id", GUID(), sa.ForeignKey("knowledge_nodes.id")),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("author", sa.String(240)),
        sa.Column("book_status", sa.String(12)),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(12)),
        sa.Column("source_id", GUID()),
        sa.Column("source_count", sa.Integer(), nullable=False),
        sa.Column("create_fingerprint", sa.String(64), nullable=False),
        sa.Column("last_update_fingerprint", sa.String(64)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('topic', 'book', 'insight')", name="kind"),
        sa.CheckConstraint(
            "(kind = 'book' AND book_status IS NOT NULL AND book_status IN ('to_read', 'reading', 'finished'))"
            " OR (kind <> 'book' AND book_status IS NULL AND author IS NULL)", name="book_fields"),
        sa.CheckConstraint("parent_id IS NULL OR parent_id <> id", name="different_parent"),
        if_not_exists=True,
    )
    op.create_index("ix_knowledge_nodes_owner_created", "knowledge_nodes", ["user_id", "created_at", "id"], if_not_exists=True)
    op.create_index("ix_knowledge_nodes_owner_parent", "knowledge_nodes", ["user_id", "parent_id"], if_not_exists=True)
    op.create_table(
        "knowledge_sources",
        sa.Column("node_id", GUID(), sa.ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source_type", sa.String(12), primary_key=True),
        sa.Column("source_id", GUID(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("source_type IN ('timelog', 'activity')", name="source_type"),
        if_not_exists=True,
    )
    op.create_index("ix_knowledge_sources_record", "knowledge_sources", ["source_type", "source_id", "node_id"], if_not_exists=True)
    op.create_index("ix_knowledge_sources_node_created", "knowledge_sources",
                    ["node_id", "created_at", "source_type", "source_id"], if_not_exists=True)


def downgrade():
    op.drop_table("knowledge_sources")
    op.drop_table("knowledge_nodes")
