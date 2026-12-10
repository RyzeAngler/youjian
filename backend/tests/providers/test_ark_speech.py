"""Verify the official Ark speech interface with a simulated upstream."""

import asyncio
import json

import httpx
import pytest

from tests.conftest import wav_bytes
from youjian.models import ApiError, MediaContent, ServiceConfig
from youjian.providers.factory import ProviderFactory
from youjian.providers.transport import JSON_LIMIT, ProviderHTTP

_ARK_ORIGIN = "https://ark.cn-beijing.volces.com"
_ARK_API_ROOT = f"{_ARK_ORIGIN}/api/v3"
_GENERATE = f"{_ARK_API_ROOT}/contents/generations"
_SIGNED_CLIP = "https://media.example.test/voice.wav?temporary=token"
_MODEL = "configured-ark-audio-model"
_KEY = "local-test-ark-key"
_TEXT = "你好，我是小又。"


def _audio_response() -> dict[str, object]:
    return {
        "id": "sample-clip",
        "model": _MODEL,
        "created": 1,
        "content": {"audios": [{"url": _SIGNED_CLIP}]},
    }


@pytest.mark.parametrize(
    ("base_url", "voice", "reference"),
    [
        (_ARK_API_ROOT, None, None),
        (_GENERATE + "/", "preset-voice", "speaker://preset-voice"),
        (_ARK_ORIGIN, "file://file-test", "file://file-test"),
    ],
)
def test_ark_speech_submits_with_bearer_and_downloads_a_wav(
    base_url: str, voice: str | None, reference: str | None
) -> None:
    wav = wav_bytes(frames=100)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json=_audio_response())
        return httpx.Response(200, content=wav)

    async def run() -> MediaContent:
        config = ServiceConfig(base_url=base_url, model=_MODEL, api_key=_KEY)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            return await ProviderFactory(ProviderHTTP(http)).speak(config, _TEXT, voice)

    assert asyncio.run(run()) == MediaContent(wav, "audio/wav")
    generate, download = requests
    assert (generate.method, str(generate.url)) == ("POST", _GENERATE)
    assert generate.headers["Authorization"] == f"Bearer {_KEY}"
    assert (download.method, str(download.url)) == ("GET", _SIGNED_CLIP)
    assert "Authorization" not in download.headers
    body = json.loads(generate.content)
    content = body.pop("content")
    assert body == {
        "model": _MODEL,
        "output_format": "wav",
        "audio_config": {
            "sample_rate": 44_100,
            "speech_rate": 0,
            "loudness_rate": 0,
            "pitch_rate": 0,
        },
        "watermark": False,
    }
    assert content[0]["type"] == "text"
    assert content[0]["text"].endswith(_TEXT)
    assert ("@音频1" in content[0]["text"]) == bool(reference)
    assert content[1:] == (
        [{"type": "audio_url", "role": "reference_audio", "audio_url": {"url": reference}}]
        if reference
        else []
    )


def test_ark_speech_rejects_oversized_metadata_before_download() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={**_audio_response(), "padding": "x" * JSON_LIMIT})
        pytest.fail("Oversized metadata must stop the request before downloading audio")

    async def run() -> None:
        config = ServiceConfig(base_url=_ARK_API_ROOT, model=_MODEL, api_key=_KEY)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            await ProviderFactory(ProviderHTTP(http)).speak(config, _TEXT, None)

    with pytest.raises(ApiError) as error:
        asyncio.run(run())
    assert error.value.detail.code == "provider_failed"
    assert [str(request.url) for request in requests] == [_GENERATE]
