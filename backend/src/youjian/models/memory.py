"""Facts, preferences, events, and validated changes to memory."""

from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, ValidationInfo, field_validator, model_validator

from .common import NonBlank, Schema

MemoryKind = Literal["preference", "fact", "event"]


class MemoryItem(Schema):
    id: UUID
    kind: MemoryKind
    fact: str
    updated_at: datetime
    event_at: datetime | None = None
    follow_up_after: datetime | None = None
    status: Literal["pending", "followed_up"] | None = None


class MemoryList(Schema):
    items: list[MemoryItem]


class MemoryOperation(Schema):
    """A validated addition, correction or soft invalidation."""

    action: Literal["add", "update", "invalidate"]
    target_id: UUID | None = None
    kind: MemoryKind | None = None
    fact: NonBlank | None = Field(default=None, max_length=500)
    event_at: datetime | None = None
    follow_up_after: datetime | None = None

    @field_validator("event_at", "follow_up_after", mode="before")
    @classmethod
    def event_time(cls, value: object, info: ValidationInfo) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime):
            raise ValueError("expected an ISO-8601 datetime")
        if value.utcoffset() is None:
            zone = info.context
            if not isinstance(zone, ZoneInfo):
                raise ValueError("event times require a timezone")
            value = value.replace(tzinfo=zone)
        try:
            return value.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("event time lies outside the supported calendar") from exc

    @model_validator(mode="after")
    def check_operation(self) -> Self:
        if (self.action == "add") != (self.target_id is None):
            raise ValueError("only corrections and invalidations should reference a memory")
        if self.action == "invalidate":
            return self
        if self.kind is None or self.fact is None:
            raise ValueError("memory writes require a kind and a fact")
        if self.kind == "event":
            if (
                self.event_at is None
                or self.follow_up_after is None
                or self.follow_up_after <= self.event_at
            ):
                raise ValueError("follow-up must be after the event starts")
        elif self.event_at is not None or self.follow_up_after is not None:
            raise ValueError("only events can carry schedule information")
        return self
