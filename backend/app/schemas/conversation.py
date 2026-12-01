from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, field_serializer, model_validator

from app.schemas.knowledge import SourceType


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_message_id: UUID
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    context_node_id: UUID | None = None
    context_source_type: SourceType | None = None
    context_source_id: UUID | None = None
    reply_to_id: int | None = Field(None, gt=0, strict=True)

    @model_validator(mode="after")
    def check_context(self):
        if (self.context_source_id is None) != (self.context_source_type is None):
            raise ValueError("Supply both context_source_id and context_source_type")
        return self


class MessageLink(BaseModel):
    label: str
    href: str


class MessageReply(BaseModel):
    _pending: dict | None = PrivateAttr(default=None)
    status: Literal["saved", "answer", "clarify"]
    message: str
    links: list[MessageLink] = Field(default_factory=list)
    context_node_id: UUID | None = None
    context_source_type: SourceType | None = None
    context_source_id: UUID | None = None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    client_message_id: UUID
    text: str
    created_at: datetime
    reply: MessageReply

    @field_serializer("created_at", when_used="json")
    def utc_timestamp(self, value: datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class MessageHistory(BaseModel):
    items: list[MessageOut]
    has_more: bool
