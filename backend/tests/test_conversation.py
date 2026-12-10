"""Verify actual LangGraph turns, event visits, and durable deferred jobs."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, MetaData, Text, select

from tests.conftest import (
    MutableClock,
    ProviderStub,
    assistant_parts,
    chat_path,
    configure,
    conversation,
    messages,
    offered_tools,
    say,
    tool_reply,
    until,
    visit,
)
from youjian.models import ServiceConfigPatch, SettingsPatch
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore, MediaRequest
from youjian.storage.schema import conversations, media_jobs
from youjian.storage.schema import messages as message_table
from youjian.storage.settings import SettingsStore


def current_memories(client: TestClient) -> list[dict]:
    return client.get("/api/v1/memories").json()["items"]


def schedule_interview(existing: list[dict], turn: list[dict]) -> list[dict]:
    text = turn[0]["content"]
    original = next((item for item in existing if item["kind"] == "event"), None)
    if text == "取消了。" and original:
        return [
            {
                "action": "invalidate",
                "kind": "event",
                "target_id": original["id"],
                "fact": original["fact"],
                "event_at": None,
                "follow_up_after": None,
            }
        ]
    if "下周三" in text:
        day = 16
    elif "改到周五" in text and original:
        day = 18
    else:
        return []
    return [
        {
            "action": "update" if original else "add",
            "kind": "event",
            "target_id": original["id"] if original else None,
            "fact": f"2026-12-{day}有面试。",
            "event_at": f"2026-12-{day}T14:00:00+08:00",
            "follow_up_after": f"2026-12-{day + 1}T00:00:00+08:00",
        }
    ]


def test_memory_corrections_survive_restart(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    def extract(existing: list[dict], turn: list[dict]) -> list[dict]:
        facts = {
            "我住北京": ("fact", "现在住在北京。"),
            "我搬到上海了。": ("fact", "现在住在上海。"),
            "我不吃香菜。": ("preference", "不吃香菜。"),
            "我养了一只猫叫年糕。": ("fact", "养了一只猫，叫年糕。"),
            "我下班喜欢学陶艺。": ("preference", "喜欢学陶艺。"),
        }
        text = turn[0]["content"]
        if text not in facts:
            return []
        kind, fact = facts[text]
        target = next(
            (m["id"] for m in existing if text == "我搬到上海了。" and "北京" in m["fact"]), None
        )
        return [
            {
                "action": "update" if target else "add",
                "target_id": target,
                "kind": kind,
                "fact": fact,
                "event_at": None,
                "follow_up_after": None,
            }
        ]

    stub.extract = extract
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        original_id = conversation(client)
        beijing = say(client, "我住北京")
        until(lambda: assistant_parts(client, beijing["id"]))
        before = until(lambda: current_memories(client))[0]
        assert before["fact"] == "现在住在北京。"

        for text, remembered in (
            ("我搬到上海了。", "现在住在上海。"),
            ("我以前住北京。", "现在住在上海。"),
            ("我不吃香菜。", "不吃香菜。"),
            ("我养了一只猫叫年糕。", "养了一只猫，叫年糕。"),
            ("我下班喜欢学陶艺。", "喜欢学陶艺。"),
        ):
            clock.current = clock.current.replace(second=clock.current.second + 1)
            user = say(client, text)
            until(lambda: assistant_parts(client, user["id"]))
            until(lambda: any(m["fact"] == remembered for m in current_memories(client)))
        saved = until(lambda: (items := current_memories(client)) and len(items) == 4 and items)
        assert [memory["fact"] for memory in saved] == [
            "喜欢学陶艺。",
            "养了一只猫，叫年糕。",
            "不吃香菜。",
            "现在住在上海。",
        ]
        assert saved[-1]["id"] == before["id"]
        assert [memory["kind"] for memory in saved] == ["preference", "fact", "preference", "fact"]
        last_request = json.loads(stub.chat_calls("chat")[-1].content)
        assert "养了一只猫，叫年糕。" in last_request["messages"][0]["content"]
        assert "小又" in last_request["messages"][0]["content"]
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
    stub.extract = schedule_interview
    scheduled = say(client, "我下周三有个面试，有点慌。")
    until(lambda: assistant_parts(client, scheduled["id"]))
    memory_before = until(lambda: current_memories(client))[0]
    assert memory_before["fact"] == "2026-12-16有面试。"
    changed = say(client, "改到周五了")
    until(lambda: assistant_parts(client, changed["id"]))
    memory_after = until(
        lambda: (
            (items := current_memories(client))
            and items[0]["fact"] == "2026-12-18有面试。"
            and items
        )
    )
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
            until(lambda: stub.chat_calls("visit"))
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
    assert len(stub.chat_calls("visit")) == 1


def test_reschedule_accepted_while_greeting_is_generating_invalidates_it(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    stub.extract = schedule_interview
    scheduled = say(client, "我下周三面试。")
    until(lambda: assistant_parts(client, scheduled["id"]))
    until(lambda: current_memories(client))
    clock.current = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    default_greeting = stub.greet

    def evaluate_visit(due: list[dict], recent: list[dict]) -> dict:
        if any("改到周五" in item["content"] for item in recent):
            return {"should_greet": False, "resolved_event_ids": [], "greeting_text": None}
        return default_greeting(due, recent)

    stub.greet = evaluate_visit
    gate = Event()
    stub.gates["/v1/chat/completions"] = gate
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(visit, client)
        try:
            until(lambda: stub.chat_calls("visit"))
            moved = say(client, "改到周五了。")
        finally:
            gate.set()
        assert pending.result(timeout=4)["greeting_message_id"] is None
    until(lambda: assistant_parts(client, moved["id"]))
    until(lambda: current_memories(client)[0]["fact"] == "2026-12-18有面试。")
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
    stub.extract = schedule_interview
    say(client, "我下周三面试。")
    still_going = say(client, "面试没有取消，我还会去。")
    until(lambda: assistant_parts(client, still_going["id"]))
    assert until(lambda: current_memories(client))[0]["fact"] == "2026-12-16有面试。"
    cancelled = say(client, "取消了。")
    until(lambda: assistant_parts(client, cancelled["id"]))
    until(lambda: not current_memories(client))
    clock.current = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    assert visit(client)["greeting_message_id"] is None
    assert client.get("/api/v1/memories").json() == {"items": []}
    assert len(stub.chat_calls("chat")) == 3
    assert not stub.chat_calls("visit")


@pytest.mark.parametrize(
    ("voice_enabled", "configured_tts", "choose_voice", "expected_types"),
    [
        (False, True, True, ["text"]),
        (True, False, True, ["text"]),
        (True, True, False, ["text"]),
        (True, True, True, ["audio"]),
        (True, True, True, ["text", "error"]),
    ],
    ids=["disabled", "unconfigured", "model-keeps-text", "voiced", "speech-failure"],
)
def test_due_greeting_uses_the_selected_format_and_preserves_context(
    client: TestClient,
    clock: MutableClock,
    stub: ProviderStub,
    voice_enabled: bool,
    configured_tts: bool,
    choose_voice: bool,
    expected_types: list[str],
) -> None:
    configure(client, "llm")
    if configured_tts:
        configure(client, "tts")
    stub.extract = schedule_interview
    stub.send_visit_voice = choose_voice
    if "error" in expected_types:
        stub.failed_paths.add("/v1/audio/speech")
    scheduled = say(client, "我下周三面试。")
    until(lambda: assistant_parts(client, scheduled["id"]))
    until(lambda: current_memories(client))
    clock.current = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    assert (
        client.patch(
            "/api/v1/settings", json={"voice_enabled": voice_enabled, "video_enabled": True}
        ).status_code
        == 200
    )
    key = str(uuid4())
    receipt = visit(client, key=key)
    last = messages(client)[-1]
    assert receipt["greeting_message_id"] == last["id"]
    assert last["reply_to_message_id"] is None
    text = "那场面试聊得怎么样呀？"
    assert [part["type"] for part in last["parts"]] == expected_types
    if "text" in expected_types:
        assert last["parts"][0] == {"type": "text", "text": text}
    initial = json.loads(stub.chat_calls("visit")[0].content)
    assert offered_tools(initial) == ({"send_voice"} if voice_enabled and configured_tts else set())
    speech = [request for request in stub.calls if request.url.path.endswith("/audio/speech")]
    if expected_types != ["text"]:
        (utterance,) = speech
        assert json.loads(utterance.content)["input"] == text
        assert len(stub.chat_calls("visit_tool_result")) == 1
        if "audio" in expected_types:
            assert client.get(last["parts"][0]["media"]["url"]).content == stub.audio
        else:
            assert last["parts"][1]["error"]["service"] == "tts"
    else:
        assert speech == []
        assert stub.chat_calls("visit_tool_result") == []
    assert visit(client, key=key) == receipt
    assert messages(client)[-1]["id"] == last["id"]
    assert visit(client)["greeting_message_id"] is None
    assert current_memories(client)[0]["status"] == "followed_up"
    answer = say(client, "还挺顺利。")
    until(lambda: assistant_parts(client, answer["id"]))
    context = json.loads(stub.chat_calls("chat")[-1].content)["messages"]
    assert context[-2] == {"role": "assistant", "content": text}


@pytest.mark.parametrize(
    ("voice_enabled", "video_enabled"),
    [
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ],
    ids=["both-off", "voice-only", "video-only", "both-on"],
)
def test_independent_media_switches_allow_proactive_sharing_and_a_choice_of_reply_format(
    client: TestClient, stub: ProviderStub, voice_enabled: bool, video_enabled: bool
) -> None:
    configure(client, "llm", "tts", "video")
    assert (
        client.patch(
            "/api/v1/settings",
            json={
                "voice_enabled": voice_enabled,
                "video_enabled": video_enabled,
                "voice_id": "quiet",
            },
        ).status_code
        == 200
    )
    final_text = "雨刚停，我把窗户又打开了。"

    def choose_media(payload: dict) -> str | dict:
        latest = payload["messages"][-1]
        if latest["role"] == "user" and latest["content"] == "我到家啦。":
            return tool_reply(send_voice=None, send_video="雨后打开窗户")
        return final_text

    stub.reply = choose_media
    source = say(client, "我到家啦。")
    types = ["audio" if voice_enabled else "text"]
    expected_tools = set()
    if voice_enabled:
        expected_tools.add("send_voice")
    if video_enabled:
        types.insert(0, "video")
        expected_tools.add("send_video")
    observed = until(
        lambda: (
            (parts := assistant_parts(client, source["id"])) and len(parts) == len(types) and parts
        )
    )
    if not voice_enabled:
        assert observed[-1] == {"type": "text", "text": final_text}
    assert [part["type"] for part in observed] == types
    assert offered_tools(json.loads(stub.chat_calls("chat")[0].content)) == expected_tools
    final_request = json.loads(stub.chat_calls("tool_result")[0].content)
    assert offered_tools(final_request) == set()
    assert {
        item["tool_call_id"]: json.loads(item["content"])["status"]
        for item in final_request["messages"]
        if item["role"] == "tool"
    } == {
        "test-call-send_voice": "queued" if voice_enabled else "unavailable",
        "test-call-send_video": "queued" if video_enabled else "unavailable",
    }
    by_type = {part["type"]: part for part in observed}
    speech = [req for req in stub.calls if req.url.path.endswith("/audio/speech")]
    if voice_enabled:
        assert client.get(by_type["audio"]["media"]["url"]).content == stub.audio
        (voice_request,) = speech
        assert json.loads(voice_request.content)["voice"] == "quiet"
        assert json.loads(voice_request.content)["input"] == final_text
    else:
        assert speech == []
    if video_enabled:
        assert client.get(by_type["video"]["media"]["url"]).content == stub.video
        (video_request,) = [req for req in stub.calls if req.url.path.endswith("/videos")]
        assert "雨后打开窗户".encode() in video_request.content
        assert "前置镜头自拍".encode() not in video_request.content
        assert "画面中没有人物".encode() in video_request.content
        assert "第一人称手机视角".encode() in video_request.content
        assert "禁止第三人称".encode() in video_request.content
    else:
        assert "/v1/videos" not in stub.paths()

    next_turn = say(client, "你还记得刚才聊什么吗？")
    assert until(lambda: assistant_parts(client, next_turn["id"])) == [
        {"type": "text", "text": final_text}
    ]
    latest_prompt = json.loads(stub.chat_calls("chat")[-1].content)
    earlier_assistant = [
        m["content"] for m in latest_prompt["messages"] if m["role"] == "assistant"
    ]
    expected_history = ["[发送了视频]", final_text] if video_enabled else [final_text]
    assert earlier_assistant == expected_history


@pytest.mark.parametrize("invalid_download", [False, True], ids=["valid-video", "invalid-video"])
def test_video_gates_the_entire_turn_through_download_while_later_replies_continue(
    client: TestClient, stub: ProviderStub, invalid_download: bool
) -> None:
    configure(client, "llm", "tts", "image", "video")
    assert (
        client.patch(
            "/api/v1/settings", json={"voice_enabled": True, "video_enabled": True}
        ).status_code
        == 200
    )

    def choose_media(payload: dict) -> str | dict:
        latest = payload["messages"][-1]
        if latest["role"] == "tool":
            return "嗯，我听着呢。"
        if "视频" in latest["content"]:
            return tool_reply(
                send_voice=None, send_photo="窗外的雨", send_video="第三人称机位拍外面下雨"
            )
        return tool_reply(send_voice=None)

    stub.reply = choose_media
    video_path = "/v1/videos/vid-demo/content"
    gate = Event()
    stub.gates[video_path] = gate
    if invalid_download:
        stub.video = b"provider-private-invalid-video-body"
    try:
        source = say(client, "拍个视频让我看看吧。")
        until(lambda: video_path in stub.paths())
        assert assistant_parts(client, source["id"]) == []
        assert "/v1/audio/speech" not in stub.paths()
        assert "/v1/images/generations" not in stub.paths()
        second = say(client, "现在外面下雨了。")
        second_parts = until(lambda: assistant_parts(client, second["id"]))
        assert [part["type"] for part in second_parts] == ["audio"]
        assert assistant_parts(client, source["id"]) == []
        assert not stub.chat_calls("memory")
    finally:
        gate.set()
    if invalid_download:
        (error,) = until(lambda: assistant_parts(client, source["id"]))
        assert error["type"] == "error"
        assert error["error"]["service"] == "video"
        assert stub.paths().count("/v1/audio/speech") == 1
        assert "/v1/images/generations" not in stub.paths()
    else:
        parts = until(
            lambda: (
                (result := assistant_parts(client, source["id"])) and len(result) == 3 and result
            )
        )
        assert parts[0]["type"] == "video"
        assert client.get(parts[0]["media"]["url"]).content == stub.video
        assert [part["type"] for part in parts] == ["video", "image", "audio"]
        assert len({part["media"]["id"] for part in parts}) == 3
    until(lambda: len(stub.chat_calls("memory")) == 2)


@pytest.mark.parametrize(
    ("with_video", "voice", "broken_image"),
    [
        (False, False, False),
        (False, True, False),
        (True, False, False),
        (True, True, False),
        (True, True, True),
    ],
    ids=[
        "photo-text",
        "photo-voice",
        "video-photo-text",
        "video-photo-voice",
        "video-then-failed-photo",
    ],
)
def test_pending_photo_holds_the_caption_until_media_is_readable(
    client: TestClient, stub: ProviderStub, with_video: bool, voice: bool, broken_image: bool
) -> None:
    configure(client, "llm", "image", "video", "tts")
    client.patch(
        "/api/v1/settings", json={"video_enabled": with_video, "voice_enabled": voice}
    ).raise_for_status()
    photo = {"prompt": "我正对着画板改稿子", "framing": "selfie"}
    caption = "现在正对着画板改稿子呢。"

    def share_work(payload: dict) -> str | dict:
        if payload["messages"][-1]["role"] == "tool":
            if voice:
                return json.dumps(
                    {
                        "bubbles": ["刚拍了张现在的样子，等下就能看到啦。", caption, "你呢？"],
                        "emotion_tag": "neutral",
                        "media_action": None,
                    },
                    ensure_ascii=False,
                )
            return "刚拍了张现在的样子，等下就能看到啦，" + caption
        choices = {"send_photo": photo}
        if with_video:
            choices["send_video"] = photo
        if voice:
            choices["send_voice"] = {}
        return tool_reply(**choices)

    stub.reply = share_work
    path = chat_path(client) + "/messages"
    image_path = "/v1/images/edits"
    image_gate = Event()
    stub.gates[image_path] = image_gate
    if broken_image:
        stub.image = b"unreadable image"
    try:
        source = say(client, "这会你在干嘛呢？我想看看你")
        until(lambda: image_path in stub.paths())
        assert "/v1/audio/speech" not in stub.paths()
        paused = client.get(path).json()
        visible = [m for m in paused["items"] if m["reply_to_message_id"] == source["id"]]
        assert [[p["type"] for p in m["parts"]] for m in visible] == (
            [["video"]] if with_video else []
        )
        if with_video:
            assert client.get(visible[0]["parts"][0]["media"]["url"]).content == stub.video
    finally:
        image_gate.set()

    def after(cursor: str) -> dict:
        page = client.get(path, params={"after": cursor, "limit": 1}).json()
        return page if page["items"] else {}

    image_page = until(lambda: after(paused["newer_cursor"]))
    (image_message,) = image_page["items"]
    assert image_message["reply_to_message_id"] == source["id"]
    (part,) = image_message["parts"]
    if broken_image:
        assert part["type"] == "error" and part["error"]["service"] == "image"
        until(lambda: stub.chat_calls("memory"))
        assert after(image_page["newer_cursor"]) == {}
        assert "/v1/audio/speech" not in stub.paths()
        return
    assert part["type"] == "image" and client.get(part["media"]["url"]).content == stub.image
    (reply,) = until(lambda: after(image_page["newer_cursor"]))["items"]
    assert reply["id"] != image_message["id"] and reply["reply_to_message_id"] == source["id"]
    if voice:
        (voice_part,) = reply["parts"]
        assert voice_part["type"] == "audio"
        assert client.get(voice_part["media"]["url"]).content == stub.audio
        (speech,) = (req for req in stub.calls if req.url.path.endswith("/audio/speech"))
        assert json.loads(speech.content)["input"] == caption + "你呢？"
        assert [p["type"] for p in assistant_parts(client, source["id"])] == (
            ["video", "image", "audio"] if with_video else ["image", "audio"]
        )
    else:
        assert reply["parts"] == [{"type": "text", "text": caption}]


def test_model_can_share_food_image_but_respects_a_prohibition(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "image")

    def share_dinner(payload: dict) -> str | dict:
        latest = payload["messages"][-1]
        if latest["role"] == "user" and "聊聊" in latest["content"]:
            return tool_reply(send_photo="厨房里的一碗热番茄面")
        return "我刚做了碗番茄面。"

    stub.reply = share_dinner
    prohibited = say(client, "聊聊你今天晚饭吃了啥，别发照片。")
    until(lambda: assistant_parts(client, prohibited["id"]))
    declined = json.loads(stub.chat_calls("tool_result")[0].content)["messages"][-1]
    assert json.loads(declined["content"]) == {"status": "declined"}
    assert not any(path.endswith("/images/generations") for path in stub.paths())
    source = say(client, "聊聊你做的饭吧。")
    parts = until(
        lambda: (result := assistant_parts(client, source["id"])) and len(result) == 2 and result
    )
    assert [part["type"] for part in parts] == ["image", "text"]
    assert client.get(parts[0]["media"]["url"]).content == stub.image
    assert [req.url.path for req in stub.calls].count("/v1/images/generations") == 1
    image_request = next(req for req in stub.calls if req.url.path.endswith("/images/generations"))
    assert "番茄面" in json.loads(image_request.content)["prompt"]
    tool_result = json.loads(stub.chat_calls("tool_result")[-1].content)["messages"][-1]
    assert tool_result["tool_call_id"] == "test-call-send_photo"
    assert json.loads(tool_result["content"]) == {"status": "queued"}


def test_pending_reply_resumes_after_restart_without_duplicate_send(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    stub.extract = lambda existing, turn: [
        {
            "action": "add",
            "kind": "fact",
            "target_id": None,
            "fact": "现在住在北京。",
            "event_at": None,
            "follow_up_after": None,
        }
    ]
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
        assert until(lambda: current_memories(reopened))[0]["fact"] == "现在住在北京。"
        assert len(stub.chat_calls("chat")) == 2


def test_restart_resumes_submitted_video_and_warns_if_unsubmitted_video_is_disabled(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    poll = "/v1/videos/vid-demo"
    submit = "/v1/videos"
    stub.gates[poll] = Event()
    database = Database(tmp_path)
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm", "video")
        assert client.patch("/api/v1/settings", json={"video_enabled": True}).status_code == 200
        source = say(client, "发个视频嘛。")
        until(lambda: poll in stub.paths())
        assert assistant_parts(client, source["id"]) == []
        pending = say(client, "再拍个视频吧。")

        def pending_video() -> dict | None:
            with database.read() as connection:
                row = (
                    connection.execute(
                        select(media_jobs.c.remote_id).where(
                            media_jobs.c.user_message_id == pending["id"]
                        )
                    )
                    .mappings()
                    .first()
                )
            return dict(row) if row is not None else None

        queued = until(pending_video)
        assert queued is not None and queued["remote_id"] is None
        assert assistant_parts(client, pending["id"]) == []
        assert client.patch("/api/v1/settings", json={"video_enabled": False}).status_code == 200
    stub.gates[poll].set()
    with stub.client(tmp_path, clock) as reopened:
        parts = until(
            lambda: (
                (result := assistant_parts(reopened, source["id"])) and len(result) == 2 and result
            )
        )
        assert [part["type"] for part in parts] == ["video", "text"]
        assert reopened.get(parts[0]["media"]["url"]).content == stub.video
        jobs = JobStore(database)
        until(lambda: jobs.next_media("video") is None)
        (error,) = assistant_parts(reopened, pending["id"])
        assert error["type"] == "error"
        assert error["error"]["code"] == "media_disabled"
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
                "video_enabled": True,
                "services": {
                    "video": {
                        "base_url": "https://workspace.cn-beijing.maas.aliyuncs.com/api/v1",
                        "model": "wan2.6-t2v",
                        "api_key": "test-dashscope-token",
                    }
                },
            },
        ).status_code
        == 200
    )
    source = say(client, "拍个视频好吗。")
    parts = until(
        lambda: (result := assistant_parts(client, source["id"])) and len(result) == 2 and result
    )
    assert [part["type"] for part in parts] == ["video", "text"]
    assert client.get(parts[0]["media"]["url"]).content == stub.video
    submit, poll, download = [r for r in stub.calls if not r.url.path.endswith("/chat/completions")]
    assert submit.url.path == "/api/v1/services/aigc/video-generation/video-synthesis"
    assert submit.headers["x-dashscope-async"] == "enable"
    request = json.loads(submit.content)
    assert request["model"] == "wan2.6-t2v"
    assert set(request["input"]) == {"prompt"}
    assert request["input"]["prompt"]
    assert poll.url.path == "/api/v1/tasks/wan-demo"
    assert (
        submit.headers["authorization"]
        == poll.headers["authorization"]
        == "Bearer test-dashscope-token"
    )
    assert download.url.host == "media.example.test"
    assert "authorization" not in download.headers


def test_voice_tool_failure_falls_back_to_text_with_a_warning(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "tts")
    assert client.patch("/api/v1/settings", json={"voice_enabled": True}).status_code == 200
    path = "/v1/audio/speech"
    gate = Event()
    stub.gates[path] = gate
    stub.failed_paths.add(path)
    stub.reply = lambda payload: (
        tool_reply(send_voice=None)
        if payload["messages"][-1]["role"] == "user"
        else "嗯，我听着呢。"
    )
    try:
        sent = say(client, "今天过得挺好。")
        until(lambda: path in stub.paths())
        assert assistant_parts(client, sent["id"]) == []
    finally:
        gate.set()
    result = until(
        lambda: (parts := assistant_parts(client, sent["id"])) and len(parts) == 2 and parts
    )
    assert result[0] == {"type": "text", "text": "嗯，我听着呢。"}
    assert result[1]["type"] == "error"
    assert result[1]["error"]["service"] == "tts"


def test_text_only_request_declines_all_media_tools(client: TestClient, stub: ProviderStub) -> None:
    configure(client, "llm", "tts", "image", "video")
    assert (
        client.patch(
            "/api/v1/settings", json={"voice_enabled": True, "video_enabled": True}
        ).status_code
        == 200
    )
    final_text = "好呀，我刚到家。"
    stub.reply = lambda payload: (
        tool_reply(send_voice=None, send_photo="家里的猫", send_video="猫追着尾巴跑")
        if payload["messages"][-1]["role"] == "user"
        else final_text
    )
    sent = say(client, "今天只用文字聊吧。")
    assert until(lambda: assistant_parts(client, sent["id"])) == [
        {"type": "text", "text": final_text}
    ]
    (followup,) = stub.chat_calls("tool_result")
    results = [
        json.loads(item["content"])["status"]
        for item in json.loads(followup.content)["messages"]
        if item["role"] == "tool"
    ]
    assert results == ["declined"] * 3
    assert {
        "/v1/audio/speech",
        "/v1/images/generations",
        "/v1/videos",
    }.isdisjoint(stub.paths())


def test_switches_closed_during_model_call_prevent_new_media_sends(
    client: TestClient, stub: ProviderStub
) -> None:
    configure(client, "llm", "tts", "video")
    assert (
        client.patch(
            "/api/v1/settings", json={"voice_enabled": True, "video_enabled": True}
        ).status_code
        == 200
    )
    path = "/v1/chat/completions"
    gate = Event()
    stub.gates[path] = gate
    stub.reply = lambda payload: (
        tool_reply(send_voice=None, send_video="窗边的雨")
        if payload["messages"][-1]["role"] == "user"
        else "外面还在下雨呢。"
    )
    try:
        source = say(client, "外面还在下雨吗？")
        initial = until(lambda: stub.chat_calls("chat"))[0]
        assert offered_tools(json.loads(initial.content)) == {"send_voice", "send_video"}
        assert (
            client.patch(
                "/api/v1/settings", json={"voice_enabled": False, "video_enabled": False}
            ).status_code
            == 200
        )
    finally:
        gate.set()
    assert until(lambda: assistant_parts(client, source["id"])) == [
        {"type": "text", "text": "外面还在下雨呢。"}
    ]
    assert "/v1/audio/speech" not in stub.paths()
    assert "/v1/videos" not in stub.paths()


def test_disabled_voice_publishes_pending_legacy_audio_only_reply_as_text(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    database = Database(tmp_path)
    database.initialize()
    SettingsStore(database).patch(
        SettingsPatch(
            services={
                "tts": ServiceConfigPatch(
                    base_url="https://model.example.test/v1",
                    model="test-tts",
                    api_key="private-tts-test",
                )
            }
        )
    )
    chat = ChatStore(database)
    source = chat.accept_send(
        chat.conversation_id(), uuid4(), "fingerprint", clock(), "Asia/Shanghai", "在吗？", None
    )
    jobs = JobStore(database)
    job = jobs.next_reply()
    assert job is not None
    text = "在呀，刚把水烧开。"
    jobs.finish_reply(
        job, now=clock(), parts=[], requests=[MediaRequest("audio", text, keep_transcript=True)]
    )

    with stub.client(tmp_path, clock) as client:
        assert until(lambda: assistant_parts(client, str(source.id))) == [
            {"type": "text", "text": text}
        ]
        assert jobs.next_media("audio") is None
        assert "/v1/audio/speech" not in stub.paths()


def test_pending_audio_uses_current_tts_model_and_voice_together(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    database = Database(tmp_path)
    database.initialize()
    with database.write() as conn:
        # Older databases also stored the original voice on the job.
        legacy = MetaData()
        conversations.to_metadata(legacy)
        message_table.to_metadata(legacy)
        old_jobs = media_jobs.to_metadata(legacy)
        old_jobs.append_column(Column("voice_id", Text))
        media_jobs.drop(conn)
        old_jobs.create(conn)
    chat = ChatStore(database)
    source = chat.accept_send(
        chat.conversation_id(), uuid4(), "fingerprint", clock(), "Asia/Shanghai", "你好", None
    )
    jobs = JobStore(database)
    job = jobs.next_reply()
    assert job is not None
    jobs.finish_reply(job, now=clock(), parts=[], requests=[MediaRequest("audio", "你好")])
    with database.write() as conn:
        conn.execute(old_jobs.update().values(voice_id="old-private-voice"))
    SettingsStore(database).patch(
        SettingsPatch.model_validate(
            {
                "voice_enabled": True,
                "voice_id": "current-voice",
                "services": {
                    "tts": {
                        "base_url": "https://model.example.test/v1",
                        "model": "current-tts",
                        "api_key": "private-tts-test",
                    }
                },
            }
        )
    )
    with stub.client(tmp_path, clock) as client:
        assert until(lambda: assistant_parts(client, str(source.id)))[0]["type"] == "audio"
    request = next(req for req in stub.calls if req.url.path.endswith("/audio/speech"))
    body = json.loads(request.content)
    assert (body["model"], body["voice"]) == ("current-tts", "current-voice")


def test_model_can_book_an_event_outside_the_recognized_phrases(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")

    stub.extract = lambda existing, turn: [
        {
            "action": "add",
            "target_id": None,
            "kind": "event",
            "fact": "2026-12-14有陶艺课。",
            "event_at": "2026-12-14T14:00:00+08:00",
            "follow_up_after": "2026-12-15T00:00:00+08:00",
        }
    ]
    stub.greet = lambda due, recent: {
        "should_greet": True,
        "resolved_event_ids": [due[0]["id"]],
        "greeting_text": "陶艺课学得怎么样呀？",
    }
    sent = say(client, "下周一去陶艺工坊上第一节课。")
    until(lambda: assistant_parts(client, sent["id"]))
    assert until(lambda: current_memories(client))[0]["fact"] == "2026-12-14有陶艺课。"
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
    (error,) = until(lambda: assistant_parts(client, broken["id"]))
    assert error["type"] == "error"
    assert error["error"]["service"] == "image"

    stub.image = original
    repaired = say(client, "再发张照片看看。")
    result = until(
        lambda: (parts := assistant_parts(client, repaired["id"])) and len(parts) == 2 and parts
    )
    assert [part["type"] for part in result] == ["image", "text"]
    assert client.get(result[0]["media"]["url"]).content == original
