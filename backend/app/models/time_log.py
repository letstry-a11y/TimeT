import uuid
from datetime import datetime
from enum import Enum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Text, DateTime, ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db.base import Base
from app.db.types import GUID, TolerantEnum

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.goal import Goal
    from app.models.task import Task


class TimeLogType(str, Enum):
    CLOCK_IN = "clock_in"  # Real-time clock in/out
    MANUAL = "manual"      # Manual entry
    PLANNED = "planned"    # Planned task


class TimeLogStatus(str, Enum):
    PENDING = "pending"           # 待完成
    COMPLETED = "completed"       # 已完成
    NOT_COMPLETED = "not_completed"  # 未完成


class PlanOrigin(Base):
    __tablename__ = "time_log_plan_origins"

    log_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("time_logs.id", ondelete="CASCADE"), primary_key=True)
    # Both values stay unknown if an already completed legacy plan is reopened.
    start_time: Mapped[Optional[datetime]] = mapped_column(DateTime)
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime)


class TimeLog(Base):
    __tablename__ = "time_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID(), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        GUID(), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )

    log_type: Mapped[TimeLogType] = mapped_column(
        TolerantEnum(TimeLogType), nullable=False, default=TimeLogType.CLOCK_IN
    )

    # Status for planned tasks
    status: Mapped[Optional[TimeLogStatus]] = mapped_column(
        TolerantEnum(TimeLogStatus), nullable=True, default=None
    )

    # Time tracking
    start_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    duration_minutes: Mapped[Optional[float]] = mapped_column(Numeric(10, 2), nullable=True)

    # Content
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tags: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)  # Comma-separated

    # Tracking state
    is_running: Mapped[bool] = mapped_column(default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="time_logs")
    goal: Mapped["Goal"] = relationship("Goal", back_populates="time_logs")
    task: Mapped["Task"] = relationship("Task", back_populates="time_logs")
    plan_origin: Mapped[Optional[PlanOrigin]] = relationship(lazy="joined", cascade="all, delete-orphan")

    @property
    def original_start_time(self) -> Optional[datetime]:
        return self.plan_origin.start_time if self.plan_origin else None

    @property
    def original_end_time(self) -> Optional[datetime]:
        return self.plan_origin.end_time if self.plan_origin else None
