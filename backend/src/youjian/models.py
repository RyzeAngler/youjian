"""Shared types for the chat API, provider adapters, and persistence."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

ServiceName = Literal["llm", "stt", "tts", "image", "video"]
ReplyMode = Literal["text", "audio", "both"]
MemoryKind = Literal["preference", "fact", "event"]
MediaKind = Literal["audio", "image", "video"]
SERVICES: tuple[ServiceName, ...] = ("llm", "stt", "tts", "image", "video")


def nonblank(value: str) -> str:
    """Keep user text intact while rejecting blank fields."""
    if not value.strip():
        raise ValueError("blank text")
    return value


def provider_url(value: str) -> str:
    """Validate the URL of an HTTP API root."""
    url = urlsplit(value)
    # Port access also rejects invalid forms such as :abc and :99999.
    _ = url.port
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or any(char.isspace() for char in value)
    ):
        raise ValueError("invalid provider URL")
    return value


def timezone_name(value: str) -> str:
    """Validate a real IANA time zone."""
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("unknown time zone") from exc
    return value


NonBlank = Annotated[str, StringConstraints(min_length=1), AfterValidator(nonblank)]
ProviderURL = Annotated[NonBlank, AfterValidator(provider_url)]
TimeZone = Annotated[NonBlank, AfterValidator(timezone_name)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Patch(Schema):
    @model_validator(mode="after")
    def require_change(self) -> Self:
        """Reject empty patch objects, including nested objects."""
        if not self.model_fields_set:
            raise ValueError("empty patch")
        return self


class TextMessageInput(Schema):
    text: NonBlank


class DialogueExample(Schema):
    user: NonBlank
    assistant: NonBlank


class Persona(Schema):
    name: NonBlank
    description: NonBlank
    dialogue_examples: list[DialogueExample]


class PersonaPatch(Patch):
    name: NonBlank | None = None
    description: NonBlank | None = None
    dialogue_examples: list[DialogueExample] | None = None

    @model_validator(mode="after")
    def disallow_null(self) -> Self:
        """Omitted values may default internally, but these fields cannot be cleared."""
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("null persona field")
        return self


class ServiceConfig(Schema):
    base_url: ProviderURL | None = None
    model: NonBlank | None = None
    api_key: SecretStr | None = None

    @field_validator("api_key")
    @classmethod
    def require_nonblank_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            nonblank(value.get_secret_value())
        return value


class ServiceConfigPatch(ServiceConfig, Patch):
    pass


class SettingsPatch(Patch):
    reply_mode: ReplyMode | None = None
    voice_id: NonBlank | None = None
    timezone: TimeZone | None = None
    persona: PersonaPatch | None = None
    services: dict[ServiceName, ServiceConfigPatch] | None = None

    @model_validator(mode="after")
    def disallow_null_or_empty_groups(self) -> Self:
        """Allow null only for a voice or one of the service configuration values."""
        for name in self.model_fields_set - {"voice_id"}:
            if getattr(self, name) is None:
                raise ValueError("null settings field")
        if self.services == {}:
            raise ValueError("empty service patch")
        return self


class ServiceConfigView(Schema):
    base_url: str | None
    model: str | None
    has_api_key: bool


class SettingsView(Schema):
    reply_mode: ReplyMode
    voice_id: str | None
    timezone: str
    persona: Persona
    services: dict[ServiceName, ServiceConfigView]


def default_persona() -> Persona:
    """Set the first-run character and tone examples."""
    return Persona(
        name="小满",
        description=(
            "小满是个温柔、有点俏皮的成年女生。平时喜欢下厨，周末偶尔去公园走走。"
            "和对方关系亲近，用日常口语，想到什么就说一两句。听见烦心事先听对方说完。"
        ),
        dialogue_examples=[
            DialogueExample(
                user="今天面试答得一团糟。",
                assistant="哪一段让你觉得糟呀？慢慢说，我听着。",
            )
        ],
    )


class Settings(Schema):
    """Server-side settings, including credentials excluded from public responses."""

    reply_mode: ReplyMode = "text"
    voice_id: NonBlank | None = None
    timezone: TimeZone = "Asia/Shanghai"
    persona: Persona = Field(default_factory=default_persona)
    services: dict[ServiceName, ServiceConfig] = Field(
        default_factory=lambda: {service: ServiceConfig() for service in SERVICES}
    )

    def with_patch(self, patch: SettingsPatch) -> "Settings":
        """Recursively merge present values, including explicit nulls."""
        updates = patch.model_dump(exclude_unset=True, exclude={"persona", "services"})
        if patch.persona is not None:
            updates["persona"] = Persona.model_validate(
                {**self.persona.model_dump(), **patch.persona.model_dump(exclude_unset=True)}
            )
        if patch.services is not None:
            updates["services"] = {
                name: config.model_copy(update=patch.services[name].model_dump(exclude_unset=True))
                if name in patch.services
                else config
                for name, config in self.services.items()
            }
        return self.model_copy(update=updates)

    def public_view(self) -> SettingsView:
        """Expose key presence without exposing the keys themselves."""
        return SettingsView(
            reply_mode=self.reply_mode,
            voice_id=self.voice_id,
            timezone=self.timezone,
            persona=self.persona,
            services={
                name: ServiceConfigView(
                    base_url=config.base_url,
                    model=config.model,
                    has_api_key=config.api_key is not None,
                )
                for name, config in self.services.items()
            },
        )


class ErrorView(Schema):
    code: str
    message: str
    service: ServiceName | None = None


class ApiError(Exception):
    """A safe problem response for API clients and chat bubbles."""

    def __init__(
        self, status_code: int, code: str, message: str, service: ServiceName | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = ErrorView(code=code, message=message, service=service)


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


class MemoryItem(Schema):
    id: UUID
    kind: MemoryKind
    fact: str
    updated_at: datetime


class MemoryList(Schema):
    items: list[MemoryItem]


class ServiceCheckResult(Schema):
    service: ServiceName
    status: Literal["ok"] = "ok"
    sample_audio: MediaRef | None = None
