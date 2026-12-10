"""Exercise the Doubao Speech 1.0 contracts without contacting a paid provider."""

import asyncio
import base64
import gzip
import io
import json
import ssl
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, NoReturn

import httpx
import pytest

from tests.conftest import wav_bytes
from youjian.models import ApiError, MediaContent, ServiceConfig
from youjian.providers.factory import ProviderFactory
from youjian.providers.speech import doubao
from youjian.providers.speech.doubao import DoubaoVoice
from youjian.providers.transport import ProviderHTTP

_BASE = "https://openspeech.bytedance.com"
_KEY = "local-test-voice-key"
_SYNTHESIS = "/api/v3/tts/create"
_RECOGNITION = "/api/v3/sauc/bigmodel_nostream"
_ASR = "volc.bigasr.sauc.duration"


def _config(model: str, base_url: str = _BASE) -> ServiceConfig:
    return ServiceConfig(base_url=base_url, model=model, api_key=_KEY)


@pytest.mark.parametrize(
    ("model", "voice", "base_url"),
    [
        ("configured-audio-model", "sample-speaker", _BASE + _SYNTHESIS),
        ("seed-audio-1.0", None, _BASE + "/api/v3"),
    ],
)
def test_seed_audio_sends_v1_wire(model: str, voice: str | None, base_url: str) -> None:
    audio = wav_bytes(frames=100)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"audio": base64.b64encode(audio).decode("ascii")})

    async def run() -> MediaContent:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            provider = ProviderFactory(ProviderHTTP(http))
            return await provider.speak(_config(model, base_url), "小满，你好。", voice)

    clip = asyncio.run(run())
    assert clip == MediaContent(audio, "audio/wav")
    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == f"{_BASE}{_SYNTHESIS}"
    assert request.headers["X-Api-Key"] == _KEY
    assert request.headers["X-Api-Request-Id"]
    assert "Authorization" not in request.headers
    assert "X-Api-Resource-Id" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == model
    assert body["text_prompt"].endswith("小满，你好。")
    assert body["audio_config"] == {"format": "wav", "sample_rate": 24_000}
    assert "req_params" not in body
    if voice:
        assert body["references"] == [{"speaker": voice}]
        assert "@音频1" in body["text_prompt"]
    else:
        assert "references" not in body
        assert "@音频1" not in body["text_prompt"]


def test_seed_audio_downloads_signed_audio_without_forwarding_key() -> None:
    signed_url = "https://media.example.test/clip.wav?temporary=token"
    audio = wav_bytes(frames=100)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == _SYNTHESIS:
            return httpx.Response(200, json={"code": 0, "url": signed_url})
        return httpx.Response(200, content=audio)

    async def run() -> MediaContent:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            return await DoubaoVoice(ProviderHTTP(http)).speak(
                _config("seed-audio-1.0"), "你好。", None
            )

    assert asyncio.run(run()).data == audio
    synthesize, download = requests
    assert synthesize.url.path == _SYNTHESIS
    assert download.method == "GET" and str(download.url) == signed_url
    assert "X-Api-Key" not in download.headers
    assert "Authorization" not in download.headers


def test_openai_speech_gateway_uses_openai_wire_for_the_same_model() -> None:
    model = "seed-audio-1.0"
    audio = wav_bytes(frames=100)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=audio)

    async def run() -> MediaContent:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            provider = ProviderFactory(ProviderHTTP(http))
            config = _config(model, "https://openspeech.bytedance.com.example.test/v1")
            return await provider.speak(config, "你好。", "example-voice")

    assert asyncio.run(run()).data == audio
    (request,) = requests
    assert request.url.path == "/v1/audio/speech"
    assert request.headers["Authorization"] == f"Bearer {_KEY}"
    assert "X-Api-Key" not in request.headers
    assert json.loads(request.content) == {
        "model": model,
        "input": "你好。",
        "voice": "example-voice",
        "response_format": "mp3",
    }


def test_seed_audio_reports_safe_auth_failure_and_sends_once() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(401, json={"message": "private provider detail"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            provider = ProviderFactory(ProviderHTTP(http))
            await provider.speak(_config("seed-audio-1.0"), "你好。", None)

    with pytest.raises(ApiError) as error:
        asyncio.run(run())
    assert error.value.detail.code == "provider_authentication_failed"
    assert "private provider detail" not in str(error.value)
    assert [request.url.path for request in requests] == [_SYNTHESIS]


def _asr_response(body: dict[str, Any], *, final: bool = False) -> bytes:
    payload = gzip.compress(json.dumps(body).encode())
    header = bytes((0x11, 0x93 if final else 0x91, 0x11, 0))
    sequence = (-2 if final else 1).to_bytes(4, "big", signed=True)
    return header + sequence + len(payload).to_bytes(4, "big") + payload


@pytest.mark.parametrize(
    ("resource_id", "base_url"),
    [(_ASR, _BASE), ("configured-asr-resource", _BASE + _RECOGNITION)],
)
def test_asr_1_0_sends_pcm_and_reads_the_final_result(
    monkeypatch: pytest.MonkeyPatch, resource_id: str, base_url: str
) -> None:
    recording = wav_bytes(frames=4_000)
    sent: list[bytes] = []
    handshake: dict[str, Any] = {}

    async def run() -> str:
        last_sent = asyncio.Event()

        class Socket:
            def __init__(self) -> None:
                self.received = 0

            async def send(self, message: bytes) -> None:
                sent.append(message)
                if message[1] == 0x22:
                    last_sent.set()

            async def recv(self) -> bytes:
                self.received += 1
                if self.received == 1:
                    return _asr_response({})
                await last_sent.wait()
                return _asr_response({"result": {"text": " 早上好。 "}}, final=True)

        @asynccontextmanager
        async def connect(
            url: str,
            *,
            additional_headers: dict[str, str],
            max_size: int,
            ssl: ssl.SSLContext | None,
            proxy: str | None,
        ) -> AsyncIterator[Socket]:
            handshake.update(url=url, headers=additional_headers, ssl=ssl, proxy=proxy)
            yield Socket()

        monkeypatch.setattr(doubao, "connect", connect)
        async with httpx.AsyncClient() as http, asyncio.timeout(2):
            provider = ProviderFactory(ProviderHTTP(http))
            return await provider.transcribe(
                _config(resource_id, base_url), MediaContent(recording, "audio/wav")
            )

    assert asyncio.run(run()) == "早上好。"
    assert handshake["url"] == f"wss://openspeech.bytedance.com{_RECOGNITION}"
    assert handshake["headers"]["X-Api-Key"] == _KEY
    assert handshake["headers"]["X-Api-Resource-Id"] == resource_id
    assert handshake["headers"]["X-Api-Request-Id"]
    assert handshake["ssl"].verify_mode == ssl.CERT_REQUIRED
    assert handshake["ssl"].check_hostname
    assert handshake["proxy"] is None
    start, audio, final = sent
    assert [frame[:4].hex() for frame in sent] == ["11101100", "11200100", "11220100"]
    assert all(int.from_bytes(frame[4:8], "big") == len(frame) - 8 for frame in sent)
    header = json.loads(gzip.decompress(start[8:]))
    assert header["audio"] == {
        "format": "pcm",
        "codec": "raw",
        "rate": 16_000,
        "bits": 16,
        "channel": 1,
    }
    assert header["request"]["model_name"] == "bigmodel"
    with wave.open(io.BytesIO(recording), "rb") as wav:
        assert gzip.decompress(audio[8:]) + gzip.decompress(final[8:]) == wav.readframes(4_000)


def test_asr_reports_certificate_verification_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def connect(*args: object, **kwargs: object) -> NoReturn:
        raise ssl.SSLCertVerificationError("upstream certificate details")

    monkeypatch.setattr(doubao, "connect", connect)

    async def run() -> None:
        async with httpx.AsyncClient() as http:
            await DoubaoVoice(ProviderHTTP(http)).transcribe(
                _config(_ASR), MediaContent(wav_bytes(frames=100), "audio/wav")
            )

    with pytest.raises(ApiError) as error:
        asyncio.run(run())
    assert error.value.detail.code == "provider_tls_error"
    assert "upstream certificate details" not in str(error.value)
