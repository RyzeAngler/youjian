"""Request validation, settings, binary media, and endpoint-level invariants."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    ASSET_DIR,
    TEST_SERVICES,
    MutableClock,
    ProviderStub,
    assistant_parts,
    chat_path,
    configure,
    conversation,
    idem,
    messages,
    say,
    short_image,
    until,
    wav_bytes,
)
from youjian.main import create_app


def test_settings_patch_redacts_keys_and_is_atomic(client: TestClient, stub: ProviderStub) -> None:
    url = "/api/v1/settings"
    original = client.get(url).json()
    assert original["reply_mode"] == "text"
    assert original["timezone"] == "Asia/Shanghai"
    assert set(original["services"]) == set(TEST_SERVICES)
    assert all(not service["has_api_key"] for service in original["services"].values())

    configure(client, "llm", "stt")
    patch = {
        "reply_mode": "both",
        "persona": {"name": "小荷", "dialogue_examples": []},
        "services": {"llm": {"model": "new-model"}},
    }
    response = client.patch(url, json=patch)
    assert response.status_code == 200
    updated = response.json()
    assert updated["persona"] == {**original["persona"], "name": "小荷", "dialogue_examples": []}
    assert updated["services"]["llm"] == {
        "base_url": "https://model.example.test/v1",
        "model": "new-model",
        "has_api_key": True,
    }
    assert updated["services"]["stt"]["has_api_key"]
    assert "private-llm-test" not in response.text
    assert client.get("/api/v1/conversations").json()["items"][0]["character_name"] == "小荷"

    invalid = client.patch(url, json={"reply_mode": "text", "timezone": "Mars/Olympus"})
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_input"
    assert client.get(url).json() == updated

    cleared = client.patch(url, json={"services": {"llm": {"api_key": None}}}).json()
    assert not cleared["services"]["llm"]["has_api_key"]
    assert cleared["services"]["llm"]["model"] == "new-model"
    assert cleared["services"]["stt"] == updated["services"]["stt"]
    assert not stub.calls


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"services": {}},
        {"services": {"llm": {}}},
        {"services": {"vector": {"model": "m"}}},
        {"services": {"llm": {"base_url": "mailto:admin@example.test"}}},
        {"persona": {"avatar_url": "https://example.test/avatar.png"}},
        {"persona": {"name": None}},
        {"reply_mode": None},
    ],
)
def test_invalid_patch_shapes_do_not_commit(client: TestClient, patch: dict) -> None:
    response = client.patch("/api/v1/settings", json=patch)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"
    assert client.get("/api/v1/settings").json()["persona"]["name"] == "小满"


def test_avatar_binary_and_failed_replacement_preserve_previous_image(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    url = "/api/v1/settings/persona/avatar"
    png = short_image()
    with stub.client(tmp_path, clock) as client:
        fallback = client.get(url)
        assert fallback.headers["Cache-Control"] == "no-store"
        assert fallback.headers["Content-Type"] == "image/jpeg"
        assert fallback.content == (ASSET_DIR / "avatar.jpg").read_bytes()
        for _ in range(2):
            response = client.put(url, files={"file": ("chosen.png", png, "image/png")})
            assert response.status_code == 204
            assert response.content == b""
        uploaded = client.get(url)
        assert uploaded.headers["Content-Type"] == "image/png"
        assert uploaded.content == png

        corrupt = client.put(url, files={"file": ("bad.png", b"not an image", "image/png")})
        assert corrupt.status_code == 422
        assert corrupt.json()["code"] == "invalid_avatar"
        unsupported = client.put(url, files={"file": ("bad.gif", png, "image/gif")})
        assert unsupported.status_code == 415
        oversized = client.put(
            url, files={"file": ("too-large.png", b"x" * (5 * 1024 * 1024 + 1), "image/png")}
        )
        assert oversized.status_code == 413
        assert oversized.json()["code"] == "avatar_too_large"
        assert client.get(url).content == png
    with stub.client(tmp_path, clock) as reopened:
        assert reopened.get(url).content == png


def test_empty_cursor_and_ordered_history(client: TestClient) -> None:
    configure(client, "llm")
    path = f"{chat_path(client)}/messages"
    empty = client.get(path).json()
    assert empty["items"] == []
    assert empty["older_cursor"] is None
    assert empty["newer_cursor"]
    assert not empty["has_more"]

    for i in range(3):
        source = say(client, f"第 {i + 1} 条")
        until(lambda: assistant_parts(client, source["id"]))
    all_items = messages(client)
    assert len(all_items) == 6
    assert len({message["created_at"] for message in all_items}) == 1

    newest = client.get(path, params={"limit": 2}).json()
    earlier = client.get(path, params={"limit": 2, "before": newest["older_cursor"]}).json()
    first = client.get(path, params={"limit": 2, "before": earlier["older_cursor"]}).json()
    assert newest["items"] == all_items[-2:] and newest["has_more"]
    assert earlier["items"] == all_items[2:4] and earlier["has_more"]
    assert first["items"] == all_items[:2] and not first["has_more"]

    additions = client.get(path, params={"limit": 2, "after": empty["newer_cursor"]}).json()
    assert additions["items"] == first["items"] and additions["has_more"]
    tail = client.get(path, params={"after": newest["newer_cursor"]}).json()
    assert tail["items"] == [] and not tail["has_more"]
    assert tail["newer_cursor"] == newest["newer_cursor"]
    assert client.get(path, params={"after": f"start:{uuid4()}"}).status_code == 400
    assert (
        client.get(path, params={"before": earlier["older_cursor"], "after": "any"}).status_code
        == 400
    )
    assert client.get(path, params={"limit": 101}).status_code == 422


def test_message_replay_and_conflicting_idempotency_key(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm")
    key = str(uuid4())
    original = say(client, "试试断网重发。", key=key)
    until(lambda: assistant_parts(client, original["id"]))
    replay = say(client, "试试断网重发。", key=key)
    assert original == replay
    conflict = client.post(
        f"{chat_path(client)}/messages", headers=idem(key), json={"text": "不同内容"}
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"
    assert len(messages(client)) == 2
    assert stub.paths() == ["/v1/chat/completions"]


def test_audio_failure_can_reuse_key_and_range_returns_requested_bytes(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm")
    path = f"{chat_path(client)}/messages"
    audio = wav_bytes()
    files = {"audio": ("browser.wav", audio, "audio/wav;codecs=pcm")}
    headers = idem()
    unavailable = client.post(path, headers=headers, files=files)
    assert unavailable.status_code == 503
    assert unavailable.json()["service"] == "stt"
    assert messages(client) == []

    configure(client, "stt")
    stt_path = "/v1/audio/transcriptions"
    stub.failed_paths.add(stt_path)
    failed = client.post(path, headers=headers, files=files)
    assert failed.status_code == 502
    assert failed.json()["code"] == "provider_failed"
    assert "provider-private-debug-token" not in failed.text
    assert messages(client) == []

    stub.failed_paths.remove(stt_path)
    sent = client.post(path, headers=headers, files=files)
    assert sent.status_code == 201
    part, transcript = sent.json()["parts"]
    assert transcript == {"type": "text", "text": "我还是喜欢吃香菜。"}
    assert part["type"] == "audio" and part["media"]["mime_type"] == "audio/wav"
    assert client.post(path, headers=headers, files=files).json() == sent.json()
    assert stub.paths().count(stt_path) == 2

    url = part["media"]["url"]
    full = client.get(url)
    assert full.content == audio
    assert full.headers["Accept-Ranges"] == "bytes"
    assert full.headers["Content-Length"] == str(len(audio))
    for spec, data, offset, end in [
        ("bytes=64-78000", audio[64:78001], 64, 78000),
        ("bytes=75000-", audio[75000:], 75000, len(audio) - 1),
        ("bytes=-17", audio[-17:], len(audio) - 17, len(audio) - 1),
    ]:
        result = client.get(url, headers={"Range": spec})
        assert result.status_code == 206
        assert result.content == data
        assert result.headers["Content-Range"] == f"bytes {offset}-{end}/{len(audio)}"
        assert result.headers["Content-Length"] == str(len(data))

    for spec in ("items=1-5", "bytes=0-2,6-9", "bytes=20-10", "bytes=abc"):
        result = client.get(url, headers={"Range": spec})
        assert result.status_code == 200 and result.content == audio
    for spec in (f"bytes={len(audio)}-", "bytes=-0"):
        result = client.get(url, headers={"Range": spec})
        assert result.status_code == 416
        assert result.headers["Content-Range"] == f"bytes */{len(audio)}"


def test_concurrent_audio_replay_does_not_transcribe_twice(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "stt")
    gate = Event()
    stt_path = "/v1/audio/transcriptions"
    stub.gates[stt_path] = gate
    path = f"{chat_path(client)}/messages"
    files = {"audio": ("browser.wav", wav_bytes(), "audio/wav")}
    headers = idem()
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(client.post, path, headers=headers, files=files)
        try:
            until(lambda: stt_path in stub.paths())
            duplicate = client.post(path, headers=headers, files=files)
            assert duplicate.status_code == 409
            assert duplicate.json()["code"] == "request_in_progress"
        finally:
            gate.set()
        result = pending.result(timeout=4)
    assert result.status_code == 201
    assert stub.paths().count(stt_path) == 1
    assert client.post(path, headers=headers, files=files).json() == result.json()


@pytest.mark.parametrize(
    ("service", "route"),
    [
        ("llm", "/v1/chat/completions"),
        ("stt", "/v1/audio/transcriptions"),
        ("tts", "/v1/audio/speech"),
        ("image", "/v1/images/generations"),
        ("video", "/v1/videos"),
    ],
)
def test_service_checks_call_only_selected_provider(
    client: TestClient, stub: ProviderStub, service: str, route: str
) -> None:
    configure(client, *TEST_SERVICES)
    client.patch("/api/v1/settings", json={"voice_id": "warm-test"})
    assert not stub.calls

    result = client.post(f"/api/v1/settings/services/{service}/checks")
    assert result.status_code == 200
    assert result.json()["service"] == service
    assert result.json()["status"] == "ok"
    assert stub.paths() == [route]
    outbound = stub.calls[0]
    assert outbound.headers["Authorization"] == f"Bearer private-{service}-test"
    if service == "tts":
        assert json.loads(outbound.content)["voice"] == "warm-test"
        assert client.get(result.json()["sample_audio"]["url"]).content == stub.audio
    else:
        assert "sample_audio" not in result.json()
    if service == "stt":
        assert (ASSET_DIR / "service-check.wav").read_bytes() in outbound.content
    if service == "image":
        assert json.loads(outbound.content)["n"] == 1
    if service == "video":
        assert b'name="seconds"\r\n\r\n4' in outbound.content
    assert messages(client) == []
    assert client.get("/api/v1/memories").json() == {"items": []}


def test_input_and_unknown_resource_statuses(client: TestClient) -> None:
    path = f"{chat_path(client)}/messages"
    assert client.post(path, json={"text": "missing key"}).status_code == 422
    assert client.post(path, headers=idem(), json={"text": " \n "}).status_code == 422
    assert client.post(path, headers=idem(), content="hello").status_code == 415
    assert client.patch("/api/v1/settings", content="{}").status_code == 415
    assert client.get(f"/api/v1/conversations/{uuid4()}/messages").status_code == 404
    assert client.get(f"/api/v1/media/{uuid4()}").status_code == 404
    assert client.get("/api/v1/media/bad-identifier").status_code == 422


def test_same_origin_spa_preserves_api_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "chosen-data-directory"
    monkeypatch.setenv("YOUJIAN_DATA_DIR", str(data))
    frontend = tmp_path / "dist"
    assets = frontend / "assets"
    assets.mkdir(parents=True)
    html = "<title>又见</title>"
    (frontend / "index.html").write_text(html, "utf-8")
    (assets / "app.js").write_text("export const app = true;", "utf-8")
    with TestClient(create_app(frontend_dist=frontend)) as client:
        assert client.get("/").text == html
        assert client.get("/settings?tab=services").text == html
        assert client.get("/assets/app.js").text == "export const app = true;"
        assert client.get("/api/v1/unknown").status_code == 404
        assert client.get("/api/v1/unknown").json()["code"] == "not_found"
        assert client.get("/assets/%2e%2e/index.html").status_code == 404
        assert (data / "youjian.sqlite3").is_file()
        assert conversation(client)
