"""Verify function calling at the SDK wire boundary and in the local dispatcher."""

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from youjian.agent.structured import strict_response_format
from youjian.agent.tools import MediaTools, complete_tool_turn, resolve_media_calls
from youjian.agent.visit import RepairedVisitEvent
from youjian.models import ApiError, ServiceConfig
from youjian.providers.chat import ChatMessage, ChatTurn, ToolCall, read_chat_turn
from youjian.providers.factory import ProviderFactory
from youjian.providers.transport import ProviderHTTP


def test_documented_protocol_examples_match_the_runtime_contract() -> None:
    document = Path(__file__).resolve().parents[2] / "docs" / "model-protocol.md"
    blocks = re.findall(r"^```json\n(.*?)\n```$", document.read_text(), re.MULTILINE | re.DOTALL)
    examples = [json.loads(block) for block in blocks]
    tools = MediaTools(frozenset({"video"}))
    (definition,) = tools.definitions()
    assert definition in examples
    call = next(
        example for example in examples if example.get("type") == "function" and "id" in example
    )
    turn = read_chat_turn({"choices": [{"message": {"role": "assistant", "tool_calls": [call]}}]})
    (receipt,) = resolve_media_calls(turn, tools).results
    assert receipt in examples
    assert strict_response_format("visit_event_repair", RepairedVisitEvent) in examples
    assert RepairedVisitEvent(resolved_event_ids=()).model_dump(mode="json") in examples


@pytest.mark.parametrize(
    "base_url", ["https://gateway.example.test/v1", "https://ark.cn-beijing.volces.com/api/v3"]
)
def test_media_function_schema_and_receipts_survive_sdk_round_trip(base_url: str) -> None:
    requests = []
    original_calls = [
        {
            "id": "call-photo",
            "type": "function",
            "function": {
                "name": "send_photo",
                "arguments": json.dumps(
                    {"prompt": "窗边的雨", "framing": "scene"}, ensure_ascii=False
                ),
            },
        },
        {
            "id": "call-voice",
            "type": "function",
            "function": {"name": "send_voice", "arguments": "{}"},
        },
    ]

    def reply(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        message = {"role": "assistant", "content": "窗边一直在下雨。"}
        if "tools" in payload:
            message = {"role": "assistant", "content": None, "tool_calls": original_calls}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    async def run():
        tools = MediaTools(frozenset({"image", "video", "audio"}))
        config = ServiceConfig(base_url=base_url, model="test-model", api_key="test-key")
        messages: list[ChatMessage] = [{"role": "user", "content": "窗外什么样？"}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            model = ProviderFactory(ProviderHTTP(client))
            turn = await model.complete_turn(config, messages, tools.definitions())
            selection = resolve_media_calls(turn, tools)
            assert selection.send_voice
            assert [(v.kind, v.prompt, v.framing) for v in selection.visuals] == [
                ("image", "窗边的雨", "scene")
            ]
            return await complete_tool_turn(model, config, messages, turn, selection.results)

    assert asyncio.run(run()) == "窗边一直在下雨。"
    first, followup = requests
    for tool in first["tools"]:
        assert tool["type"] == "function"
        function = tool["function"]
        assert function["strict"] is True
        assert function["description"]
        params = function["parameters"]
        assert params["type"] == "object" and params["additionalProperties"] is False
        if function["name"] == "send_voice":
            assert params["required"] == [] and params["properties"] == {}
        else:
            assert function["name"] in {"send_video", "send_photo"}
            assert list(params["properties"]) == params["required"] == ["prompt", "framing"]
            assert params["properties"]["framing"]["enum"] == ["selfie", "scene"]
            prompt = params["properties"]["prompt"]
            assert prompt["type"] == "string" and prompt["description"]
            assert {"minLength", "maxLength", "pattern"}.isdisjoint(prompt)
    assert [t["function"]["name"] for t in first["tools"]] == [
        "send_photo",
        "send_video",
        "send_voice",
    ]
    assert "tools" not in followup
    assert followup["messages"][1]["tool_calls"] == original_calls
    assert followup["messages"][2:] == [
        {"role": "tool", "tool_call_id": call_id, "content": '{"status":"queued"}'}
        for call_id in ("call-photo", "call-voice")
    ]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("send_voice", '{"text":"unexpected"}'),
        ("send_photo", '{"prompt":"自拍"}'),
        ("send_photo", '{"prompt":"自拍","framing":"guess"}'),
        ("send_photo", '{"prompt":"   ","framing":"scene"}'),
        ("send_video", json.dumps({"prompt": "场" * 1001, "framing": "selfie"})),
        ("send_photo", '{"prompt":1,"framing":"scene"}'),
        ("send_video", '{"prompt":"屋顶","framing":"scene","extra":true}'),
        ("send_voice", "[]"),
    ],
)
def test_invalid_media_arguments_return_only_the_original_call_receipt(
    name: str, arguments: str
) -> None:
    turn = ChatTurn(None, (ToolCall("original-id", name, arguments),))
    selected = resolve_media_calls(turn, MediaTools(frozenset({"audio", "image", "video"})))
    assert not selected.send_voice and selected.visuals == []
    assert selected.results == [
        {"role": "tool", "tool_call_id": "original-id", "content": '{"status":"invalid"}'}
    ]


@pytest.mark.parametrize("ids", [["  "], ["same-id", "same-id"]], ids=["blank", "reused"])
def test_provider_call_ids_must_identify_one_receipt(ids: list[str]) -> None:
    calls = [
        {"type": "function", "id": call_id, "function": {"name": "send_voice", "arguments": "{}"}}
        for call_id in ids
    ]
    with pytest.raises(ApiError) as error:
        read_chat_turn({"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]})
    assert error.value.detail.code == "provider_failed"
