"""Verify actual LangGraph turns, event visits, and durable deferred jobs."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    MutableClock,
    ProviderStub,
    assistant_parts,
    configure,
    conversation,
    messages,
    say,
    until,
    visit,
)


def test_memory_corrections_survive_restart(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    def extract(payload: dict) -> dict:
        text = payload["messages"][-1]["content"]
        changes = []
        if "陶艺" in text:
            changes.append({"key": "hobby:ceramics", "kind": "preference", "fact": "喜欢学陶艺。"})
        if text == "我以前住北京。":
            changes.append({"key": "current_city", "fact": "现在住在北京。"})
        return {"reply": "嗯，我记住啦。", "memories": changes}

    stub.reply = extract
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        original_id = conversation(client)
        beijing = say(client, "我住北京")
        until(lambda: assistant_parts(client, beijing["id"]))
        before = client.get("/api/v1/memories").json()["items"][0]
        assert before["fact"] == "现在住在北京。"

        for text in (
            "我搬到上海了。",
            "我以前住北京。",
            "我不吃香菜。",
            "我养了一只猫叫年糕。",
            "我下班喜欢学陶艺。",
        ):
            clock.current = clock.current.replace(second=clock.current.second + 1)
            user = say(client, text)
            until(lambda: assistant_parts(client, user["id"]))
        saved = client.get("/api/v1/memories").json()["items"]
        assert [memory["fact"] for memory in saved] == [
            "喜欢学陶艺。",
            "养了一只猫，叫年糕。",
            "不吃香菜。",
            "现在住在上海。",
        ]
        assert saved[-1]["id"] == before["id"]
        assert [memory["kind"] for memory in saved] == ["preference", "fact", "preference", "fact"]
        last_request = json.loads(stub.calls[-1].content)
        assert "养了一只猫，叫年糕。" in last_request["messages"][0]["content"]
        assert "小满" in last_request["messages"][0]["content"]
        assert "哪一段让你觉得糟呀" in last_request["messages"][0]["content"]
    with stub.client(tmp_path, clock) as reopened:
        assert conversation(reopened) == original_id
        assert reopened.get("/api/v1/memories").json()["items"] == saved
        assert len(messages(reopened)) == 12
        assert reopened.get("/api/v1/settings").json()["services"]["llm"]["has_api_key"]


def test_rescheduled_visit_is_due_only_after_new_local_date_and_greets_once(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    scheduled = say(client, "我下周三有个面试，有点慌。")
    until(lambda: assistant_parts(client, scheduled["id"]))
    memory_before = client.get("/api/v1/memories").json()["items"][0]
    assert memory_before["fact"] == "2026-12-16有面试。"
    changed = say(client, "改到周五了")
    until(lambda: assistant_parts(client, changed["id"]))
    memory_after = client.get("/api/v1/memories").json()["items"]
    assert len(memory_after) == 1
    assert memory_after[0]["id"] == memory_before["id"]
    assert memory_after[0]["fact"] == "2026-12-18有面试。"

    clock.current = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    assert visit(client)["greeting_message_id"] is None
    clock.current = datetime(2026, 12, 18, 15, 59, 59, tzinfo=UTC)
    assert visit(client)["greeting_message_id"] is None
    clock.current = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
    gate = Event()
    stub.gates["/v1/chat/completions"] = gate
    left_key, right_key = str(uuid4()), str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as executor:
        left = executor.submit(visit, client, key=left_key)
        right = executor.submit(visit, client, key=right_key)
        try:
            until(lambda: len(stub.calls) >= 3)
        finally:
            gate.set()
        first, second = left.result(timeout=4), right.result(timeout=4)
    greeting_ids = [r["greeting_message_id"] for r in (first, second) if r["greeting_message_id"]]
    assert len(greeting_ids) == 1
    assert visit(client, key=left_key) == first
    assert visit(client, key=right_key) == second
    assert not visit(client)["greeting_message_id"]
    greeting = next(m for m in messages(client) if m["id"] == greeting_ids[0])
    assert greeting["reply_to_message_id"] is None
    assert greeting["parts"] == [{"type": "text", "text": "那场面试聊得怎么样呀？"}]
    assert len(stub.calls) == 3


def test_reschedule_accepted_while_greeting_is_generating_invalidates_it(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    scheduled = say(client, "我下周三面试。")
    until(lambda: assistant_parts(client, scheduled["id"]))
    clock.current = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    gate = Event()
    stub.gates["/v1/chat/completions"] = gate
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(visit, client)
        try:
            until(lambda: len(stub.paths()) == 2)
            moved = say(client, "改到周五了。")
        finally:
            gate.set()
        assert pending.result(timeout=4)["greeting_message_id"] is None
    assert assistant_parts(client, moved["id"])
    assert client.get("/api/v1/memories").json()["items"][0]["fact"] == "2026-12-18有面试。"
    assert all(
        message["reply_to_message_id"] is not None
        for message in messages(client)
        if message["role"] == "assistant"
    )


def test_cancelled_event_is_not_greeted(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    say(client, "我下周三面试。")
    still_going = say(client, "面试没有取消，我还会去。")
    until(lambda: assistant_parts(client, still_going["id"]))
    assert client.get("/api/v1/memories").json()["items"][0]["fact"] == "2026-12-16有面试。"
    cancelled = say(client, "取消了。")
    until(lambda: assistant_parts(client, cancelled["id"]))
    clock.current = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    assert visit(client)["greeting_message_id"] is None
    assert client.get("/api/v1/memories").json() == {"items": []}
    assert len(stub.calls) == 3


def test_unsuccessful_greeting_can_be_retried_on_next_visit(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    scheduled = say(client, "我下周三面试。")
    until(lambda: assistant_parts(client, scheduled["id"]))
    clock.current = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    assert client.patch("/api/v1/settings", json={"reply_mode": "audio"}).status_code == 200
    key = str(uuid4())
    failed = visit(client, key=key)
    assert failed["greeting_message_id"] is None
    last = messages(client)[-1]
    assert last["reply_to_message_id"] is None
    assert last["parts"][0]["error"]["service"] == "tts"
    assert visit(client, key=key) == failed
    assert messages(client)[-1]["id"] == last["id"]

    configure(client, "tts")
    recovered = visit(client)["greeting_message_id"]
    assert recovered
    assert messages(client)[-1]["parts"][0]["type"] == "audio"
    assert visit(client)["greeting_message_id"] is None


@pytest.mark.parametrize(
    ("mode", "types"),
    [
        ("text", ["text"]),
        ("audio", ["audio"]),
        ("both", ["text", "audio"]),
    ],
)
def test_audio_and_both_reply_modes_deliver_expected_parts(
    client: TestClient, stub: ProviderStub, mode: str, types: list[str]
) -> None:
    configure(client, "llm", "tts")
    assert (
        client.patch("/api/v1/settings", json={"reply_mode": mode, "voice_id": "quiet"}).status_code
        == 200
    )
    source = say(client, "我到家啦。")
    observed = until(
        lambda: (
            (parts := assistant_parts(client, source["id"])) and len(parts) == len(types) and parts
        )
    )
    assert [part["type"] for part in observed] == types
    if "audio" in types:
        actual = client.get(observed[-1]["media"]["url"])
        assert actual.content == stub.audio
        speech = next(req for req in stub.calls if req.url.path.endswith("/audio/speech"))
        assert json.loads(speech.content)["voice"] == "quiet"

    next_turn = say(client, "你还记得刚才聊什么吗？")
    until(lambda: len(assistant_parts(client, next_turn["id"])) >= len(types))
    latest_prompt = json.loads(
        [req for req in stub.calls if req.url.path.endswith("/chat/completions")][-1].content
    )
    earlier_assistant = [
        m["content"] for m in latest_prompt["messages"] if m["role"] == "assistant"
    ]
    assert earlier_assistant == ["嗯，我听着呢。"]


def test_partial_media_failure_does_not_discard_text_or_block_new_turns(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "tts", "video")
    client.patch("/api/v1/settings", json={"reply_mode": "both"})
    video_path = "/v1/videos/vid-demo"
    gate = Event()
    stub.gates[video_path] = gate
    stub.failed_paths.add(video_path)
    try:
        source = say(client, "拍个视频让我看看吧。")
        until(lambda: video_path in stub.paths())
        second = say(client, "现在外面下雨了。")
        until(lambda: len(assistant_parts(client, second["id"])) == 2)
        original_parts = assistant_parts(client, source["id"])
        assert [part["type"] for part in original_parts] == ["text", "audio"]
        original_ids = [
            m["id"] for m in messages(client) if m["reply_to_message_id"] == source["id"]
        ]
    finally:
        gate.set()
    parts = until(
        lambda: (result := assistant_parts(client, source["id"])) and len(result) == 3 and result
    )
    assert parts[:2] == original_parts
    assert parts[2]["type"] == "error"
    assert parts[2]["error"]["service"] == "video"
    final_ids = [m["id"] for m in messages(client) if m["reply_to_message_id"] == source["id"]]
    assert final_ids[:2] == original_ids
    assert len(set(final_ids)) == 3


def test_model_can_share_food_image_but_respects_a_prohibition(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "image")
    stub.reply = lambda payload: {
        "reply": "我刚做了碗番茄面。",
        "media": [{"kind": "image", "prompt": "厨房里的一碗热番茄面"}],
    }
    prohibited = say(client, "今天晚饭吃了啥？别发照片。")
    until(lambda: assistant_parts(client, prohibited["id"]))
    assert stub.paths() == ["/v1/chat/completions"]
    source = say(client, "聊聊你做的饭吧。")
    parts = until(
        lambda: (result := assistant_parts(client, source["id"])) and len(result) == 2 and result
    )
    assert parts[0]["type"] == "text"
    assert client.get(parts[1]["media"]["url"]).content == stub.image
    assert [req.url.path for req in stub.calls].count("/v1/images/generations") == 1
    assert "番茄面" in json.loads(stub.calls[-1].content)["prompt"]


def test_pending_reply_resumes_after_restart_without_duplicate_send(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    path = "/v1/chat/completions"
    stub.gates[path] = Event()
    key = str(uuid4())
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        sent = say(client, "我住北京", key=key)
        until(lambda: path in stub.paths())
        assert messages(client) == [sent]
    stub.gates[path].set()
    with stub.client(tmp_path, clock) as reopened:
        assert say(reopened, "我住北京", key=key) == sent
        assert until(lambda: assistant_parts(reopened, sent["id"])) == [
            {"type": "text", "text": "嗯，我听着呢。"}
        ]
        assert len(messages(reopened)) == 2
        assert reopened.get("/api/v1/memories").json()["items"][0]["fact"] == "现在住在北京。"
        assert stub.paths().count(path) == 2


def test_submitted_video_resumes_after_restart_without_vendor_resubmission(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    poll = "/v1/videos/vid-demo"
    submit = "/v1/videos"
    stub.gates[poll] = Event()
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm", "video")
        source = say(client, "发个视频嘛。")
        until(lambda: poll in stub.paths())
        visible = [m for m in messages(client) if m["reply_to_message_id"] == source["id"]]
        assert len(visible) == 1 and visible[0]["parts"][0]["type"] == "text"
    stub.gates[poll].set()
    with stub.client(tmp_path, clock) as reopened:
        parts = until(
            lambda: (
                (result := assistant_parts(reopened, source["id"])) and len(result) == 2 and result
            )
        )
        assert parts[1]["type"] == "video"
        assert reopened.get(parts[1]["media"]["url"]).content == stub.video
        assert stub.paths().count(submit) == 1
        assert stub.paths().count(poll) == 2


def test_dashscope_video_adapter_downloads_a_signed_clip_without_leaking_key(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm")
    assert (
        client.patch(
            "/api/v1/settings",
            json={
                "services": {
                    "video": {
                        "base_url": "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1",
                        "model": "wan2.6-t2v",
                        "api_key": "test-dashscope-token",
                    }
                }
            },
        ).status_code
        == 200
    )
    source = say(client, "拍个视频好吗。")
    parts = until(
        lambda: (result := assistant_parts(client, source["id"])) and len(result) == 2 and result
    )
    assert parts[1]["type"] == "video"
    assert client.get(parts[1]["media"]["url"]).content == stub.video
    submit, poll, download = stub.calls[1:]
    assert submit.url.path == "/api/v1/services/aigc/video-generation/video-synthesis"
    assert submit.headers["x-dashscope-async"] == "enable"
    assert json.loads(submit.content)["model"] == "wan2.6-t2v"
    assert poll.url.path == "/api/v1/tasks/wan-demo"
    assert (
        submit.headers["authorization"]
        == poll.headers["authorization"]
        == "Bearer test-dashscope-token"
    )
    assert download.url.host == "media.example.test"
    assert "authorization" not in download.headers


def test_voice_failure_in_both_mode_keeps_the_published_text(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "tts")
    client.patch("/api/v1/settings", json={"reply_mode": "both"})
    stub.failed_paths.add("/v1/audio/speech")
    sent = say(client, "今天过得挺好。")
    result = until(
        lambda: (parts := assistant_parts(client, sent["id"])) and len(parts) == 2 and parts
    )
    assert result[0] == {"type": "text", "text": "嗯，我听着呢。"}
    assert result[1]["type"] == "error"
    assert result[1]["error"]["service"] == "tts"


def test_model_can_book_an_event_outside_the_recognized_phrases(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")

    def model_response(payload: dict) -> dict:
        if "重新进入聊天" in payload["messages"][-1]["content"]:
            return {"reply": "陶艺课学得怎么样呀？"}
        return {
            "reply": "听起来挺有意思的。",
            "event": {"action": "schedule", "title": "陶艺课", "date": "2026-12-14"},
        }

    stub.reply = model_response
    sent = say(client, "下周一去陶艺工坊上第一节课。")
    until(lambda: assistant_parts(client, sent["id"]))
    assert client.get("/api/v1/memories").json()["items"][0]["fact"] == "2026-12-14有陶艺课。"
    clock.current = datetime(2026, 12, 14, 16, 0, tzinfo=UTC)
    greeting = visit(client)
    assert greeting["greeting_message_id"] == messages(client)[-1]["id"]
    assert messages(client)[-1]["parts"] == [{"type": "text", "text": "陶艺课学得怎么样呀？"}]


def test_invalid_image_content_does_not_block_the_next_image(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "image")
    original = stub.image
    stub.image = original[:29] + b"\x00\x00\x00\x00" + original[33:]
    broken = say(client, "发张照片看看。")
    result = until(
        lambda: (parts := assistant_parts(client, broken["id"])) and len(parts) == 2 and parts
    )
    assert result[1]["type"] == "error"
    assert result[1]["error"]["service"] == "image"

    stub.image = original
    repaired = say(client, "再发张照片看看。")
    result = until(
        lambda: (parts := assistant_parts(client, repaired["id"])) and len(parts) == 2 and parts
    )
    assert result[1]["type"] == "image"
    assert client.get(result[1]["media"]["url"]).content == original
