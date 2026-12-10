"""Verify the publication and fallback behavior of multi-bubble replies."""

import json
from datetime import timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    MutableClock,
    ProviderStub,
    chat_path,
    chat_stage,
    configure,
    messages,
    say,
    tool_reply,
    until,
)
from youjian.main import create_app
from youjian.models import ErrorPart, ErrorView, MediaContent, Message, TextPart
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore, MediaRequest


def test_bubbles_commit_in_order_at_length_based_delays(
    tmp_path: Path, clock: MutableClock
) -> None:
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    now = clock()
    source = chat.accept_send(conversation, uuid4(), "send", now, "Asia/Shanghai", "在吗？", None)
    jobs = JobStore(database)
    job = jobs.next_reply()
    assert job is not None
    long_bubble = "刚走到家门口，才发现你刚才发的那条消息，我正想问你今天怎么样。"
    jobs.finish_reply(
        job,
        now=now,
        parts=[TextPart(text="我在")],
        requests=[],
        following_bubbles=("嗯", long_bubble),
    )

    def after(cursor: str) -> list[Message]:
        return chat.list_messages(conversation, None, cursor, 30).items

    (first,) = after(str(source.id))
    assert first.created_at == now
    second_at = now + timedelta(seconds=1.2)
    jobs.publish_next_bubble(second_at - timedelta(milliseconds=1))
    assert not after(str(first.id))
    jobs.publish_next_bubble(second_at)
    (second,) = after(str(first.id))
    third_at = second_at + timedelta(seconds=2.8)
    jobs.publish_next_bubble(third_at - timedelta(milliseconds=1))
    assert not after(str(second.id))
    jobs.publish_next_bubble(third_at)
    jobs.publish_next_bubble(third_at)
    (third,) = after(str(second.id))
    assert [message.parts for message in (first, second, third)] == [
        [TextPart(text=text)] for text in ("我在", "嗯", long_bubble)
    ]
    assert (second.created_at, third.created_at) == (second_at, third_at)
    assert all(message.reply_to_message_id == source.id for message in (first, second, third))


@pytest.mark.parametrize("video_fails", [False, True], ids=["video-success", "video-error"])
def test_ordered_visual_attachments_do_not_block_a_text_burst(
    tmp_path: Path, clock: MutableClock, video_fails: bool
) -> None:
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    now = clock()
    source = chat.accept_send(conversation, uuid4(), "send", now, "Asia/Shanghai", "发来看看", None)
    jobs = JobStore(database)
    job = jobs.next_reply()
    assert job is not None
    jobs.finish_reply(
        job,
        now=now,
        parts=[TextPart(text="刚好下雨了")],
        requests=[
            MediaRequest("image", "窗边"),
            MediaRequest("video", "雨"),
        ],
        following_bubbles=("雨声还挺好听。",),
    )

    def after(cursor: str) -> list[Message]:
        return chat.list_messages(conversation, None, cursor, 30).items

    (first,) = after(str(source.id))
    assert first.parts == [TextPart(text="刚好下雨了")]
    assert jobs.next_media("image") is None
    video = jobs.next_media("video")
    assert video is not None
    last_at = now + timedelta(seconds=3)
    result = (
        ErrorPart(
            error=ErrorView(code="provider_failed", message="视频生成失败。", service="video")
        )
        if video_fails
        else MediaContent(b"video", "video/mp4")
    )
    assert jobs.finish_media(video, now, result) == (
        "cancelled" if video_fails else "waiting_for_visual"
    )
    assert (jobs.next_media("image") is None) == video_fails
    jobs.publish_next_bubble(last_at)
    visual, last = after(str(first.id))
    assert [part.type for part in visual.parts] == ["error" if video_fails else "video"]
    assert last.parts == [TextPart(text="雨声还挺好听。")]


@pytest.mark.parametrize(
    ("model_text", "expected"),
    [
        ("嗯，我在这儿。", "嗯，我在这儿。"),
        ('{"bubbles": ["少一个括号"', '{"bubbles": ["少一个括号"'),
        ('{"bubbles":[42]}', '{"bubbles":[42]}'),
        ('```json\n{"bubbles":["慢慢讲。"]}\n```', "慢慢讲。"),
    ],
    ids=["plain", "malformed-json", "invalid-bubble", "fenced-json"],
)
def test_model_text_falls_back_or_extracts_fenced_json(
    client: TestClient, stub: ProviderStub, model_text: str, expected: str
) -> None:
    configure(client, "llm")
    stub.reply = lambda _: model_text
    source = say(client, "可以聊两句吗？")
    page = until(lambda: _after(client, source["id"]))
    (reply,) = page
    assert reply["parts"] == [{"type": "text", "text": expected}]
    assert reply["reply_to_message_id"] == source["id"]


def _after(client: TestClient, cursor: str) -> list[dict]:
    response = client.get(f"{chat_path(client)}/messages", params={"after": cursor})
    assert response.status_code == 200
    return response.json()["items"]


def test_worker_resumes_unpublished_bubbles_without_a_second_model_call(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock
) -> None:
    stub.reply = lambda _: json.dumps({"bubbles": ["我在", "慢慢说。"]}, ensure_ascii=False)
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        source = say(client, "在吗？")
        (first,) = until(lambda: _after(client, source["id"]))
        assert first["parts"] == [{"type": "text", "text": "我在"}]

    clock.current += timedelta(seconds=3)
    with stub.client(tmp_path, clock) as client:
        (second,) = until(lambda: _after(client, first["id"]))
        assert second["parts"] == [{"type": "text", "text": "慢慢说。"}]
        assert second["reply_to_message_id"] == source["id"]
        assert [item["id"] for item in messages(client)] == [
            source["id"],
            first["id"],
            second["id"],
        ]
    assert len(stub.chat_calls("chat")) == 1


@pytest.mark.parametrize("synthesis_fails", [False, True], ids=["audio", "tts-error"])
def test_spoken_burst_synthesizes_once_and_uses_the_final_bubble(
    tmp_path: Path, stub: ProviderStub, synthesis_fails: bool
) -> None:
    path = "/v1/audio/speech"
    gate = stub.gates[path] = Event()
    if synthesis_fails:
        stub.failed_paths.add(path)
    stub.reply = lambda payload: (
        tool_reply(send_voice=None)
        if chat_stage(payload) == "chat"
        else json.dumps({"bubbles": ["那可真够累的", "赶紧歇歇吧。"]}, ensure_ascii=False)
    )
    with TestClient(
        create_app(tmp_path, provider_transport=httpx.MockTransport(stub.request))
    ) as client:
        configure(client, "llm", "tts")
        assert client.patch("/api/v1/settings", json={"voice_enabled": True}).status_code == 200
        source = say(client, "今天加班好累")
        until(lambda: path in stub.paths())
        (first,) = _after(client, source["id"])
        assert first["parts"] == [{"type": "text", "text": "那可真够累的"}]
        gate.set()

        (last,) = until(lambda: _after(client, first["id"]))
        assert last["reply_to_message_id"] == source["id"]
        text, attached = last["parts"]
        assert text == {"type": "text", "text": "赶紧歇歇吧。"}
        if synthesis_fails:
            assert attached["type"] == "error" and attached["error"]["service"] == "tts"
        else:
            assert attached["type"] == "audio"
            assert client.get(attached["media"]["url"]).content == stub.audio
        (speech_request,) = [request for request in stub.calls if request.url.path == path]
        assert json.loads(speech_request.content)["input"] == "那可真够累的，赶紧歇歇吧。"
