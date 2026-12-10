"""Controlled clock and real file fixtures for the HTTP boundary tests."""

import asyncio
import base64
import io
import json
import time
import wave
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import TypeVar
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from youjian.main import create_app

TEST_SERVICES = ("llm", "stt", "tts", "image", "video")
FIXTURE_DIR = Path(__file__).with_name("fixtures")
ASSET_DIR = Path(__file__).parents[1] / "src" / "youjian" / "assets"


def short_image(color: tuple[int, int, int] = (30, 140, 195)) -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", (6, 6), color).save(stream, format="PNG")
    return stream.getvalue()


def wav_bytes(frames: int = 44_000) -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16_000)
        audio.writeframes(b"\x00\x00" * frames)
    return stream.getvalue()


@dataclass
class MutableClock:
    current: datetime

    def __call__(self) -> datetime:
        return self.current


def prompt_block(system: str, heading: str) -> list[dict]:
    return json.loads(system.split(heading + "\n", 1)[1].splitlines()[0])


def chat_stage(payload: dict) -> str:
    system = payload["messages"][0]["content"]
    if "【已有有效记忆（JSON）】" in system:
        return "memory"
    if "【已到跟进时间的事件】" in system:
        return "visit_tool_result" if payload["messages"][-1]["role"] == "tool" else "visit"
    if payload["messages"][-1]["role"] == "tool":
        return "tool_result"
    return "chat"


def offered_tools(payload: dict) -> set[str]:
    return {tool["function"]["name"] for tool in payload.get("tools", [])}


def tool_reply(**prompts: str | dict[str, str] | None) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "test-call-" + name,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(
                        {"prompt": prompt, "framing": "scene"}
                        if isinstance(prompt, str)
                        else prompt or {},
                        ensure_ascii=False,
                    ),
                },
            }
            for name, prompt in prompts.items()
        ],
    }


class ProviderStub:
    """Capture actual HTTP wire shapes without connecting to a paid provider."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.failed_paths: set[str] = set()
        self.reply: Callable[[dict], str | dict] | None = None
        self.extract: Callable[[list[dict], list[dict]], list[dict]] = lambda existing, turn: []
        self.greet: Callable[[list[dict], list[dict]], dict] = lambda due, recent: {
            "should_greet": True,
            "resolved_event_ids": [due[0]["id"]],
            "greeting_text": "那场面试聊得怎么样呀？",
        }
        self.send_visit_voice = False
        self.gates: dict[str, Event] = {}
        self.image = short_image()
        self.audio = (ASSET_DIR / "service-check.wav").read_bytes()
        self.video = (FIXTURE_DIR / "clip.mp4").read_bytes()

    async def request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(request)
        gate = self.gates.get(path)
        if gate is not None:
            while not gate.is_set():
                await asyncio.sleep(0.01)
        if path in self.failed_paths:
            return httpx.Response(500, json={"message": "provider-private-debug-token"})
        if path.endswith("/chat/completions"):
            payload = json.loads(request.content)
            stage = chat_stage(payload)
            system = payload["messages"][0]["content"]
            last = payload["messages"][-1]
            if stage == "memory":
                changes = self.extract(
                    prompt_block(system, "【已有有效记忆（JSON）】"),
                    prompt_block(system, "【最新对话】"),
                )
                result = json.dumps({"operations": changes}, ensure_ascii=False)
            elif (
                stage == "visit"
                and self.send_visit_voice
                and "send_voice" in offered_tools(payload)
            ):
                result = tool_reply(send_voice=None)
            elif stage in {"visit", "visit_tool_result"}:
                result = json.dumps(
                    self.greet(
                        prompt_block(system, "【已到跟进时间的事件】"),
                        prompt_block(system, "【最近 6 条对话】"),
                    ),
                    ensure_ascii=False,
                )
            elif self.reply:
                result = self.reply(payload)
            else:
                result = "嗯，我听着呢。"
                if stage == "chat":
                    offered = offered_tools(payload)
                    for word, name in (("照片", "send_photo"), ("视频", "send_video")):
                        if name in offered and word in last["content"]:
                            result = tool_reply(**{name: last["content"]})
                            break
            message = (
                result if isinstance(result, dict) else {"role": "assistant", "content": result}
            )
            return httpx.Response(
                200,
                json={
                    "id": "chat-test",
                    "created": 0,
                    "object": "chat.completion",
                    "model": "test-llm",
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                        }
                    ],
                },
            )
        if path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "我还是喜欢吃香菜。"})
        if path.endswith("/audio/speech"):
            return httpx.Response(200, content=self.audio, headers={"Content-Type": "audio/wav"})
        if path.endswith(("/images/generations", "/images/edits")):
            return httpx.Response(
                200, json={"data": [{"b64_json": base64.b64encode(self.image).decode("ascii")}]}
            )
        if path.endswith("/videos"):
            return httpx.Response(200, json={"id": "vid-demo", "status": "queued"})
        if path.endswith("/videos/vid-demo"):
            return httpx.Response(200, json={"id": "vid-demo", "status": "completed"})
        if path.endswith("/videos/vid-demo/content") or path == "/signed/clip.mp4":
            return httpx.Response(200, content=self.video, headers={"Content-Type": "video/mp4"})
        if path.endswith("/video-synthesis"):
            return httpx.Response(
                200, json={"output": {"task_id": "wan-demo", "task_status": "PENDING"}}
            )
        if path.endswith("/tasks/wan-demo"):
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "video_url": "https://media.example.test/signed/clip.mp4?temporary=link",
                    }
                },
            )
        raise AssertionError(f"Unexpected provider call {request.method} {path}")

    def client(self, parent: Path, clock: MutableClock) -> TestClient:
        return TestClient(
            create_app(parent, clock=clock, provider_transport=httpx.MockTransport(self.request))
        )

    def chat_calls(self, stage: str) -> list[httpx.Request]:
        return [
            request
            for request in self.calls
            if request.url.path.endswith("/chat/completions")
            and chat_stage(json.loads(request.content)) == stage
        ]

    def paths(self) -> list[str]:
        return [call.url.path for call in self.calls]


@pytest.fixture
def clock() -> MutableClock:
    return MutableClock(datetime(2026, 12, 10, 6, 30, tzinfo=UTC))


@pytest.fixture
def stub() -> ProviderStub:
    return ProviderStub()


@pytest.fixture
def client(tmp_path: Path, clock: MutableClock, stub: ProviderStub) -> Iterator[TestClient]:
    with stub.client(tmp_path, clock) as running:
        yield running


def configure(client: TestClient, *services: str) -> None:
    payload = {
        "services": {
            name: {
                "base_url": "https://model.example.test/v1",
                "model": f"test-{name}",
                "api_key": f"private-{name}-test",
            }
            for name in services
        }
    }
    assert client.patch("/api/v1/settings", json=payload).status_code == 200


def conversation(client: TestClient) -> str:
    return client.get("/api/v1/conversations").json()["items"][0]["id"]


def chat_path(client: TestClient) -> str:
    return f"/api/v1/conversations/{conversation(client)}"


def idem(key: str | None = None) -> dict[str, str]:
    return {"Idempotency-Key": key or str(uuid4())}


def say(client: TestClient, text: str, *, key: str | None = None) -> dict:
    response = client.post(f"{chat_path(client)}/messages", headers=idem(key), json={"text": text})
    assert response.status_code == 201, response.text
    assert response.headers["Location"].endswith(response.json()["id"])
    return response.json()


def visit(client: TestClient, *, key: str | None = None) -> dict:
    response = client.post(f"{chat_path(client)}/visits", headers=idem(key))
    assert response.status_code == 201, response.text
    assert response.headers["Location"].endswith(response.json()["id"])
    return response.json()


def messages(client: TestClient) -> list[dict]:
    return client.get(f"{chat_path(client)}/messages", params={"limit": 100}).json()["items"]


T = TypeVar("T")


def until(action: Callable[[], T], *, timeout: float = 4) -> T:
    end = time.monotonic() + timeout
    result = action()
    while not result and time.monotonic() < end:
        time.sleep(0.015)
        result = action()
    assert result, "expected asynchronous work to finish before the deadline"
    return result


def assistant_parts(client: TestClient, source: str) -> list[dict]:
    return [
        part
        for message in messages(client)
        if message["reply_to_message_id"] == source
        for part in message["parts"]
    ]
