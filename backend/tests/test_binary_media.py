"""Check provider media at the chat and service-test boundaries."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    ProviderStub,
    assistant_parts,
    configure,
    say,
    tool_reply,
    until,
    wav_bytes,
)
from youjian.binary_media import audio_mime_type


@pytest.mark.parametrize("kind", ["audio", "video"])
def test_unplayable_media_reports_failure_and_next_attachment_succeeds(
    client: TestClient, stub: ProviderStub, kind: str
) -> None:
    service = "tts" if kind == "audio" else "video"
    configure(client, "llm", service)
    switch = "voice_enabled" if kind == "audio" else "video_enabled"
    client.patch("/api/v1/settings", json={switch: True}).raise_for_status()
    call = tool_reply(send_voice=None) if kind == "audio" else tool_reply(send_video="窗外在下雨")
    stub.reply = lambda payload: (
        call if payload["messages"][-1]["role"] == "user" else "我这里也下雨了。"
    )

    original = getattr(stub, kind)
    broken = b"RIFF" + bytes(4) + b"WAVE" if kind == "audio" else bytes(4) + b"ftyp"
    setattr(stub, kind, broken)
    first = say(client, "今天天气怎么样？")
    until(lambda: any(p["type"] == "error" for p in assistant_parts(client, first["id"])))
    parts = assistant_parts(client, first["id"])
    assert parts[-1]["error"]["service"] == service
    if kind == "audio":
        assert parts[0] == {"type": "text", "text": "我这里也下雨了。"}
        check = client.post("/api/v1/settings/services/tts/checks")
        assert check.status_code == 502
        assert check.json()["service"] == "tts"
    else:
        assert [part["type"] for part in parts] == ["error"]

    setattr(stub, kind, original)
    second = say(client, "再发一次吧。")
    until(lambda: any(p["type"] == kind for p in assistant_parts(client, second["id"])))
    next_parts = assistant_parts(client, second["id"])
    assert [p["type"] for p in next_parts] == (["audio"] if kind == "audio" else ["video", "text"])
    assert client.get(next_parts[0]["media"]["url"]).content == original


def test_audio_requires_an_audio_frame() -> None:
    with pytest.raises(ValueError):
        audio_mime_type(wav_bytes(frames=0))
    silent_video = Path(__file__).with_name("fixtures").joinpath("clip.mp4").read_bytes()
    with pytest.raises(ValueError):
        audio_mime_type(silent_video)
