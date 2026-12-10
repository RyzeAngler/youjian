"""Dialogue, transcription, speech and images over the OpenAI Python SDK."""

import asyncio
from collections.abc import Sequence

from youjian.binary_media import audio_mime_type
from youjian.models import MediaContent, ServiceConfig
from youjian.providers.chat import ChatLine as ChatLine
from youjian.providers.chat import ChatMessage, ChatTurn, JsonSchemaFormat, ToolDefinition
from youjian.providers.chat import TextGenerator as TextGenerator
from youjian.providers.images import GeneratedImage, read_image_response
from youjian.providers.inference_clients import openai_client, sdk_binary, sdk_chat_turn, sdk_json
from youjian.providers.transport import (
    AUDIO_LIMIT,
    IMAGE_LIMIT,
    ProviderHTTP,
    ServiceEndpoint,
    provider_error,
)

DEFAULT_VOICE = "nova"
_AUDIO_SUFFIX = {"audio/wav": "wav", "audio/webm": "webm", "audio/mp4": "mp4", "audio/ogg": "ogg"}


class OpenAIModels:
    """Adapt an OpenAI-compatible gateway using this operation's credentials."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def complete(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatLine],
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> str:
        return (
            await self.complete_turn(config, messages, response_format=response_format)
        ).require_text()

    async def complete_turn(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition] = (),
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> ChatTurn:
        endpoint = ServiceEndpoint.from_config("llm", config)
        completions = openai_client(self.http, endpoint).chat.completions
        return await sdk_chat_turn(
            endpoint,
            completions.with_streaming_response.create,
            messages,
            tools,
            response_format=response_format,
        )

    async def transcribe(self, config: ServiceConfig, audio: MediaContent) -> str:
        endpoint = ServiceEndpoint.from_config("stt", config)
        suffix = _AUDIO_SUFFIX[audio.mime_type]
        transcriptions = openai_client(self.http, endpoint).audio.transcriptions
        data = await sdk_json(
            "stt",
            transcriptions.with_streaming_response.create(
                model=endpoint.model,
                response_format="json",
                file=(f"recording.{suffix}", audio.data, audio.mime_type),
            ),
        )
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise provider_error("stt")
        return text.strip()

    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent:
        endpoint = ServiceEndpoint.from_config("tts", config)
        speech = openai_client(self.http, endpoint).audio.speech
        content = await sdk_binary(
            "tts",
            speech.with_streaming_response.create(
                model=endpoint.model,
                input=text,
                voice=voice or DEFAULT_VOICE,
                response_format="mp3",
            ),
            AUDIO_LIMIT,
        )
        try:
            return MediaContent(content, await asyncio.to_thread(audio_mime_type, content))
        except ValueError:
            raise provider_error("tts") from None

    async def check_image(self, config: ServiceConfig, prompt: str) -> None:
        image = await self._generate_image(config, prompt)
        await image.check_receipt(self.http)

    async def image(
        self, config: ServiceConfig, prompt: str, *, reference: MediaContent | None = None
    ) -> MediaContent:
        image = await self._generate_image(config, prompt, reference=reference)
        return await image.download(self.http)

    async def _generate_image(
        self, config: ServiceConfig, prompt: str, *, reference: MediaContent | None = None
    ) -> GeneratedImage:
        endpoint = ServiceEndpoint.from_config("image", config)
        images = openai_client(self.http, endpoint).images.with_streaming_response
        if reference is None:
            request = images.generate(model=endpoint.model, prompt=prompt, n=1)
        else:
            suffix = reference.mime_type.removeprefix("image/")
            request = images.edit(
                model=endpoint.model,
                prompt=prompt,
                n=1,
                image=(f"avatar.{suffix}", reference.data, reference.mime_type),
            )
        data = await sdk_json("image", request, IMAGE_LIMIT * 4 // 3 + 1024 * 1024)
        return read_image_response(data)
