from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import GUID


class ConversationMessage(Base):
    """A single authenticated turn and its durable domain receipt."""
    __tablename__ = "conversation_messages"
    __table_args__ = (
        UniqueConstraint("user_id", "client_message_id", name="uq_conversation_user_request"),
        Index("ix_conversation_user_id_cursor", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"))
    client_message_id: Mapped[UUID] = mapped_column(GUID())
    fingerprint: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    reply: Mapped[dict] = mapped_column(JSON)
    # Data needed to resume a partially specified command. Never exposed as a receipt.
    pending: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
