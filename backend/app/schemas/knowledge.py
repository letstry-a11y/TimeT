from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, field_serializer, model_validator,
)

Kind = Literal["topic", "book", "insight"]
BookStatus = Literal["to_read", "reading", "finished"]
SourceType = Literal["timelog", "activity"]
ArchiveFilter = Literal["active", "archived", "all"]
PeriodBasis = Literal["added", "source"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Author = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


class KnowledgeWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(0, ge=0, strict=True, validation_alias=AliasChoices("expected_version", "version"))
    kind: Kind | None = None
    title: Title | None = None
    body: str | None = Field(None, max_length=40000)
    parent_id: UUID | None = None
    author: Author | None = None
    book_status: BookStatus | None = None
    archived: bool | None = None
    source_type: SourceType | None = None
    source_id: UUID | None = None

    @model_validator(mode="after")
    def check_input(self):
        if (self.source_type is None) != (self.source_id is None):
            raise ValueError("Supply source_type and source_id together")
        if any(getattr(self, key) is None for key in self.model_fields_set & {"title", "body", "kind", "archived"}):
            raise ValueError("Title, body, kind and archived cannot be null")
        return self


def utc(value: datetime | None):
    if value is None:
        return None
    stamp = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return stamp.isoformat().replace("+00:00", "Z")


class KnowledgeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    kind: Kind
    title: str
    parent_id: UUID | None
    author: str | None
    book_status: BookStatus | None
    archived: bool
    source_type: SourceType | None
    source_id: UUID | None
    source_count: int
    version: int
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at", when_used="json")
    def serialize_utc(self, value):
        return utc(value)


class KnowledgeView(KnowledgeSummary):
    body: str


class SourceView(BaseModel):
    source_type: SourceType
    source_id: UUID
    available: bool
    day: date | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    note: str | None = None
    goal_id: UUID | None = None
    goal_title: str | None = None
    year: int | None = None
    quarter: int | None = None

    @field_serializer("start_time", "end_time", when_used="json")
    def serialize_utc(self, value):
        return utc(value)
