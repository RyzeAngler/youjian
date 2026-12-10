"""The shared text and function-calling contract for chat providers."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, Protocol, TypedDict

from youjian.models import ApiError, ServiceConfig
from youjian.models.chat import ChatLine as ChatLine
from youjian.providers.transport import provider_error


class FunctionArguments(TypedDict):
    name: str
    arguments: str


class ToolCallMessage(TypedDict):
    id: str
    type: Literal["function"]
    function: FunctionArguments


class AssistantToolMessage(TypedDict):
    role: Literal["assistant"]
    content: str | None
    tool_calls: list[ToolCallMessage]
    reasoning_content: NotRequired[str]


class ToolResultMessage(TypedDict):
    role: Literal["tool"]
    content: str
    tool_call_id: str


ChatMessage = ChatLine | AssistantToolMessage | ToolResultMessage


class ToolFunctionDefinition(TypedDict):
    name: str
    description: str
    parameters: dict[str, Any]
    strict: Literal[True]


class ToolDefinition(TypedDict):
    type: Literal["function"]
    function: ToolFunctionDefinition


class StrictJsonSchema(TypedDict):
    name: str
    schema: dict[str, Any]
    strict: Literal[True]


class JsonSchemaFormat(TypedDict):
    type: Literal["json_schema"]
    json_schema: StrictJsonSchema


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def as_message(self) -> ToolCallMessage:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass(frozen=True)
class ChatTurn:
    text: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    reasoning_content: str | None = None

    def as_message(self) -> AssistantToolMessage:
        """Preserve the provider's call IDs and reasoning for the tool-result turn."""
        message: AssistantToolMessage = {
            "role": "assistant",
            "content": self.text,
            "tool_calls": [call.as_message() for call in self.tool_calls],
        }
        if self.reasoning_content is not None:
            message["reasoning_content"] = self.reasoning_content
        return message

    def require_text(self) -> str:
        if self.text is None:
            raise provider_error("llm")
        return self.text


class TextGenerator(Protocol):
    async def complete(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatLine],
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> str: ...


class ChatGenerator(TextGenerator, Protocol):
    async def complete_turn(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition] = (),
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> ChatTurn: ...


def read_chat_turn(data: Any, *, structured: bool = False) -> ChatTurn:
    """Read the first completion choice, allowing a turn to contain calls only."""
    try:
        choice = data["choices"][0]
        message = choice["message"]
        finish_reason = choice.get("finish_reason")
        if message.get("refusal") or finish_reason == "content_filter":
            raise ApiError(502, "provider_refused", "对话模型拒绝完成这次请求。", "llm")
        if structured and finish_reason not in (None, "stop", "tool_calls"):
            raise ApiError(
                502,
                "provider_incomplete_response",
                "对话模型没有返回完整的结构化结果，请重试。",
                "llm",
            )
        content = message.get("content")
        calls = message.get("tool_calls")
        reasoning = message.get("reasoning_content")
        if content is not None and not isinstance(content, str):
            raise ValueError
        if calls is not None and not isinstance(calls, list):
            raise ValueError
        if reasoning is not None and not isinstance(reasoning, str):
            raise ValueError
        text = (content or "").strip() or None
        tool_calls = tuple(_read_tool_call(call) for call in calls or ())
        if not (text or tool_calls) or len({call.id for call in tool_calls}) != len(tool_calls):
            raise ValueError
        return ChatTurn(text, tool_calls, reasoning)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise provider_error("llm") from exc


def _read_tool_call(data: Any) -> ToolCall:
    payload = data["function"]
    call_id, name, arguments = data["id"], payload["name"], payload["arguments"]
    if (
        data["type"] != "function"
        or not isinstance(call_id, str)
        or not call_id.strip()
        or not isinstance(name, str)
        or not name.strip()
        or not isinstance(arguments, str)
    ):
        raise ValueError
    return ToolCall(call_id, name, arguments)
