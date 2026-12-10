"""Exercise the model, chat, memory, and visit boundaries with fake providers."""

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from itertools import repeat
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, Integer, MetaData, Table, Text, select

from tests.conftest import (
    MutableClock,
    ProviderStub,
    assistant_parts,
    chat_stage,
    configure,
    messages,
    prompt_block,
    say,
    short_image,
    until,
    visit,
)
from youjian.agent.graph import ConversationGraph, TurnInput, TurnOptions
from youjian.agent.memory import MemoryExtractor, MemoryOperation
from youjian.agent.prompts import (
    COMPANION_SYSTEM_PROMPT,
    MEMORY_EXTRACTOR_PROMPT,
    PROACTIVE_VISIT_PROMPT,
)
from youjian.agent.tools import MediaTools
from youjian.agent.visit import VisitEvaluator
from youjian.application.replies import TurnProcessor
from youjian.models import (
    ApiError,
    MediaContent,
    MemoryItem,
    ServiceConfig,
    Settings,
    SettingsPatch,
)
from youjian.providers.chat import (
    ChatLine,
    ChatMessage,
    ChatTurn,
    JsonSchemaFormat,
    ToolCall,
    ToolDefinition,
)
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore
from youjian.storage.memories import MemoryStore, apply_memory_operations
from youjian.storage.schema import memory_records, settings
from youjian.storage.settings import SettingsStore

_SENT_AT = datetime(2026, 12, 10, 6, 30, tzinfo=UTC)
_ZONE = ZoneInfo("Asia/Shanghai")


class ModelStub:
    """Return scripted completions and record the model's actual inputs."""

    def __init__(self, *turns: ChatTurn, text: str | Sequence[str] = "") -> None:
        self.turns = iter(turns)
        self.responses = repeat(text) if isinstance(text, str) else iter(text)
        self.calls: list[tuple[Sequence[ChatMessage], Sequence[ToolDefinition]]] = []
        self.formats: list[JsonSchemaFormat | None] = []

    async def complete(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatLine],
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> str:
        self.calls.append((messages, ()))
        self.formats.append(response_format)
        return next(self.responses)

    async def complete_turn(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition] = (),
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> ChatTurn:
        self.calls.append((messages, tools))
        self.formats.append(response_format)
        return next(self.turns)


@pytest.fixture
def turn() -> TurnInput:
    settings = Settings()
    return {
        "text": "发张照片看看。",
        "persona": settings.persona,
        "history": [],
        "memories": [],
        "local_now": _SENT_AT.astimezone(_ZONE),
        "timezone": _ZONE.key,
        "last_message_at": _SENT_AT - timedelta(minutes=3),
    }


def test_three_prompt_templates_match_the_handoff() -> None:
    document = Path(__file__).resolve().parents[2] / "docs" / "youjian_prompts_and_codex_handoff.md"
    section = (
        document.read_text(encoding="utf-8")
        .split("## 二、核心提示词模板", 1)[1]
        .split("## 三、模板变量", 1)[0]
    )
    templates = re.findall(r"```text\n(.*?)\n```", section, flags=re.DOTALL)
    assert templates == [COMPANION_SYSTEM_PROMPT, MEMORY_EXTRACTOR_PROMPT, PROACTIVE_VISIT_PROMPT]


def test_companion_context_caps_history_and_injects_memories_without_forcing_a_tool(
    turn: TurnInput,
) -> None:
    history: list[ChatLine] = [
        {"role": "user", "content": f"过往消息 {index}"} for index in range(25)
    ]
    turn["history"] = history
    turn["memories"] = [
        MemoryItem(id=uuid4(), kind="preference", fact="不吃香菜。", updated_at=_SENT_AT)
    ]
    stub = ModelStub(ChatTurn("我现在在外面，等我回来。"))
    options = TurnOptions(
        ServiceConfig(), MediaTools(frozenset({"image", "audio"}), frozenset({"video"}))
    )
    plan = asyncio.run(ConversationGraph(stub).run(turn, options))

    ((prompt, tools),) = stub.calls
    system = prompt[0]["content"]
    assert system is not None
    assert "14:30 (周四)" in system
    assert "3分钟前" in system
    assert "当前回复模式：文字或语音（二选一）" in system
    assert "把主动分享当作日常聊天的一部分" in system
    assert "如果语气和停顿能带来更多交流感" in system
    assert "不预告拍摄、发送或等待" in system
    assert "[preference] 不吃香菜。" in system
    assert "照片工具 send_photo 可用；视频工具未配置" in system
    assert "【已有有效记忆（JSON）】" not in system
    assert prompt[1:-1] == history[-19:]
    assert prompt[-1] == {"role": "user", "content": turn["text"]}
    assert [tool["function"]["name"] for tool in tools] == ["send_photo", "send_voice"]
    assert plan.reply == "我现在在外面，等我回来。"
    assert not plan.send_voice
    assert not plan.visuals
    assert not plan.errors


def test_model_tool_requests_are_validated_and_acknowledged_per_call(turn: TurnInput) -> None:
    turn["text"] = "今天下雨了。"
    photo = json.dumps({"prompt": "窗边雨滴", "framing": "scene"}, ensure_ascii=False)
    completion = ChatTurn(
        None,
        (
            ToolCall("malformed", "send_photo", '{"prompt":""}'),
            ToolCall("photo", "send_photo", photo),
            ToolCall("duplicate", "send_photo", photo),
            ToolCall("unavailable", "send_video", photo),
            ToolCall("voice-invalid", "send_voice", photo),
            ToolCall("voice", "send_voice", "{}"),
            ToolCall("voice-duplicate", "send_voice", "{}"),
        ),
    )
    stub = ModelStub(completion, ChatTurn("等我一下，给你看窗上的雨滴。"))
    options = TurnOptions(ServiceConfig(), MediaTools(frozenset({"image", "audio"})))
    plan = asyncio.run(ConversationGraph(stub).run(turn, options))

    original, final = stub.calls
    final_messages, final_tools = final
    tool_count = len(completion.tool_calls)
    assert final_tools == ()
    assert list(final_messages[: -(tool_count + 1)]) == list(original[0])
    assert final_messages[-(tool_count + 1)] == completion.as_message()
    assert [item["tool_call_id"] for item in final_messages[-tool_count:]] == [
        "malformed",
        "photo",
        "duplicate",
        "unavailable",
        "voice-invalid",
        "voice",
        "voice-duplicate",
    ]
    assert [json.loads(item["content"])["status"] for item in final_messages[-tool_count:]] == [
        "invalid",
        "queued",
        "duplicate",
        "unavailable",
        "invalid",
        "queued",
        "duplicate",
    ]
    assert [(item.kind, item.prompt) for item in plan.visuals] == [("image", "窗边雨滴")]
    assert plan.reply == "给你看窗上的雨滴。"
    assert plan.send_voice
    assert not plan.errors


def test_explicit_missing_video_request_keeps_the_chat_reply(turn: TurnInput) -> None:
    turn["text"] = "我想看看你的视频。"
    stub = ModelStub(ChatTurn("我这会儿可以和你聊。"))
    options = TurnOptions(ServiceConfig(), MediaTools(frozenset(), frozenset({"image", "video"})))
    plan = asyncio.run(ConversationGraph(stub).run(turn, options))

    assert list(stub.calls[0][1]) == []
    assert "照片工具未配置；视频工具未配置" in stub.calls[0][0][0]["content"]
    assert plan.reply == "我这会儿可以和你聊。"
    assert not plan.visuals
    assert [(error.code, error.service) for error in plan.errors] == [
        ("service_not_configured", "video")
    ]


def test_tool_follow_up_failure_preserves_the_accepted_media_without_a_preview(
    turn: TurnInput,
) -> None:
    call = ToolCall("photo", "send_photo", '{"prompt":"早晨的窗台","framing":"scene"}')
    stub = ModelStub(ChatTurn("等等，我拍一下。", (call,)), ChatTurn(None, (call,)))
    options = TurnOptions(ServiceConfig(), MediaTools(frozenset({"image"})))
    plan = asyncio.run(ConversationGraph(stub).run(turn, options))

    assert plan.reply is None
    assert [(visual.kind, visual.prompt) for visual in plan.visuals] == [("image", "早晨的窗台")]
    assert [(error.code, error.service) for error in plan.errors] == [("provider_failed", "llm")]


_SELFIE_ASK = "这会你在干嘛呢？我想看看你"
_SELFIE_PREVIEW = "刚拍了张现在的样子，等下就能看到啦，现在正对着画板改稿子呢。"


@pytest.mark.parametrize("voice", [False, True])
@pytest.mark.parametrize(
    "reply,expected_bubbles",
    [
        (_SELFIE_PREVIEW, ("现在正对着画板改稿子呢。",)),
        (
            json.dumps(
                {
                    "bubbles": [
                        "刚拍了张现在的样子。",
                        "等下就能看到啦，现在正对着画板改稿子呢。",
                        "你呢？",
                    ],
                    "media_action": None,
                    "emotion_tag": "happy",
                },
                ensure_ascii=False,
            ),
            ("现在正对着画板改稿子呢。", "你呢？"),
        ),
    ],
)
def test_selfie_and_caption_use_the_same_copy_for_text_and_voice(
    turn: TurnInput, voice: bool, reply: str, expected_bubbles: tuple[str, ...]
) -> None:
    turn["text"] = _SELFIE_ASK
    photo = ToolCall("photo", "send_photo", '{"prompt":"在画板前改稿","framing":"selfie"}')
    calls = (photo, ToolCall("voice", "send_voice", "{}")) if voice else (photo,)
    stub = ModelStub(ChatTurn(None, calls), ChatTurn(reply))
    plan = asyncio.run(
        ConversationGraph(stub).run(
            turn, TurnOptions(ServiceConfig(), MediaTools(frozenset({"image", "audio"})))
        )
    )
    assert plan.bubbles == expected_bubbles
    assert plan.reply == "".join(expected_bubbles)
    assert plan.emotion_tag == ("happy" if len(expected_bubbles) == 2 else "neutral")
    assert plan.send_voice is voice
    assert [(v.kind, v.framing, v.prompt) for v in plan.visuals] == [
        ("image", "selfie", "在画板前改稿")
    ]
    assert len(stub.calls) == 2


@pytest.mark.parametrize(
    "call,expected_visuals",
    [
        (None, []),
        (ToolCall("bad", "send_photo", '{"prompt":""}'), []),
        (
            ToolCall("board", "send_photo", '{"prompt":"空画板","framing":"scene"}'),
            [("image", "scene", "空画板")],
        ),
    ],
)
def test_selfie_invitation_queues_only_the_models_validated_tool_arguments(
    turn: TurnInput, call: ToolCall | None, expected_visuals: list[tuple[str, str, str]]
) -> None:
    turn["text"] = _SELFIE_ASK
    turns = (
        (ChatTurn(None, (call,)), ChatTurn(_SELFIE_PREVIEW))
        if call
        else (ChatTurn(_SELFIE_PREVIEW),)
    )
    stub = ModelStub(*turns)
    plan = asyncio.run(
        ConversationGraph(stub).run(
            turn, TurnOptions(ServiceConfig(), MediaTools(frozenset({"image"})))
        )
    )
    assert plan.reply == "现在正对着画板改稿子呢。"
    assert [(v.kind, v.framing, v.prompt) for v in plan.visuals] == expected_visuals
    assert len(stub.calls) == len(turns)


@pytest.mark.parametrize(
    "text,media,expected_errors",
    [
        (_SELFIE_ASK, MediaTools(frozenset(), frozenset({"image"})), ["image"]),
        (_SELFIE_ASK, MediaTools(frozenset()), []),
        (_SELFIE_ASK + "，但别发照片。", MediaTools(frozenset({"image"})), []),
        (_SELFIE_ASK + "，今天只用文字。", MediaTools(frozenset({"image"})), []),
    ],
)
def test_unavailable_or_declined_photo_never_claims_delivery(
    turn: TurnInput, text: str, media: MediaTools, expected_errors: list[str]
) -> None:
    turn["text"] = text
    call = ToolCall("photo", "send_photo", '{"prompt":"在画板前","framing":"selfie"}')
    stub = ModelStub(ChatTurn(None, (call,)), ChatTurn(_SELFIE_PREVIEW))
    plan = asyncio.run(ConversationGraph(stub).run(turn, TurnOptions(ServiceConfig(), media)))
    assert plan.reply == "现在正对着画板改稿子呢。"
    assert not plan.visuals
    assert [error.service for error in plan.errors] == expected_errors


@pytest.mark.parametrize(
    "text,reply,expected",
    [
        ("我想看看你做的菜。", "等下给你发张照片。刚关火呢。", "刚关火呢。"),
        ("今天在忙什么？", _SELFIE_PREVIEW, "现在正对着画板改稿子呢。"),
        ("最近在忙什么？", "我马上给你发张照片。", "我在呢。"),
        ("刚做完晚饭。", "发张照片吧，我想看看！", "发张照片吧，我想看看！"),
        ("我想看看你写的小说。", "等一下，我去拿书。", "等一下，我去拿书。"),
        ("你见过日出吗？", "等下就能看到太阳了。", "等下就能看到太阳了。"),
        ("拍照有什么趣事？", "刚拍了张照片，猫一直在抢镜。", "刚拍了张照片，猫一直在抢镜。"),
        (
            "最近有什么趣事？",
            "昨天刚拍了张照片，猫一直在抢镜。",
            "昨天刚拍了张照片，猫一直在抢镜。",
        ),
    ],
)
def test_ordinary_chat_only_suppresses_an_explicit_delivery_announcement(
    turn: TurnInput, text: str, reply: str, expected: str
) -> None:
    turn["text"] = text
    stub = ModelStub(ChatTurn(reply))
    plan = asyncio.run(
        ConversationGraph(stub).run(
            turn, TurnOptions(ServiceConfig(), MediaTools(frozenset({"image"})))
        )
    )
    assert plan.reply == expected
    assert not plan.visuals


@pytest.mark.parametrize("kind, tool", [("image", "send_photo"), ("video", "send_video")])
@pytest.mark.parametrize("framing", ["selfie", "scene"])
def test_planner_preserves_shot_choice_and_only_captures_portrait_for_selfie_photos(
    tmp_path: Path, kind: str, tool: str, framing: str
) -> None:
    db = Database(tmp_path)
    db.initialize()
    chat = ChatStore(db)
    request_text = "拍个自拍给我吧。" if framing == "selfie" else "窗边的猫醒了吗？"
    source = chat.accept_send(
        chat.conversation_id(),
        uuid4(),
        "fingerprint",
        _SENT_AT,
        "Asia/Shanghai",
        request_text,
        None,
    )
    settings = SettingsStore(db)
    settings.patch(
        SettingsPatch.model_validate(
            {
                "video_enabled": True,
                "services": {
                    kind: {"base_url": "https://example.test", "model": "test", "api_key": "test"}
                },
            }
        )
    )
    call = ToolCall("1", tool, json.dumps({"prompt": "窗边的猫", "framing": framing}))
    graph = ConversationGraph(ModelStub(ChatTurn(None, (call,)), ChatTurn("它刚醒。")))
    jobs = JobStore(db)
    portrait = MediaContent(short_image(), "image/png")
    get_portrait = Mock(return_value=portrait)
    processor = TurnProcessor(
        jobs, MemoryStore(db), settings, graph, lambda: _SENT_AT, Mock(), Mock(), get_portrait
    )
    asyncio.run(processor.drain())
    pending = jobs.next_media(kind)
    assert pending is not None and pending.framing == framing
    if kind == "image" and framing == "selfie":
        get_portrait.assert_called_once_with()
        assert jobs.get_turn_portrait(source.id) == portrait
        assert "同一张脸" in pending.prompt
    else:
        get_portrait.assert_not_called()
        assert jobs.get_turn_portrait(source.id) is None
        assert "参考头像" not in pending.prompt
        assert ("前置镜头" if framing == "selfie" else "画面中没有人物") in pending.prompt


def test_structured_extraction_reschedules_the_same_event_to_friday(tmp_path: Path) -> None:
    database = Database(tmp_path)
    database.initialize()
    store = MemoryStore(database)
    first = MemoryOperation(
        action="add",
        kind="event",
        fact="下周三下午面试。",
        event_at=datetime(2026, 12, 16, 14, tzinfo=_ZONE),
        follow_up_after=datetime(2026, 12, 16, 19, tzinfo=_ZONE),
    )
    with database.write() as connection:
        apply_memory_operations(connection, [first], _SENT_AT)
    (scheduled,) = store.current()
    operation = {
        "action": "update",
        "target_id": str(scheduled.id),
        "kind": "event",
        "fact": "周五下午面试。",
        "event_at": "2026-12-18T14:00:00",
        "follow_up_after": "2026-12-18T19:00:00+08:00",
    }
    body = json.dumps({"operations": [operation]})
    stub = ModelStub(text=body)
    script = [{"role": "user", "content": "改到周五了。"}]
    operations = asyncio.run(
        MemoryExtractor(stub).extract(ServiceConfig(), [scheduled], script, _SENT_AT, _ZONE.key)
    )
    with database.write() as connection:
        apply_memory_operations(connection, operations, _SENT_AT + timedelta(minutes=1))

    (moved,) = store.current()
    system = stub.calls[0][0][0]["content"]
    assert "2026-12-10 14:30 (周四)" in system
    assert prompt_block(system, "【最新对话】") == script
    assert prompt_block(system, "【已有有效记忆（JSON）】")[0]["id"] == str(scheduled.id)
    assert moved.id == scheduled.id
    assert moved.fact == "周五下午面试。"
    assert moved.event_at == datetime(2026, 12, 18, 14, tzinfo=_ZONE)
    assert moved.status == "pending"
    assert store.due(scheduled.follow_up_after) == []
    boundary = datetime(2026, 12, 18, 19, tzinfo=_ZONE)
    assert store.due(boundary - timedelta(microseconds=1)) == []
    assert store.due(boundary) == [moved]


@pytest.mark.parametrize(
    "body",
    [
        '解析说明 {"operations":[{"fact":"private text"}',
        '```json\n{"operations": []}\n```',
        '{"operations": [], "unexpected": "private text"}',
    ],
)
def test_invalid_extraction_is_skipped_without_logging_user_text(
    caplog: pytest.LogCaptureFixture, body: str
) -> None:
    stub = ModelStub(text=body)
    script = [{"role": "user", "content": "private text"}]
    with caplog.at_level(logging.WARNING):
        result = asyncio.run(
            MemoryExtractor(stub).extract(ServiceConfig(), [], script, _SENT_AT, _ZONE.key)
        )
    assert result == []
    assert "memory.extraction.invalid_response" in caplog.text
    assert "private text" not in caplog.text


def test_memory_extraction_retries_one_transient_provider_failure() -> None:
    model = AsyncMock()
    model.complete.side_effect = [
        ApiError(502, "provider_failed", "暂时无法连接", "llm"),
        '{"operations":[{"action":"add","kind":"preference","fact":"不吃香菜。",'
        '"target_id":null,"event_at":null,"follow_up_after":null}]}',
    ]
    operations = asyncio.run(
        MemoryExtractor(model).extract(
            ServiceConfig(), [], [{"role": "user", "content": "我不吃香菜。"}], _SENT_AT, _ZONE.key
        )
    )
    assert [op.fact for op in operations] == ["不吃香菜。"]
    assert model.complete.await_count == 2
    first, second = model.complete.await_args_list
    assert first.kwargs["response_format"] == second.kwargs["response_format"]


def test_memory_discards_invalid_operations_and_keeps_valid_siblings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    valid = {
        "action": "add",
        "kind": "preference",
        "fact": "不吃香菜。",
        "target_id": None,
        "event_at": None,
        "follow_up_after": None,
    }
    stub = ModelStub(
        text=json.dumps(
            {
                "operations": [
                    {key: value for key, value in valid.items() if key != "target_id"},
                    valid | {"extra": "private provider value"},
                    valid | {"fact": "  "},
                    valid | {"action": "update", "target_id": str(uuid4())},
                    valid,
                ]
            }
        )
    )
    with caplog.at_level(logging.WARNING):
        operations = asyncio.run(
            MemoryExtractor(stub).extract(ServiceConfig(), [], [], _SENT_AT, _ZONE.key)
        )
    assert [op.fact for op in operations] == ["不吃香菜。"]
    assert "rejected_count=4" in caplog.text
    assert "private provider value" not in caplog.text


class SlowExtractionStub(ProviderStub):
    def __init__(self) -> None:
        super().__init__()
        self.release = Event()
        self.attempts: list[str] = []

    async def request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            payload = json.loads(request.content)
            if chat_stage(payload) == "memory":
                system = payload["messages"][0]["content"]
                self.attempts.append(prompt_block(system, "【最新对话】")[0]["content"])
                while not self.release.is_set():
                    await asyncio.sleep(0.01)
        return await super().request(request)


def test_slow_extraction_leaves_replies_available_and_recovers_queued_corrections_after_restart(
    tmp_path: Path, clock: MutableClock
) -> None:
    stub = SlowExtractionStub()
    first_fact = "现在住在北京。"
    corrected_fact = "现在住在上海。"
    saved_ids: list[str] = []

    def extract(existing: list[dict], turn: list[dict]) -> list[dict]:
        if turn[0]["content"] == "我住北京。":
            assert existing == []
            return [
                {
                    "action": "add",
                    "kind": "fact",
                    "fact": first_fact,
                    "target_id": None,
                    "event_at": None,
                    "follow_up_after": None,
                }
            ]
        (previous,) = existing
        assert previous["fact"] == first_fact
        saved_ids.append(previous["id"])
        return [
            {
                "action": "update",
                "target_id": previous["id"],
                "kind": "fact",
                "fact": corrected_fact,
                "event_at": None,
                "follow_up_after": None,
            }
        ]

    stub.extract = extract
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        beijing = say(client, "我住北京。")
        until(lambda: stub.attempts)
        assert assistant_parts(client, beijing["id"])
        shanghai = say(client, "我搬到上海了。")
        until(lambda: assistant_parts(client, shanghai["id"]))
        assert stub.attempts == ["我住北京。"]
        assert client.get("/api/v1/memories").json()["items"] == []

    stub.release.set()
    with stub.client(tmp_path, clock) as client:
        saved = until(lambda: _matching_memories(client, corrected_fact))
        assert len(saved) == 1
        assert saved[0]["id"] == saved_ids[0]
        assert stub.attempts == ["我住北京。", "我住北京。", "我搬到上海了。"]
        assert len([m for m in messages(client) if m["role"] == "assistant"]) == 2


def _matching_memories(client: TestClient, fact: str) -> list[dict]:
    items = client.get("/api/v1/memories").json()["items"]
    return items if any(item["fact"] == fact for item in items) else []


def test_visit_stays_silent_after_the_user_has_shared_the_result(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm", "tts")
    assert client.patch("/api/v1/settings", json={"voice_enabled": True}).status_code == 200
    stub.send_visit_voice = True
    fact = "周四下午面试。"

    def extract(existing: list[dict], turn: list[dict]) -> list[dict]:
        if turn[0]["content"] != fact:
            return []
        return [
            {
                "action": "add",
                "target_id": None,
                "kind": "event",
                "fact": fact,
                "event_at": "2026-12-10T15:00:00+08:00",
                "follow_up_after": "2026-12-10T18:00:00+08:00",
            }
        ]

    observed: list[list[dict]] = []

    def evaluate(due: list[dict], recent: list[dict]) -> dict:
        observed.append(recent)
        return {
            "should_greet": False,
            "resolved_event_ids": [due[0]["id"]],
            "greeting_text": None,
        }

    stub.extract = extract
    stub.greet = evaluate
    for text in (fact, "在路上。", "到家啦。", "我已经面完了，感觉挺好的。"):
        user = say(client, text)
        until(lambda: assistant_parts(client, user["id"]))
    pending = until(lambda: _matching_memories(client, fact))[0]
    key = str(uuid4())
    clock.current = datetime(2026, 12, 10, 10, tzinfo=UTC)
    before = messages(client)

    first = visit(client, key=key)

    assert first["greeting_message_id"] is None
    assert visit(client, key=key) == first
    assert visit(client)["greeting_message_id"] is None
    assert len(observed) == 1
    assert len(stub.chat_calls("visit_tool_result")) == 1
    assert "/v1/audio/speech" not in stub.paths()
    assert len(observed[0]) == 6
    assert [line["content"] for line in observed[0] if line["role"] == "user"] == [
        "在路上。",
        "到家啦。",
        "我已经面完了，感觉挺好的。",
    ]
    assert messages(client) == before
    (resolved,) = _matching_memories(client, fact)
    assert resolved["id"] == pending["id"]
    assert resolved["status"] == "followed_up"


@pytest.mark.parametrize("include_known", [False, True], ids=["unknown-id", "mixed-ids"])
def test_visit_stays_silent_if_the_model_greets_for_an_unknown_event(
    caplog: pytest.LogCaptureFixture,
    include_known: bool,
) -> None:
    due = MemoryItem(
        id=uuid4(),
        kind="event",
        fact="这周有面试。",
        updated_at=_SENT_AT,
        event_at=_SENT_AT - timedelta(hours=3),
        follow_up_after=_SENT_AT - timedelta(hours=1),
        status="pending",
    )
    unknown_id = str(uuid4())
    proposed = {
        "should_greet": True,
        "resolved_event_ids": [str(due.id), unknown_id] if include_known else [unknown_id],
        "greeting_text": "今天那场面试怎么样呀？",
    }
    retry = {"resolved_event_ids": [unknown_id]}
    stub = ModelStub(ChatTurn(json.dumps(proposed)), text=json.dumps(retry))
    with caplog.at_level(logging.WARNING):
        decision = asyncio.run(VisitEvaluator(stub).evaluate(Settings(), [due], [], _SENT_AT))

    assert decision is None
    assert len(stub.calls) == 2
    assert "visit.evaluation.unresolved_event" in caplog.text


@pytest.mark.parametrize("initial_ids", [{}, {"resolved_event_ids": ["面试"]}])
def test_visit_can_repair_an_omitted_or_malformed_id(initial_ids: dict) -> None:
    due = MemoryItem(id=uuid4(), kind="event", fact="下午面试。", updated_at=_SENT_AT)
    other = MemoryItem(id=uuid4(), kind="event", fact="晚上演出。", updated_at=_SENT_AT)
    original = {
        "should_greet": True,
        "greeting_text": "下午那场面试聊得怎么样？",
        **initial_ids,
    }
    repair = {"resolved_event_ids": [str(due.id)]}
    stub = ModelStub(ChatTurn(json.dumps(original)), text=json.dumps(repair))

    plan = asyncio.run(VisitEvaluator(stub).evaluate(Settings(), [other, due], [], _SENT_AT))

    assert plan is not None
    assert plan.decision.greeting_text == original["greeting_text"]
    assert plan.decision.resolved_event_ids == (due.id,)
    assert len(stub.calls) == 2
    assert [item["json_schema"]["name"] for item in stub.formats if item is not None] == [
        "visit_decision",
        "visit_event_repair",
    ]
    for request_messages, _ in stub.calls:
        assert request_messages[-1]["role"] == "user"
        assert str(due.id) in request_messages[-1]["content"]
        assert str(other.id) in request_messages[-1]["content"]
    assert "逐字复制" in stub.calls[0][0][-1]["content"]
    assert "resolved_event_ids 必须包含问候正文对应事件的完整 id" in stub.calls[0][0][-1]["content"]


def test_quiet_visit_uses_only_known_resolved_ids_and_never_retries() -> None:
    due = MemoryItem(id=uuid4(), kind="event", fact="下午面试。", updated_at=_SENT_AT)
    original = {
        "should_greet": False,
        "resolved_event_ids": [str(due.id), str(uuid4())],
        "greeting_text": None,
    }
    stub = ModelStub(ChatTurn(json.dumps(original)))

    plan = asyncio.run(VisitEvaluator(stub).evaluate(Settings(), [due], [], _SENT_AT))

    assert plan is not None
    assert not plan.decision.should_greet
    assert plan.decision.resolved_event_ids == (due.id,)
    assert plan.decision.greeting_text is None
    assert len(stub.calls) == 1


@pytest.mark.parametrize("greeting", [{}, {"greeting_text": ""}, {"greeting_text": " \t "}])
def test_malformed_quiet_decision_is_rejected_without_resolving_events(greeting: dict) -> None:
    due = MemoryItem(id=uuid4(), kind="event", fact="下午面试。", updated_at=_SENT_AT)
    original = {"should_greet": False, "resolved_event_ids": [str(due.id)], **greeting}
    stub = ModelStub(ChatTurn(json.dumps(original)))

    with pytest.raises(ApiError) as result:
        asyncio.run(VisitEvaluator(stub).evaluate(Settings(), [due], [], _SENT_AT))

    assert result.value.detail.code == "provider_invalid_response"
    assert len(stub.calls) == 1


def test_visit_at_follow_up_time_publishes_repaired_greeting_once(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    fact = "今天下午面试。"
    greeting_text = "下午那场面试聊得怎么样？"
    stub.extract = lambda existing, turn: [
        {
            "action": "add",
            "target_id": None,
            "kind": "event",
            "fact": fact,
            "event_at": "2026-12-10T15:00:00+08:00",
            "follow_up_after": "2026-12-10T18:00:00+08:00",
        }
    ]
    stub.greet = lambda due, recent: {
        "should_greet": True,
        "greeting_text": greeting_text,
        "resolved_event_ids": [],
    }
    say(client, fact)
    event = until(lambda: _matching_memories(client, fact))[0]
    repairs: list[dict] = []

    def repair(payload: dict) -> str:
        repairs.append(payload)
        return json.dumps({"resolved_event_ids": [event["id"]]})

    stub.reply = repair
    clock.current = datetime(2026, 12, 10, 10, tzinfo=UTC)
    key = str(uuid4())

    first = visit(client, key=key)

    assert first["greeting_message_id"] == messages(client)[-1]["id"]
    assert messages(client)[-1]["parts"] == [{"type": "text", "text": greeting_text}]
    assert _matching_memories(client, fact)[0]["status"] == "followed_up"
    assert visit(client, key=key) == first
    assert visit(client)["greeting_message_id"] is None
    assert len(repairs) == 1
    repair_request = repairs[0]["messages"][-1]["content"]
    assert greeting_text in repair_request
    assert event["id"] in repair_request
    request = json.loads(stub.chat_calls("visit")[0].content)["messages"][-1]["content"]
    assert '"event_at":"2026-12-10T15:00:00+08:00"' in request
    assert '"fact":"今天下午面试。"' in request
    assert "以 event_at 的绝对日期时间为准" in request
    assert "到期事件的发生时间都已经过去，只问事后的过程、感受或结果" in request


def test_legacy_event_migration_preserves_identity_time_zone_and_cancellation(
    tmp_path: Path,
) -> None:
    pending, cancelled = str(uuid4()), str(uuid4())
    database = Database(tmp_path)
    old = MetaData()
    settings.to_metadata(old)
    events = Table(
        "events",
        old,
        Column("id", Text, primary_key=True),
        Column("title", Text),
        Column("event_day", Text),
        Column("updated_at", Text),
        Column("cancelled", Integer),
        Column("greeted", Integer),
    )
    with database.write() as connection:
        old.create_all(connection)
        connection.execute(
            settings.insert().values(
                singleton=1, document=json.dumps({"timezone": "America/New_York"})
            )
        )
        connection.execute(
            events.insert(),
            [
                dict(
                    id=key,
                    title=title,
                    event_day="2026-12-11",
                    updated_at=_SENT_AT.isoformat(),
                    cancelled=canceled,
                    greeted=0,
                )
                for key, title, canceled in ((pending, "考试", 0), (cancelled, "面试", 1))
            ],
        )

    database.initialize()
    database.initialize()
    store = MemoryStore(database)
    (event,) = store.current()
    boundary = datetime(2026, 12, 12, 5, tzinfo=UTC)
    assert str(event.id) == pending
    assert event.follow_up_after == boundary
    assert store.due(boundary - timedelta(seconds=1)) == []
    assert store.due(boundary) == [event]
    with database.read() as connection:
        invalidated = connection.scalar(
            select(memory_records.c.invalidated_at).where(memory_records.c.id == cancelled)
        )
    assert invalidated is not None
