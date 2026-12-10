"""Generate spoken chat replies through the Ark audio generation interface."""

import asyncio
from dataclasses import replace

from arkruntime._response import async_to_streamed_response_wrapper
from arkruntime.types.audio_generation import AudioRole, ContentParam

from youjian.binary_media import audio_mime_type
from youjian.models import MediaContent, ServiceConfig
from youjian.providers.endpoints import ark_audio_api_root
from youjian.providers.inference_clients import ark_client, sdk_json
from youjian.providers.transport import AUDIO_LIMIT, ProviderHTTP, ServiceEndpoint, provider_error


class ArkSpeech:
    """Request an audio clip and retrieve it from the URL in the response."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent:
        """Generate a WAV clip from the dialogue and optional voice reference."""
        endpoint = ServiceEndpoint.from_config("tts", config)
        endpoint = replace(endpoint, base_url=ark_audio_api_root(endpoint.base_url))
        audio = ark_client(self.http, endpoint).audio_generation
        # This resource returns JSON and has no built-in streaming accessor in arkruntime 0.28.
        create = async_to_streamed_response_wrapper(audio.create)
        response = await sdk_json(
            "tts",
            create(
                model=endpoint.model,
                content=_speech_content(text, voice),
                output_format="wav",
                audio_config={
                    "sample_rate": 44_100,
                    "speech_rate": 0,
                    "loudness_rate": 0,
                    "pitch_rate": 0,
                },
                watermark=False,
                timeout=300,
            ),
        )
        try:
            url = response["content"]["audios"][0]["url"]
        except (IndexError, KeyError, TypeError):
            raise provider_error("tts") from None
        if not isinstance(url, str) or not url:
            raise provider_error("tts")
        data = await self.http.public_media("tts", url, AUDIO_LIMIT)
        try:
            return MediaContent(data, await asyncio.to_thread(audio_mime_type, data))
        except ValueError:
            raise provider_error("tts") from None


def _speech_content(text: str, voice: str | None) -> list[ContentParam]:
    prompt = f"用自然的聊天语气逐字朗读下面的台词。只输出干净的人声。\n台词：{text}"
    if not voice:
        return [{"type": "text", "text": prompt}]
    reference = voice if voice.startswith(("speaker://", "file://")) else f"speaker://{voice}"
    return [
        {"type": "text", "text": f"使用 @音频1 的音色。{prompt}"},
        {
            "type": "audio_url",
            "role": AudioRole.reference_audio,
            "audio_url": {"url": reference},
        },
    ]
