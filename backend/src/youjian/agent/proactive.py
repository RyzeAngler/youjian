"""Generate non-event proactive messages from the current persona and chat context."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from youjian.agent.interpret import prohibited_media
from youjian.agent.prompts import compact_json, local_time_label, relationship_description
from youjian.models import ApiError, MediaContent, ServiceConfig, Settings
from youjian.observability import event
from youjian.providers.chat import ChatLine, TextGenerator


class ImageGenerator(Protocol):
    async def image(self, config: ServiceConfig, prompt: str) -> MediaContent: ...


class ProactiveComposer:
    """Write one gentle check-in or share one previously unmentioned daily detail."""

    def __init__(self, model: TextGenerator, images: ImageGenerator) -> None:
        self.model = model
        self.images = images

    async def compose(
        self,
        kind: Literal["emotion", "life"],
        settings: Settings,
        recent: Sequence[ChatLine],
        now: datetime,
        *,
        with_photo: bool,
    ) -> tuple[str, MediaContent | None]:
        guidance = (
            "用户前面有点累或心烦。接着对话轻轻关心一句，别催回、别追问，也别诊断。"
            if kind == "emotion"
            else "从自己刚才的日常里挑一个小细节随口分享，比如下厨、看书或天气。别只问用户在干嘛。"
        )
        local = local_time_label(now.astimezone(ZoneInfo(settings.timezone)))
        messages: list[ChatLine] = [
            {
                "role": "system",
                "content": (
                    f"你是{settings.persona.name}。{relationship_description(settings.persona)}\n"
                    "你准备在聊天里主动发一句话。尊重对方的节奏，不提对方多久没回。"
                    "只写一条 40 字左右的自然聊天消息，纯文本，不加引号、旁白或标签。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"{guidance}\n用户当地时间：{local}\n最近的聊天：{compact_json(recent)}"
                ),
            },
        ]
        text = (await self.model.complete(settings.services["llm"], messages)).strip()
        image_config = settings.services["image"]
        user_text = next(
            (line["content"] for line in reversed(recent) if line["role"] == "user"), ""
        )
        if not (
            text
            and with_photo
            and image_config.is_configured
            and "image" not in prohibited_media(user_text)
        ):
            return text, None

        try:
            async with asyncio.timeout(15):
                photo = await self.images.image(
                    image_config,
                    f"第一人称视角随手拍的日常手机照片，和这条消息相关：{text}。"
                    "只拍眼前的物品或景色，自然光，无人物、字幕或水印。",
                )
        except (ApiError, TimeoutError):
            event("proactive.photo.failed", level=logging.WARNING)
            photo = None
        return text, photo
