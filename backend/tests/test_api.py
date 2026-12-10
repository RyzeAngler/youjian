"""Request validation, settings, binary media, and endpoint-level invariants."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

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
from youjian.storage.database import Database
from youjian.storage.schema import settings


def test_settings_patch_redacts_keys_and_is_atomic(client: TestClient, stub: ProviderStub) -> None:
    url = "/api/v1/settings"
    original = client.get(url).json()
    assert original["voice_enabled"] is False and original["video_enabled"] is False
    assert "reply_mode" not in original
    assert original["timezone"] == "Asia/Shanghai"
    assert set(original["services"]) == set(TEST_SERVICES)
    assert all(
        service == {"base_url": None, "model": None, "has_api_key": False}
        for service in original["services"].values()
    )

    configure(client, "llm", "stt")
    patch = {
        "voice_enabled": True,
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
    assert updated["voice_enabled"] is True and updated["video_enabled"] is False
    assert updated["services"]["stt"]["has_api_key"]
    assert "private-llm-test" not in response.text
    assert client.get("/api/v1/conversations").json()["items"][0]["character_name"] == "小荷"

    invalid = client.patch(url, json={"video_enabled": True, "timezone": "Mars/Olympus"})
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
        {"voice_enabled": None},
        {"video_enabled": "yes"},
        {"reply_mode": "both"},
        {"services": {"llm": {"provider": "volcengine"}}},
    ],
)
def test_invalid_patch_shapes_do_not_commit(client: TestClient, patch: dict) -> None:
    response = client.patch("/api/v1/settings", json=patch)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"
    assert client.get("/api/v1/settings").json()["persona"]["name"] == "小又"


def test_avatar_binary_and_failed_replacement_preserve_previous_image(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    url = "/api/v1/settings/persona/avatar"
    png = short_image()
    with stub.client(tmp_path, clock) as client:
        fallback = client.get(url)
        assert fallback.headers["Cache-Control"] == "no-store"
        assert fallback.headers["Content-Type"] == "image/gif"
        assert fallback.content == (ASSET_DIR / "avatar.gif").read_bytes()
        ui_avatar = Path(__file__).resolve().parents[2] / "frontend/src/assets/default-avatar.gif"
        assert fallback.content == ui_avatar.read_bytes()
        with Image.open(io.BytesIO(fallback.content)) as portrait:
            assert portrait.is_animated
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
        unsupported = client.put(url, files={"file": ("bad.tiff", png, "image/tiff")})
        assert unsupported.status_code == 415
        oversized = client.put(
            url, files={"file": ("too-large.png", b"x" * (5 * 1024 * 1024 + 1), "image/png")}
        )
        assert oversized.status_code == 413
        assert oversized.json()["code"] == "avatar_too_large"
        assert client.get(url).content == png
    with stub.client(tmp_path, clock) as reopened:
        assert reopened.get(url).content == png


def test_uploaded_animated_avatar_keeps_both_frames(client: TestClient) -> None:
    asset = io.BytesIO()
    frames = [Image.new("RGB", (4, 4), color) for color in ("red", "blue")]
    frames[0].save(
        asset, format="GIF", save_all=True, append_images=frames[1:], duration=80, loop=0
    )
    url = "/api/v1/settings/persona/avatar"
    assert (
        client.put(url, files={"file": ("avatar.gif", asset.getvalue(), "image/gif")}).status_code
        == 204
    )
    response = client.get(url)
    assert response.headers["content-type"] == "image/gif"
    assert Image.open(io.BytesIO(response.content)).n_frames == 2


def test_voice_options_follow_tts_configuration_and_do_not_call_upstream(
    client: TestClient, stub: ProviderStub
) -> None:
    url = "/api/v1/settings"
    voices = url + "/services/tts/voices"
    assert client.get(voices).json() == {"items": []}
    rejected = client.patch(url, json={"voice_id": "unconfigured", "timezone": "UTC"})
    assert rejected.status_code == 409 and rejected.json()["service"] == "tts"
    assert client.get(url).json()["timezone"] == "Asia/Shanghai"

    tts = {
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-seed-audio-1-5-261128",
        "api_key": "test-voice-catalog",
    }
    partial = {key: tts[key] for key in ("base_url", "model")}
    assert client.patch(url, json={"services": {"tts": partial}}).is_success
    assert client.get(voices).json() == {"items": []}
    assert client.patch(url, json={"services": {"tts": tts}}).is_success
    response = client.get(voices)
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["items"]
    assert items and all(set(item) == {"id", "label"} for item in items)
    selected = items[0]["id"]
    assert client.patch(url, json={"voice_id": selected}).json()["voice_id"] == selected
    assert client.patch(url, json={"services": {"tts": tts}}).json()["voice_id"] == selected
    assert client.patch(url, json={"voice_enabled": True}).json()["voice_id"] == selected
    changed = client.patch(url, json={"services": {"tts": {"model": "unknown-model"}}}).json()
    assert changed["voice_id"] is None
    assert client.get(voices).json() == {"items": []}
    assert not stub.calls


def test_tts_and_explicit_voice_can_change_together_and_clear_atomically(
    client: TestClient,
) -> None:
    url = "/api/v1/settings"
    configure(client, "tts")
    change = {"services": {"tts": {"model": "my-endpoint"}}, "voice_id": "account-voice"}
    assert client.patch(url, json=change).json()["voice_id"] == "account-voice"
    assert (
        client.patch(url, json={"services": {"llm": {"model": "chat"}}}).json()["voice_id"]
        == "account-voice"
    )
    assert (
        client.patch(url, json={"services": {"tts": {"api_key": "new-account"}}}).json()["voice_id"]
        is None
    )
    assert client.patch(url, json={"voice_id": "another-voice"}).is_success
    changed = client.patch(
        url, json={"services": {"tts": {"base_url": "https://new.example/v1"}}}
    ).json()
    assert changed["voice_id"] is None and not changed["services"]["tts"]["has_api_key"]
    assert client.patch(url, json={"voice_id": None}).is_success


def test_changing_service_origin_clears_credentials(client: TestClient) -> None:
    url = "/api/v1/settings"
    configure(client, "llm")

    def change(data: dict) -> dict:
        response = client.patch(url, json={"services": {"llm": data}})
        assert response.is_success
        return response.json()["services"]["llm"]

    original_host = "model.example.test"
    assert change({"base_url": f"https://{original_host}:443/v2"})["has_api_key"]
    downgraded = change({"base_url": f"http://{original_host}/v2"})
    assert downgraded == {
        "base_url": f"http://{original_host}/v2",
        "model": "test-llm",
        "has_api_key": False,
    }
    assert change({"base_url": "https://other.example", "api_key": "replacement"})["has_api_key"]
    assert not change({"base_url": None})["has_api_key"]
    assert change({"api_key": "entered-before-the-address"})["has_api_key"]
    assert change({"base_url": "https://new.example/v1"})["has_api_key"]


@pytest.mark.parametrize("mode,voice", [("audio", True), ("both", True), ("text", False)])
def test_saved_settings_upgrade_on_reopen(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock, mode: str, voice: bool
) -> None:
    url = "/api/v1/settings"
    with stub.client(tmp_path, clock) as client:
        configure(client, "video", "llm")
    with Database(tmp_path).write() as connection:
        data = json.loads(connection.execute(select(settings.c.document)).scalar_one())
        del data["voice_enabled"], data["video_enabled"]
        data["reply_mode"] = mode
        data["services"]["llm"]["provider"] = "openai_compatible"
        data["services"]["tts"] = {
            "provider": "volcengine",
            "base_url": "https://openspeech.bytedance.com",
            "model": "doubao-seed-audio-1-0",
        }
        connection.execute(settings.update().values(document=json.dumps(data)))
    with stub.client(tmp_path, clock) as reopened:
        loaded = reopened.get(url).json()
        assert loaded["voice_enabled"] == voice
        assert loaded["video_enabled"]
        assert loaded["services"]["llm"]["model"] == "test-llm"
        assert loaded["services"]["llm"]["has_api_key"]
        assert loaded["services"]["tts"]["model"] == "seed-audio-1.0"
        assert "provider" not in loaded["services"]["llm"]
        changed = reopened.patch(url, json={"video_enabled": False}).json()
        assert not changed["video_enabled"] and changed["voice_enabled"] == voice
    with stub.client(tmp_path, clock) as reopened:
        assert reopened.get(url).json() == changed


def test_runtime_ark_key_is_scoped_and_never_saved(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YOUJIAN_ARK_API_KEY", "local-test-runtime-only")
    url = "/api/v1/settings"
    ark_url = "https://ark.cn-beijing.volces.com/api/v3"
    with stub.client(tmp_path, clock) as client:
        assert not any(s["has_api_key"] for s in client.get(url).json()["services"].values())
        settings = client.patch(
            url, json={"services": {name: {"base_url": ark_url} for name in TEST_SERVICES}}
        ).json()
        assert {name for name, value in settings["services"].items() if value["has_api_key"]} == {
            "llm",
            "tts",
            "image",
            "video",
        }
        for target in (
            "http://ark.cn-beijing.volces.com/api/v3",
            "https://ark.cn-beijing.volces.com:9443/api/v3",
            "https://ark.cn-beijing.volces.com.example.test/api/v3",
            "https://openspeech.bytedance.com",
            "https://voice.cn-beijing.volces.com",
            "https://gateway.example.test/v1",
        ):
            changed = client.patch(
                url, json={"services": {name: {"base_url": target} for name in ("llm", "tts")}}
            ).json()
            assert not changed["services"]["llm"]["has_api_key"]
            assert not changed["services"]["tts"]["has_api_key"]
        ark_tts = client.patch(
            url, json={"services": {"tts": {"base_url": ark_url, "model": "test-tts"}}}
        ).json()
        assert ark_tts["services"]["tts"]["has_api_key"]
        assert client.patch(url, json={"timezone": "UTC"}).is_success
        changed = client.patch(url, json={"services": {"image": {"api_key": None}}}).json()
        assert not changed["services"]["image"]["has_api_key"]
        assert changed["services"]["video"]["has_api_key"]
        assert changed["services"]["tts"]["has_api_key"]
    monkeypatch.delenv("YOUJIAN_ARK_API_KEY")
    with stub.client(tmp_path, clock) as reopened:
        assert not any(s["has_api_key"] for s in reopened.get(url).json()["services"].values())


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
    assert len(stub.chat_calls("chat")) == 1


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
    (request,) = until(lambda: stub.chat_calls("chat"))
    model_messages = json.loads(request.content)["messages"]
    assert model_messages[-1] == {"role": "user", "content": "我还是喜欢吃香菜。"}
    assert "最后一条用户消息是它的转写" in model_messages[0]["content"]
    assert messages(client)[0]["parts"] == [part, transcript]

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
    configure(client, "llm", "stt")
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
            assert messages(client) == []
            assert stub.chat_calls("chat") == []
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
