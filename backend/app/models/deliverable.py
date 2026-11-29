"""Planning information for the subset of tasks that are weekly/monthly outcomes."""
from datetime import date, datetime
from uuid import UUID
from sqlalchemy import Date, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.db.types import GUID


class Deliverable(Base):
    __tablename__ = "deliverables"
    task_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    parent_id: Mapped[UUID | None] = mapped_column(GUID(), ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    plan_id: Mapped[UUID | None] = mapped_column(GUID(), ForeignKey("time_logs.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(8))
    period_start: Mapped[date] = mapped_column(Date, index=True)
    acceptance: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime | None] = mapped_column(DateTime)
    progress_note: Mapped[str | None] = mapped_column(Text)
    next_step: Mapped[str | None] = mapped_column(Text)
    blocker: Mapped[str | None] = mapped_column(Text)
    next_followup_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    followup_state: Mapped[str] = mapped_column(String(16), default="none")
    followup_paused: Mapped[bool] = mapped_column(default=False)
    followup_explicit: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)


class DeliverableChange(Base):
    __tablename__ = "deliverable_changes"
    __table_args__ = (UniqueConstraint("user_id", "request_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"))
    task_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64))
    changes: Mapped[dict] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class HabitCadence(Base):
    __tablename__ = "habit_cadences"
    goal_id: Mapped[UUID] = mapped_column(GUID(), ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True)
    frequency: Mapped[int] = mapped_column(Integer)
    unit: Mapped[str] = mapped_column(String(12))
