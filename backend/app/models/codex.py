"""Account selection and at-most-once delivery receipts for a local Codex host."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import GUID


class CodexBinding(Base):
    __tablename__ = "codex_bindings"

    user_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    id: Mapped[UUID] = mapped_column(GUID(), unique=True, default=uuid4)
    project_id: Mapped[str] = mapped_column(String(255))
    thread_id: Mapped[str] = mapped_column(String(255))
    project_name: Mapped[str] = mapped_column(Text)
    thread_name: Mapped[str] = mapped_column(Text)


class CodexMessage(Base):
    __tablename__ = "codex_messages"
    __table_args__ = (
        UniqueConstraint("user_id", "client_message_id", name="uq_codex_user_request"),
        Index("ix_codex_message_history", "user_id", "project_id", "thread_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"))
    client_message_id: Mapped[UUID] = mapped_column(GUID())
    request_id: Mapped[UUID] = mapped_column(GUID(), unique=True, default=uuid4)
    binding_id: Mapped[UUID] = mapped_column(GUID())
    project_id: Mapped[str] = mapped_column(String(255))
    thread_id: Mapped[str] = mapped_column(String(255))
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    reply: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
