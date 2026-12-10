"""Exercise strict model output through both adapters' real SDK serialization."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from tests.conftest import tool_reply
from youjian.agent.memory import MemoryExtractor
from youjian.agent.visit import VisitEvaluator
from youjian.models import MemoryItem, ServiceConfig, Settings
from youjian.providers.factory import ProviderFactory
from youjian.providers.transport import ProviderHTTP

_ENDPOINTS = ("https://gateway.example.test/v1", "https://ark.cn-beijing.volces.com/api/v3")
_NOW = datetime(2026, 12, 10, tzinfo=UTC)


def _completion(content: str | dict, finish_reason: str = "stop") -> httpx.Response:
    message = {"role": "assistant", "content": content} if isinstance(content, str) else content
    return httpx.Response(
        200, json={"choices": [{"message": message, "finish_reason": finish_reason}]}
    )


def _schema(request: dict, name: str, fields: set[str]) -> dict:
    response_format = request["response_format"]
    assert response_format["type"] == "json_schema"
    spec = response_format["json_schema"]
    assert spec["name"] == name
    assert spec["strict"] is True
    schema = spec["schema"]
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"]) == fields
    return schema


@pytest.mark.parametrize("base_url", _ENDPOINTS, ids=["compatible", "ark"])
def test_memory_retry_sends_strict_nested_schema_and_leaves_plain_text_calls_unconstrained(
    base_url: str,
) -> None:
    requests: list[dict] = []
    entry = {
        "action": "add",
        "target_id": None,
        "kind": "preference",
        "fact": "不吃香菜。",
        "event_at": None,
        "follow_up_after": None,
    }

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{base_url}/chat/completions"
        requests.append(json.loads(request.content))
        match len(requests):
            case 1:
                return httpx.Response(500, json={"error": {"message": "temporary outage"}})
            case 2:
                return _completion(json.dumps({"operations": [entry]}))
            case _:
                return _completion("你好。")

    async def run() -> None:
        config = ServiceConfig(base_url=base_url, model="test-model", api_key="test-key")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            models = ProviderFactory(ProviderHTTP(client))
            operations = await MemoryExtractor(models).extract(
                config, [], [{"role": "user", "content": "我不吃香菜。"}], _NOW, "Asia/Shanghai"
            )
            assert [operation.fact for operation in operations] == [entry["fact"]]
            assert (
                await models.complete(config, [{"role": "user", "content": "你好。"}]) == "你好。"
            )

    asyncio.run(run())

    first, retry, text = requests
    assert first["response_format"] == retry["response_format"]
    schema = _schema(first, "memory_extraction", {"operations"})
    assert schema["properties"]["operations"] == {
        "type": "array",
        "items": {"$ref": "#/$defs/MemoryOperation"},
    }
    operation = schema["$defs"]["MemoryOperation"]
    assert operation["additionalProperties"] is False
    assert set(operation["required"]) == set(operation["properties"]) == set(entry)
    assert operation["properties"]["target_id"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert "response_format" not in text


@pytest.mark.parametrize("base_url", _ENDPOINTS, ids=["compatible", "ark"])
def test_visit_tool_selection_followup_and_event_repair_all_send_strict_schemas(
    base_url: str,
) -> None:
    requests: list[dict] = []
    due = MemoryItem(id=uuid4(), kind="event", fact="下午面试。", updated_at=_NOW)
    greeting = "下午那场面试怎么样呀？"

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{base_url}/chat/completions"
        requests.append(json.loads(request.content))
        match len(requests):
            case 1:
                return _completion(tool_reply(send_voice=None), "tool_calls")
            case 2:
                return _completion(
                    json.dumps(
                        {"should_greet": True, "resolved_event_ids": [], "greeting_text": greeting}
                    )
                )
            case _:
                return _completion(json.dumps({"resolved_event_ids": [str(due.id)]}))

    async def run() -> None:
        settings = Settings(voice_enabled=True)
        settings.services["llm"] = ServiceConfig(
            base_url=base_url, model="test", api_key="test-key"
        )
        settings.services["tts"] = ServiceConfig(
            base_url="https://gateway.example.test/v1", model="tts", api_key="test-key"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            evaluator = VisitEvaluator(ProviderFactory(ProviderHTTP(client)))
            plan = await evaluator.evaluate(settings, [due], [], _NOW)
            assert plan is not None
            assert plan.send_voice
            assert plan.decision.greeting_text == greeting
            assert plan.decision.resolved_event_ids == (due.id,)

    asyncio.run(run())

    initial, followup, repair = requests
    assert initial["response_format"] == followup["response_format"]
    _schema(initial, "visit_decision", {"should_greet", "resolved_event_ids", "greeting_text"})
    _schema(repair, "visit_event_repair", {"resolved_event_ids"})
    (voice,) = initial["tools"]
    assert voice["function"]["name"] == "send_voice"
    assert voice["function"]["strict"] is True
    assert "tools" not in followup
    assistant, receipt = followup["messages"][-2:]
    assert assistant["tool_calls"][0]["id"] == receipt["tool_call_id"] == "test-call-send_voice"
    assert json.loads(receipt["content"]) == {"status": "queued"}
    assert "tools" not in repair


@pytest.mark.parametrize("base_url", _ENDPOINTS, ids=["compatible", "ark"])
@pytest.mark.parametrize(
    ("problem", "code"),
    [
        ("refusal", "provider_refused"),
        ("content_filter", "provider_refused"),
        ("length", "provider_incomplete_response"),
        ("unsupported", "provider_invalid_request"),
    ],
)
def test_structured_failure_is_warned_and_never_retried_without_a_schema(
    base_url: str, problem: str, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    requests: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if problem == "unsupported":
            return httpx.Response(400, json={"error": {"message": "private schema failure"}})
        if problem == "refusal":
            return _completion({"role": "assistant", "content": None, "refusal": "private refusal"})
        return _completion('{"operations":[]}', problem)

    async def run() -> None:
        config = ServiceConfig(base_url=base_url, model="test-model", api_key="test-key")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            operations = await MemoryExtractor(ProviderFactory(ProviderHTTP(client))).extract(
                config, [], [], _NOW, "Asia/Shanghai"
            )
            assert operations == []

    with caplog.at_level(logging.WARNING):
        asyncio.run(run())

    (request,) = requests
    _schema(request, "memory_extraction", {"operations"})
    assert "memory.extraction.skipped" in caplog.text
    assert code in caplog.text
    assert "private" not in caplog.text
