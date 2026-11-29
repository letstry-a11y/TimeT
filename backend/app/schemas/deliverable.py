from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from app.models.task import TaskStatus

Kind = Literal["week", "month"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
RequestKey = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    due_date: date | None = None
    due_at: AwareDatetime | None = None
    parent_id: UUID | None = None
    plan_id: UUID | None = None
    next_step: Text | None = None
    progress_note: Text | None = None
    blocker: Text | None = None
    next_followup_at: AwareDatetime | None = None
    followup_paused: bool = False


class DeliverableCreate(Fields):
    request_id: RequestKey
    goal_id: UUID
    kind: Kind
    period_start: date
    title: Title
    acceptance: Text


class DeliverablePatch(Fields):
    request_id: RequestKey
    version: int = Field(ge=1)
    confirm_plan_id: UUID | None = None
    goal_id: UUID | None = None
    kind: Kind | None = None
    period_start: date | None = None
    title: Title | None = None
    acceptance: Text | None = None
    status: TaskStatus | None = None
    followup_state: Literal["pending", "scheduled", "sent"] | None = None


class HabitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frequency: int = Field(ge=1, le=100)
    unit: Literal["sessions", "days"]
