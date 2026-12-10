"""Server settings, public views, patches and character defaults."""

from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, Field, SecretStr, StrictBool, field_validator, model_validator

from .chat import MediaRef
from .common import NonBlank, Patch, Schema, ServiceName, nonblank

SERVICES: tuple[ServiceName, ...] = ("llm", "stt", "tts", "image", "video")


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


ProviderURL = Annotated[NonBlank, AfterValidator(provider_url)]
TimeZone = Annotated[NonBlank, AfterValidator(timezone_name)]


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

    @property
    def is_configured(self) -> bool:
        """Whether the model, endpoint and credentials needed for a request are present."""
        return bool(self.base_url and self.model and self.api_key is not None)

    @field_validator("api_key")
    @classmethod
    def require_nonblank_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            nonblank(value.get_secret_value())
        return value


class ServiceConfigPatch(ServiceConfig, Patch):
    """Validate supplied service settings and retain which fields the caller edited."""


class SettingsPatch(Patch):
    voice_enabled: StrictBool = False
    video_enabled: StrictBool = False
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


class VoiceOption(Schema):
    id: NonBlank
    label: NonBlank


class VoiceOptions(Schema):
    items: list[VoiceOption]


class SettingsView(Schema):
    voice_enabled: bool
    video_enabled: bool
    voice_id: str | None
    timezone: str
    persona: Persona
    services: dict[ServiceName, ServiceConfigView]


def handoff_persona() -> Persona:
    """Return the original Xiaoyou profile for migration matching."""
    return Persona(
        name="小又",
        description=(
            "27岁，在城市里独居做视觉设计，性格清冷但心细。聊天简短克制，不喜欢说教，"
            "遇到对方烦心时会先安静听完，记住对方随口提过的小事，偶尔分享自己做饭或发呆的日常。"
        ),
        dialogue_examples=[
            DialogueExample(
                user="今天面试答得一团糟。", assistant="哪一段让你觉得糟呀？慢慢说，我听着。"
            ),
            DialogueExample(
                user="加班刚回来，累死了。", assistant="辛苦了，先洗个热水澡躺着吧，晚饭吃了吗？"
            ),
            DialogueExample(user="在干嘛呢", assistant="刚泡完茶坐在窗边发呆，你忙完了？"),
        ],
    )


def default_persona() -> Persona:
    """Extend the first-run character with her relationship and everyday chats."""
    persona = handoff_persona()
    persona.description += "她是用户的虚拟女友，偶尔会说想你，也把两个人说好的事放在心上。"
    persona.dialogue_examples.extend(
        [
            DialogueExample(
                user="刚回到家，路上有点想你。",
                assistant="我刚才也想你来着。茶还热着，你要是还不困，就陪我聊会儿？",
            ),
            DialogueExample(
                user="周五晚上八点一起看电影吧。",
                assistant="好，周五八点，咱们在这儿见。电影你挑，我等着听你吐槽。",
            ),
        ]
    )
    return persona


def _origin(url: str | None) -> tuple[str, str | None, int] | None:
    if url is None:
        return None
    parts = urlsplit(url)
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port


def update_service(current: ServiceConfig, patch: ServiceConfigPatch) -> ServiceConfig:
    fields = patch.model_dump(exclude_unset=True)
    if (
        current.base_url is not None
        and "base_url" in fields
        and _origin(current.base_url) != _origin(patch.base_url)
    ):
        # A credential belongs to one origin. An explicit replacement applies to the new origin.
        fields.setdefault("api_key", None)
    return current.model_copy(update=fields)


class Settings(Schema):
    """Server-side settings, including credentials excluded from public responses."""

    voice_enabled: bool = False
    video_enabled: bool = False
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
            services = {
                name: update_service(config, patch.services[name])
                if name in patch.services
                else config
                for name, config in self.services.items()
            }
            updates["services"] = services
            tts_patch = patch.services.get("tts")
            if tts_patch and (
                services["tts"] != self.services["tts"]
                or ("api_key" in tts_patch.model_fields_set and tts_patch.api_key is None)
            ):
                # Voice IDs belong to one model and account. A PATCH may supply a new pair.
                updates.setdefault("voice_id", None)
        return self.model_copy(update=updates)

    def public_view(self) -> SettingsView:
        """Expose key presence without exposing the keys themselves."""
        return SettingsView(
            voice_enabled=self.voice_enabled,
            video_enabled=self.video_enabled,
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


class ServiceCheckResult(Schema):
    service: ServiceName
    status: Literal["ok"] = "ok"
    sample_audio: MediaRef | None = None
