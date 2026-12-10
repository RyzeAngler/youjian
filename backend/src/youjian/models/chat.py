"""Conversations, messages and typed media parts."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal, TypedDict
from uuid import UUID

from pydantic import Field

from .common import ErrorView, NonBlank, Schema

MediaKind = Literal["audio", "image", "video"]
VisualFraming = Literal["selfie", "scene"]


class ChatLine(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


class TextMessageInput(Schema):
    text: NonBlank


class Conversation(Schema):
    id: UUID
    character_name: str


class ConversationList(Schema):
    items: list[Conversation]


class ConversationVisit(Schema):
    id: UUID
    created_at: datetime
    greeting_message_id: UUID | None


class MediaRef(Schema):
    id: UUID
    url: str
    mime_type: str


@dataclass(frozen=True)
class MediaContent:
    """A binary media asset at a provider or upload boundary."""

    data: bytes = field(repr=False)
    mime_type: str


class TextPart(Schema):
    type: Literal["text"] = "text"
    text: NonBlank


class MediaPart(Schema):
    type: MediaKind
    media: MediaRef


class ErrorPart(Schema):
    type: Literal["error"] = "error"
    error: ErrorView


MessagePart = Annotated[TextPart | MediaPart | ErrorPart, Field(discriminator="type")]


class Message(Schema):
    id: UUID
    role: Literal["user", "assistant"]
    created_at: datetime
    reply_to_message_id: UUID | None = None
    parts: list[MessagePart] = Field(min_length=1)


class MessagePage(Schema):
    items: list[Message]
    older_cursor: str | None
    newer_cursor: str
    has_more: bool
