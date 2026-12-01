"""Personal topics, books, insights, and citations into the time journal."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import GUID


class KnowledgeNode(Base):
    __tablename__ = "knowledge_nodes"
    __table_args__ = (
        CheckConstraint("kind IN ('topic', 'book', 'insight')", name="kind"),
        CheckConstraint(
            "(kind = 'book' AND book_status IS NOT NULL AND book_status IN ('to_read', 'reading', 'finished'))"
            " OR (kind <> 'book' AND book_status IS NULL AND author IS NULL)", name="book_fields",
        ),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="different_parent"),
        Index("ix_knowledge_nodes_owner_created", "user_id", "created_at", "id"),
        Index("ix_knowledge_nodes_owner_parent", "user_id", "parent_id"),
    )

    id: Mapped[UUID] = mapped_column(GUID(), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"))
    parent_id: Mapped[UUID | None] = mapped_column(GUID(), ForeignKey("knowledge_nodes.id"))
    kind: Mapped[str] = mapped_column(String(12))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[str | None] = mapped_column(String(240))
    book_status: Mapped[str | None] = mapped_column(String(12))
    archived: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)
    # A first citation and count keep the paginated tree lightweight even for
    # a book linked to hundreds of reading sessions.
    source_type: Mapped[str | None] = mapped_column(String(12))
    source_id: Mapped[UUID | None] = mapped_column(GUID())
    source_count: Mapped[int] = mapped_column(default=0)
    create_fingerprint: Mapped[str] = mapped_column(String(64))
    last_update_fingerprint: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class KnowledgeSource(Base):
    __tablename__ = "knowledge_sources"
    __table_args__ = (
        CheckConstraint("source_type IN ('timelog', 'activity')", name="source_type"),
        Index("ix_knowledge_sources_record", "source_type", "source_id", "node_id"),
        Index("ix_knowledge_sources_node_created", "node_id", "created_at", "source_type", "source_id"),
    )

    node_id: Mapped[UUID] = mapped_column(
        GUID(), ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), primary_key=True
    )
    source_type: Mapped[str] = mapped_column(String(12), primary_key=True)
    # Keep the citation if its original is later deleted. The source reader
    # resolves it against the current owner and explicitly marks it unavailable.
    source_id: Mapped[UUID] = mapped_column(GUID(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
