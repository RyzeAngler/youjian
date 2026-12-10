"""OpenAI-compatible dialogue, transcription, speech and image adapters."""

import asyncio
import base64
from collections.abc import Sequence
from typing import Literal, Protocol, TypedDict

from PIL import Image

from youjian.binary_media import audio_mime_type, image_mime_type
from youjian.models import MediaContent, ServiceConfig
from youjian.providers.transport import (
    AUDIO_LIMIT,
    IMAGE_LIMIT,
    ProviderHTTP,
    ServiceEndpoint,
    provider_error,
)

DEFAULT_VOICE = "nova"
_AUDIO_SUFFIX = {"audio/wav": "wav", "audio/webm": "webm", "audio/mp4": "mp4", "audio/ogg": "ogg"}


class ChatLine(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


class TextGenerator(Protocol):
    async def complete(self, config: ServiceConfig, messages: Sequence[ChatLine]) -> str: ...


class SpeechGenerator(Protocol):
    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent: ...


class Transcriber(Protocol):
    async def transcribe(self, config: ServiceConfig, audio: MediaContent) -> str: ...


class OpenAIModels:
    """Call the compatible HTTP shapes using the configuration of each operation."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def complete(self, config: ServiceConfig, messages: Sequence[ChatLine]) -> str:
        endpoint = ServiceEndpoint.from_config("llm", config)
        data = await self.http.json(
            endpoint,
            "POST",
            "/chat/completions",
            json={"model": endpoint.model, "messages": messages},
        )
        try:
            text = data["choices"][0]["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError
            return text.strip()
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise provider_error("llm") from exc

    async def transcribe(self, config: ServiceConfig, audio: MediaContent) -> str:
        endpoint = ServiceEndpoint.from_config("stt", config)
        suffix = _AUDIO_SUFFIX[audio.mime_type]
        data = await self.http.json(
            endpoint,
            "POST",
            "/audio/transcriptions",
            data={"model": endpoint.model, "response_format": "json"},
            files={"file": (f"recording.{suffix}", audio.data, audio.mime_type)},
        )
        try:
            text = data["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError
            return text.strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise provider_error("stt") from exc

    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent:
        endpoint = ServiceEndpoint.from_config("tts", config)
        content = await self.http.binary(
            endpoint,
            "POST",
            "/audio/speech",
            max_bytes=AUDIO_LIMIT,
            json={
                "model": endpoint.model,
                "input": text,
                "voice": voice or DEFAULT_VOICE,
                "response_format": "mp3",
            },
        )
        try:
            return MediaContent(content, audio_mime_type(content))
        except ValueError as exc:
            raise provider_error("tts") from exc

    async def check_image(self, config: ServiceConfig, prompt: str) -> None:
        """Check the provider accepted a one-image request."""
        await self._generate_image(config, prompt)

    async def image(self, config: ServiceConfig, prompt: str) -> MediaContent:
        image = await self._generate_image(config, prompt)
        try:
            inline = image.get("b64_json")
            if inline:
                binary = base64.b64decode(inline, validate=True)
            else:
                binary = await self.http.public_media("image", image["url"], IMAGE_LIMIT)
            if len(binary) > IMAGE_LIMIT:
                raise ValueError
            mime_type = await asyncio.to_thread(image_mime_type, binary)
            return MediaContent(binary, mime_type)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            raise provider_error("image") from exc

    async def _generate_image(self, config: ServiceConfig, prompt: str) -> dict[str, str]:
        endpoint = ServiceEndpoint.from_config("image", config)
        data = await self.http.json(
            endpoint,
            "POST",
            "/images/generations",
            max_bytes=IMAGE_LIMIT * 4 // 3 + 1024 * 1024,
            json={"model": endpoint.model, "prompt": prompt, "n": 1},
        )
        try:
            result = data["data"][0]
            usable = {
                key: value
                for key in ("b64_json", "url")
                if isinstance(value := result.get(key), str) and value
            }
            if usable:
                return usable
            raise ValueError
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise provider_error("image") from exc
