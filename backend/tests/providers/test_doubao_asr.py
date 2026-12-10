"""Verify the OpenSpeech 2.0 request with a browser-format local recording."""

import asyncio
import gzip
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from uuid import UUID

import av
import httpx
import pytest

from youjian.models import MediaContent, ServiceConfig
from youjian.providers.factory import ProviderFactory
from youjian.providers.speech import doubao
from youjian.providers.transport import ProviderHTTP

_OPENSPEECH = "https://openspeech.bytedance.com"
_STANDARD_PATH = "/api/v3/sauc/bigmodel_nostream"
_PLAN_PATH = "/api/v3/plan/sauc/bigmodel_nostream"
_DURATION_RESOURCE = "volc.seedasr.sauc.duration"
_CONCURRENT_RESOURCE = "volc.seedasr.sauc.concurrent"
_TEST_KEY = "offline-openspeech-key"


@pytest.fixture
def webm_recording() -> MediaContent:
    """Encode 250 ms of stereo Opus at the browser capture rate."""
    recording = BytesIO()
    with av.open(recording, mode="w", format="webm") as container:
        stream = container.add_stream("libopus", rate=48_000)
        stream.layout = "stereo"
        frame = av.AudioFrame(format="s16", layout="stereo", samples=12_000)
        frame.sample_rate = 48_000
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in (*stream.encode(frame), *stream.encode(None)):
            container.mux(packet)
    return MediaContent(recording.getvalue(), "audio/webm")


def _recognition_frame(body: object, *, sequence: int = 1) -> bytes:
    """Return a JSON result frame with the documented sequence flag."""
    payload = gzip.compress(json.dumps(body).encode())
    flags = 0x93 if sequence < 0 else 0x91
    header = bytes((0x11, flags, 0x11, 0))
    sequence_bytes = sequence.to_bytes(4, "big", signed=True)
    payload_size = len(payload).to_bytes(4, "big")
    return header + sequence_bytes + payload_size + payload


@pytest.mark.parametrize(
    ("configured_path", "target_path", "resource_id"),
    [
        ("", _STANDARD_PATH, _DURATION_RESOURCE),
        ("/api/v3", _STANDARD_PATH, _CONCURRENT_RESOURCE),
        (_STANDARD_PATH, _STANDARD_PATH, _DURATION_RESOURCE),
        ("/api/v3/plan", _PLAN_PATH, _DURATION_RESOURCE),
        (_PLAN_PATH + "/", _PLAN_PATH, _DURATION_RESOURCE),
    ],
)
def test_asr_2_0_routes_browser_recording(
    monkeypatch: pytest.MonkeyPatch,
    webm_recording: MediaContent,
    configured_path: str,
    target_path: str,
    resource_id: str,
) -> None:
    sent: list[bytes] = []
    connections: list[tuple[str, dict[str, str]]] = []

    async def recognize() -> str:
        complete = asyncio.Event()

        class Socket:
            def __init__(self) -> None:
                self.received = 0

            async def send(self, message: bytes) -> None:
                sent.append(message)
                if message[1] == 0x22:
                    complete.set()

            async def recv(self) -> bytes:
                self.received += 1
                if self.received == 1:
                    return _recognition_frame({})
                if self.received == 2:
                    return _recognition_frame({"result": {"text": "刚才"}})
                await complete.wait()
                return _recognition_frame({"result": {"text": " 刚才下雨了。 "}}, sequence=-2)

        @asynccontextmanager
        async def connect(
            url: str, *, additional_headers: dict[str, str], **options: object
        ) -> AsyncIterator[Socket]:
            connections.append((url, additional_headers))
            yield Socket()

        monkeypatch.setattr(doubao, "connect", connect)
        async with httpx.AsyncClient() as http, asyncio.timeout(3):
            provider = ProviderFactory(ProviderHTTP(http))
            config = ServiceConfig(
                base_url=_OPENSPEECH + configured_path,
                model=resource_id,
                api_key=_TEST_KEY,
            )
            return await provider.transcribe(config, webm_recording)

    assert asyncio.run(recognize()) == "刚才下雨了。"
    ((url, headers),) = connections
    assert url == "wss://openspeech.bytedance.com" + target_path
    assert headers == {
        "X-Api-Key": _TEST_KEY,
        "X-Api-Resource-Id": resource_id,
        "X-Api-Request-Id": str(UUID(headers["X-Api-Request-Id"])),
    }
    start, audio, last = sent
    assert [frame[:4].hex() for frame in sent] == ["11101100", "11200100", "11220100"]
    assert all(int.from_bytes(frame[4:8], "big") == len(frame) - 8 for frame in sent)
    options = json.loads(gzip.decompress(start[8:]))
    assert options["audio"] == {
        "format": "pcm",
        "codec": "raw",
        "rate": 16_000,
        "bits": 16,
        "channel": 1,
    }
    assert options["request"]["model_name"] == "bigmodel"
    assert len(gzip.decompress(audio[8:])) == 6_400
    assert len(gzip.decompress(last[8:])) == 1_600
