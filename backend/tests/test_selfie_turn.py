"""Follow an avatar through chat, delayed media, and OpenAI-compatible uploads."""

import json
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from tests.conftest import (
    MutableClock,
    ProviderStub,
    assistant_parts,
    configure,
    say,
    short_image,
    tool_reply,
    until,
)
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore, MediaRequest


def _reference_color(request: httpx.Request, field: str) -> tuple[int, int, int]:
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data;")
    form = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\n\r\n".encode() + request.content
    )
    (part,) = (
        part
        for part in form.iter_parts()
        if part.get_param("name", header="content-disposition") == field
    )
    assert part.get_content_type() == "image/jpeg"
    with Image.open(BytesIO(part.get_payload(decode=True))) as image:
        assert image.format == "JPEG"
        return image.convert("RGB").getpixel((image.width // 2, image.height // 2))


def test_chat_uses_the_turn_avatar_only_for_photos_even_if_video_is_a_selfie(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "image", "video")
    client.patch("/api/v1/settings", json={"video_enabled": True}).raise_for_status()
    avatar = "/api/v1/settings/persona/avatar"
    animation = BytesIO()
    Image.new("RGB", (64, 96), "red").save(
        animation,
        format="GIF",
        save_all=True,
        append_images=[Image.new("RGB", (64, 96), "blue")],
        duration=100,
        loop=0,
    )
    client.put(
        avatar, files={"file": ("actor.gif", animation.getvalue(), "image/gif")}
    ).raise_for_status()

    greeting = "我下班到家啦。"

    def model_reply(payload: dict) -> str | dict:
        last = payload["messages"][-1]
        if last["role"] == "tool":
            return "我也刚回家。"
        selfie = {"prompt": "我在家门口", "framing": "selfie"}
        if last["content"] == greeting:
            return tool_reply(send_photo=selfie, send_video=selfie)
        return tool_reply(send_photo=selfie)

    stub.reply = model_reply
    poll_path = "/v1/videos/vid-demo"
    gate = Event()
    stub.gates[poll_path] = gate
    try:
        first = say(client, greeting)
        until(lambda: poll_path in stub.paths())
        assert assistant_parts(client, first["id"]) == []
        assert "/v1/images/edits" not in stub.paths()
        client.put(
            avatar, files={"file": ("new.png", short_image((0, 255, 0)), "image/png")}
        ).raise_for_status()
    finally:
        gate.set()
    until(lambda: any(p["type"] == "text" for p in assistant_parts(client, first["id"])))
    first_parts = assistant_parts(client, first["id"])
    assert [p["type"] for p in first_parts] == ["video", "image", "text"]
    assert client.get(first_parts[0]["media"]["url"]).content == stub.video
    assert client.get(first_parts[1]["media"]["url"]).content == stub.image
    (video,) = (req for req in stub.calls if req.url.path == "/v1/videos")
    (photo,) = (req for req in stub.calls if req.url.path == "/v1/images/edits")
    assert b'name="input_reference"' not in video.content
    assert "前置镜头".encode() in video.content
    assert "参考头像".encode() not in video.content
    red, green, blue = _reference_color(photo, "image")
    assert red > 245 and green < 8 and blue < 8

    second = say(client, "现在想看看你的自拍。")
    until(lambda: any(p["type"] == "image" for p in assistant_parts(client, second["id"])))
    old_photo, new_photo = (req for req in stub.calls if req.url.path == "/v1/images/edits")
    assert old_photo is photo
    red, green, blue = _reference_color(new_photo, "image")
    assert green > 245 and red < 8 and blue < 8
    assert "/v1/images/generations" not in stub.paths()


def test_legacy_video_resumes_without_capturing_portrait_and_photo_uses_an_avatar(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    avatar = "/api/v1/settings/persona/avatar"
    red_avatar = short_image((255, 0, 0))
    with stub.client(tmp_path, clock) as client:
        configure(client, "image", "video")
        client.patch("/api/v1/settings", json={"video_enabled": True}).raise_for_status()
        client.put(avatar, files={"file": ("red.png", red_avatar, "image/png")}).raise_for_status()

    database = Database(tmp_path)
    chat = ChatStore(database)
    jobs = JobStore(database)

    def queue_old_turn(requests: list[MediaRequest]) -> UUID:
        source = chat.accept_send(
            chat.conversation_id(),
            uuid4(),
            "fingerprint",
            clock(),
            "Asia/Shanghai",
            "分享一下",
            None,
        )
        turn = jobs.next_reply()
        assert turn is not None
        jobs.finish_reply(turn, now=clock(), parts=[], requests=requests)
        return source.id

    selfie_turn = queue_old_turn(
        [
            MediaRequest("video", "角色设定：爱做饭。\n场景：拿着午饭自拍"),
            MediaRequest("image", "场景：我手持手机自拍"),
        ]
    )
    scenery_turn = queue_old_turn(
        [
            MediaRequest(
                "image", "角色设定：爱自拍。\n场景：不要自拍，只拍窗外的雨。角色入镜时保留成年形象"
            )
        ]
    )
    assert jobs.get_turn_portrait(selfie_turn) is None
    poll_path = "/v1/videos/vid-demo"
    gate = Event()
    stub.gates[poll_path] = gate
    with stub.client(tmp_path, clock) as client:
        until(lambda: poll_path in stub.paths())
        assert jobs.get_turn_portrait(selfie_turn) is None
        new_avatar = short_image((0, 255, 0))
        client.put(
            avatar, files={"file": ("green.png", new_avatar, "image/png")}
        ).raise_for_status()
        # Shut down before the remote task completes or the old deferred selfie can start.
        assert "/v1/images/edits" not in stub.paths()
    gate.set()
    with stub.client(tmp_path, clock) as client:
        until(lambda: any(p["type"] == "image" for p in assistant_parts(client, str(selfie_turn))))
        until(lambda: any(p["type"] == "image" for p in assistant_parts(client, str(scenery_turn))))
    (video,) = (r for r in stub.calls if r.url.path == "/v1/videos")
    (selfie,) = (r for r in stub.calls if r.url.path == "/v1/images/edits")
    (scene,) = (r for r in stub.calls if r.url.path == "/v1/images/generations")
    assert b'name="input_reference"' not in video.content
    assert "前置镜头".encode() in video.content
    assert "参考头像".encode() not in video.content
    red, green, blue = _reference_color(selfie, "image")
    assert green > 245 and red < 8 and blue < 8
    scene_body = json.loads(scene.content)
    assert "画面中没有人物" in scene_body["prompt"] and "窗外的雨" in scene_body["prompt"]
    assert "爱自拍" not in scene_body["prompt"] and "image" not in scene_body
    assert jobs.get_turn_portrait(selfie_turn) is None
