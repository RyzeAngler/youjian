"""Pydantic media commands shared by Chat Completions and the local dispatcher."""

from dataclasses import dataclass
from typing import ClassVar

from pydantic import Field

from youjian.agent.interpret import VisualKind
from youjian.agent.structured import strict_model_schema
from youjian.models import MediaKind, Schema, ServiceName, Settings
from youjian.models.chat import VisualFraming
from youjian.providers.chat import ToolDefinition


class MediaCommand(Schema):
    """Each command declares its wire name, media kind, service and input fields."""

    name: ClassVar[str]
    kind: ClassVar[MediaKind]
    service: ClassVar[ServiceName]
    description: ClassVar[str]

    @classmethod
    def definition(cls) -> ToolDefinition:
        return {
            "type": "function",
            "function": {
                "name": cls.name,
                "description": cls.description,
                "parameters": strict_model_schema(cls),
                "strict": True,
            },
        }


class SendVoice(MediaCommand):
    description = (
        "把本轮正文合成一条连贯的语音。多条气泡会一起朗读。"
        "安慰、讲趣事等适合听到语气的时候，可以主动调用一次。"
    )

    name = "send_voice"
    kind = "audio"
    service = "tts"


class VisualCommand(MediaCommand):
    kind: ClassVar[VisualKind]
    prompt: str = Field(
        min_length=1, max_length=1000, pattern=r"\S", description="要拍摄的场景、构图和自然动作"
    )
    framing: VisualFraming = Field(
        description="角色本人出镜选 selfie，第一人称只拍景物或物品选 scene。"
    )


class SendPhoto(VisualCommand):
    description = "主动分享或应邀发送一张和聊天话题相关的日常照片。"

    name = "send_photo"
    kind = "image"
    service = "image"


class SendVideo(VisualCommand):
    description = "根据文字生成并发送一段角色自拍或第一人称短视频。"

    name = "send_video"
    kind = "video"
    service = "video"


# Keep function declaration order stable in requests and conversation histories.
COMMANDS = {command.name: command for command in (SendPhoto, SendVideo, SendVoice)}
SERVICE_BY_KIND = dict(sorted((command.kind, command.service) for command in COMMANDS.values()))


def media_enabled(settings: Settings, kind: MediaKind) -> bool:
    """Report whether the user permits a new attachment of this kind."""
    if kind == "audio":
        return settings.voice_enabled
    if kind == "video":
        return settings.video_enabled
    return True


@dataclass(frozen=True)
class MediaTools:
    """Capabilities offered for one conversation turn or visit."""

    available: frozenset[MediaKind]
    unconfigured: frozenset[MediaKind] = frozenset()

    @classmethod
    def for_settings(
        cls, settings: Settings, kinds: tuple[MediaKind, ...] = tuple(SERVICE_BY_KIND)
    ) -> "MediaTools":
        enabled = frozenset(kind for kind in kinds if media_enabled(settings, kind))
        available = frozenset(
            kind for kind in enabled if settings.services[SERVICE_BY_KIND[kind]].is_configured
        )
        return cls(available, enabled - available)

    @property
    def reply_mode(self) -> str:
        return "文字或语音（二选一）" if "audio" in self.available else "仅文字"

    def definitions(self) -> list[ToolDefinition]:
        return [cmd.definition() for cmd in COMMANDS.values() if cmd.kind in self.available]

    def visual_description(self) -> str:
        descriptions = []
        for command, label in ((SendPhoto, "照片"), (SendVideo, "视频")):
            if command.kind in self.available:
                descriptions.append(f"{label}工具 {command.name} 可用")
            elif command.kind in self.unconfigured:
                descriptions.append(f"{label}工具未配置")
            else:
                descriptions.append(f"{label}工具已关闭")
        return "；".join(descriptions)
