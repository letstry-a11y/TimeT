from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_serializer

from app.schemas.conversation import MessageLink

TargetID = Annotated[str, StringConstraints(min_length=1, max_length=255)]


class Choice(BaseModel):
    id: TargetID
    name: str


class Choices(BaseModel):
    items: list[Choice]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: TargetID
    thread_id: TargetID
    expected_binding_id: UUID | None


class Binding(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    project_id: str
    project_name: str
    thread_id: str
    thread_name: str


class BindingState(BaseModel):
    enabled: bool
    host_online: bool
    online: bool
    unavailable_reason: Literal["inbox_unavailable"] | None = None
    binding: Binding | None


class ChatTarget(BaseModel):
    project_id: TargetID
    thread_id: TargetID


class SendMessage(BaseModel):
    target: ChatTarget | None = None
    model_config = ConfigDict(extra="forbid")
    binding_id: UUID
    client_message_id: UUID
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Turn(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    binding_id: UUID
    client_message_id: UUID
    text: str
    created_at: datetime
    status: Literal["pending", "completed", "failed", "unknown"]
    reply: str | None
    error: str | None
    links: list[MessageLink] = Field(default_factory=list)

    @field_serializer("created_at", when_used="json")
    def utc_timestamp(self, value: datetime):
        return value.isoformat(timespec="milliseconds") + "Z"


class Turns(BaseModel):
    items: list[Turn]


class NativeMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str
    turn_id: str
    client_message_id: UUID | None = None
    links: list[MessageLink] = Field(default_factory=list)


class NativeHistory(BaseModel):
    status: Literal["pending", "ready"]
    items: list[NativeMessage]
