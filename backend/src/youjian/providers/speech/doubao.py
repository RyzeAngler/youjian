"""Recognize browser recordings and generate voice messages with Doubao Speech."""

import asyncio
import base64
import gzip
import json
import ssl
import zlib
from io import BytesIO
from itertools import chain
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import av
import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus, WebSocketException

from youjian.binary_media import audio_mime_type
from youjian.models import ApiError, MediaContent, ServiceConfig
from youjian.providers.transport import (
    AUDIO_LIMIT,
    JSON_LIMIT,
    ProviderHTTP,
    ServiceEndpoint,
    decode_json,
    provider_error,
    provider_status_error,
)

PCM_RATE = 16_000
_ASR_SUFFIX = "/sauc/bigmodel_nostream"
_TTS_PATH = "/api/v3/tts/create"
_PCM_BYTES_PER_SAMPLE = 2
_PCM_PACKET_BYTES = PCM_RATE * _PCM_BYTES_PER_SAMPLE // 5
_INPUT_FORMATS = {
    "audio/mp4": "mov",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/webm": "matroska",
}
_INIT_FRAME = b"\x11\x10\x11\x00"
_AUDIO_FRAME = b"\x11\x20\x01\x00"
_LAST_AUDIO_FRAME = b"\x11\x22\x01\x00"


def _speech_root(endpoint: ServiceEndpoint, path: str) -> str:
    return endpoint.base_url.removesuffix(path).removesuffix("/api/v3")


def _speech_headers(endpoint: ServiceEndpoint) -> dict[str, str]:
    return {
        "X-Api-Key": endpoint.api_key,
        "X-Api-Request-Id": str(uuid4()),
    }


class DoubaoVoice:
    """Use native speech recognition and audio generation with a voice API key."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def transcribe(self, config: ServiceConfig, audio: MediaContent) -> str:
        """Stream a completed local recording to the final-result ASR endpoint."""
        endpoint = ServiceEndpoint.from_config("stt", config)
        base = urlsplit(endpoint.base_url)
        path = base.path
        if not path.endswith(_ASR_SUFFIX):
            root = path if path.endswith(("/api/v3", "/api/v3/plan")) else path + "/api/v3"
            path = root + _ASR_SUFFIX
        scheme = "wss" if base.scheme == "https" else "ws"
        url = urlunsplit((scheme, base.netloc, path, "", ""))
        headers = {**_speech_headers(endpoint), "X-Api-Resource-Id": endpoint.model}
        try:
            pcm = await asyncio.to_thread(pcm_audio, audio)
            tls = (
                httpx.create_ssl_context(trust_env=self.http.client.trust_env)
                if scheme == "wss"
                else None
            )
            async with (
                asyncio.timeout(90),
                connect(
                    url,
                    additional_headers=headers,
                    max_size=JSON_LIMIT,
                    ssl=tls,
                    proxy=None,
                ) as socket,
            ):
                await socket.send(_asr_frame(_INIT_FRAME, _asr_options()))
                _asr_result(await socket.recv())
                return await _transcript(socket, pcm)
        except InvalidStatus as exc:
            raise provider_status_error("stt", exc.response.status_code) from None
        except ssl.SSLError:
            raise provider_error("stt", "provider_tls_error") from None
        except (TimeoutError, WebSocketException, EOFError, OSError, ValueError, zlib.error):
            raise provider_error("stt") from None

    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent:
        """Generate a voice clip through the HTTP audio generation interface."""
        endpoint = ServiceEndpoint.from_config("tts", config)
        body = await self.http.json(
            endpoint,
            "POST",
            _TTS_PATH,
            base_url=_speech_root(endpoint, _TTS_PATH),
            headers=_speech_headers(endpoint),
            max_bytes=AUDIO_LIMIT * 4 // 3 + JSON_LIMIT,
            timeout=300,
            json=_synthesis_request(endpoint.model, text, voice),
        )
        return await self._speech_audio(body)

    async def _speech_audio(self, body: object) -> MediaContent:
        if not isinstance(body, dict):
            raise provider_error("tts")
        code = body.get("code", 0)
        if code not in (0, 20_000_000):
            raise provider_status_error("tts", None, code)
        try:
            if isinstance(encoded := body.get("audio"), str) and encoded:
                audio = base64.b64decode(encoded, validate=True)
            elif isinstance(url := body.get("url"), str) and url:
                audio = await self.http.public_media("tts", url, AUDIO_LIMIT)
            else:
                raise ValueError
            if len(audio) > AUDIO_LIMIT:
                raise ValueError
            return MediaContent(audio, await asyncio.to_thread(audio_mime_type, audio))
        except ValueError:
            raise provider_error("tts") from None


def _synthesis_request(model: str, text: str, voice: str | None) -> dict[str, object]:
    speaker = "使用 @音频1 的音色" if voice else "用自然、亲切的成年女性口吻"
    text_prompt = f"{speaker}录一条日常聊天语音。只有干净的人声，逐字读出台词。\n台词：{text}"
    if len(text_prompt) > 3000:
        raise provider_error("tts", "provider_invalid_request")
    body: dict[str, object] = {
        "model": model,
        "text_prompt": text_prompt,
        "audio_config": {"format": "wav", "sample_rate": 24_000},
    }
    if voice:
        body["references"] = [{"speaker": voice}]
    return body


def pcm_audio(audio: MediaContent) -> bytes:
    """Decode WebM, MP4, Ogg and WAV to the vendor's 16 kHz mono PCM format."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=PCM_RATE)
    pcm = bytearray()
    try:
        with av.open(BytesIO(audio.data), format=_INPUT_FORMATS[audio.mime_type]) as container:
            if not container.streams.audio:
                raise ValueError("recording has no audio stream")
            frames = chain(container.decode(audio=0), (None,))
            for frame in frames:
                for block in resampler.resample(frame):
                    nbytes = block.samples * _PCM_BYTES_PER_SAMPLE
                    if len(pcm) + nbytes > AUDIO_LIMIT:
                        raise ValueError("decoded recording exceeds limit")
                    pcm.extend(memoryview(block.planes[0])[:nbytes])
    except (av.FFmpegError, KeyError, ValueError):
        raise provider_error("stt", "provider_invalid_audio") from None
    if not pcm:
        raise provider_error("stt", "provider_invalid_audio")
    return bytes(pcm)


def _asr_options() -> bytes:
    # The wire protocol uses a fixed model_name. The resource ID is sent in the headers.
    return json.dumps(
        {
            "audio": {
                "format": "pcm",
                "codec": "raw",
                "rate": PCM_RATE,
                "bits": _PCM_BYTES_PER_SAMPLE * 8,
                "channel": 1,
            },
            "request": {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True},
        }
    ).encode("utf-8")


def _asr_frame(header: bytes, data: bytes) -> bytes:
    payload = gzip.compress(data)
    return header + len(payload).to_bytes(4, "big") + payload


async def _send_pcm(socket: ClientConnection, pcm: bytes) -> None:
    for offset in range(0, len(pcm), _PCM_PACKET_BYTES):
        end = offset + _PCM_PACKET_BYTES
        header = _LAST_AUDIO_FRAME if end >= len(pcm) else _AUDIO_FRAME
        await socket.send(_asr_frame(header, pcm[offset:end]))


async def _transcript(socket: ClientConnection, pcm: bytes) -> str:
    sender = asyncio.create_task(_send_pcm(socket, pcm))
    try:
        transcript = ""
        while True:
            final, text = _asr_result(await socket.recv())
            transcript = text or transcript
            if final:
                await sender
                if not transcript:
                    raise provider_error("stt", "provider_no_speech")
                return transcript
    finally:
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)


def _asr_result(frame: str | bytes) -> tuple[bool, str | None]:
    if not isinstance(frame, bytes) or len(frame) < 8 or frame[0] >> 4 != 1:
        raise ValueError("invalid ASR frame")
    header_size = (frame[0] & 0x0F) * 4
    if not 4 <= header_size <= len(frame) - 4:
        raise ValueError("invalid ASR header size")
    message_type, flags = frame[1] >> 4, frame[1] & 0x0F
    if message_type == 0x0F:
        code = int.from_bytes(frame[header_size : header_size + 4], "big")
        raise _asr_error(code)
    if message_type != 0x09 or frame[2] >> 4 != 1:
        raise ValueError("unexpected ASR message")
    payload_size_offset = header_size + (4 if flags & 1 else 0)
    payload_offset = payload_size_offset + 4
    payload_size = int.from_bytes(frame[payload_size_offset:payload_offset], "big")
    payload = frame[payload_offset:]
    if payload_offset > len(frame) or payload_size != len(payload):
        raise ValueError("invalid ASR payload size")
    return bool(flags & 2), _asr_text(payload, compression=frame[2] & 0x0F)


def _asr_text(payload: bytes, *, compression: int) -> str | None:
    if compression == 1:
        with gzip.GzipFile(fileobj=BytesIO(payload)) as stream:
            payload = stream.read(JSON_LIMIT + 1)
    if compression not in {0, 1} or len(payload) > JSON_LIMIT:
        raise ValueError("unsupported ASR payload")
    body = decode_json("stt", payload)
    if not isinstance(body, dict):
        raise ValueError("invalid ASR response")
    code = body.get("code", 20_000_000)
    if code != 20_000_000:
        raise _asr_error(code)
    result = body.get("result")
    text = result.get("text") if isinstance(result, dict) else None
    return text.strip() if isinstance(text, str) else None


def _asr_error(code: object) -> ApiError:
    if code == 45_000_001:
        return provider_error("stt", "provider_invalid_request")
    if code in (45_000_002, 45_000_151):
        return provider_error("stt", "provider_invalid_audio")
    return provider_error("stt")
