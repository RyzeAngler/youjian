"""Dispatch one tool-call round and return one OpenAI tool message for each call ID."""

import logging
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from youjian.agent.interpret import VisualKind
from youjian.agent.tools.registry import COMMANDS, MediaTools, VisualCommand
from youjian.models import MediaKind, Schema, ServiceConfig
from youjian.models.chat import VisualFraming
from youjian.observability import event
from youjian.providers.chat import (
    ChatGenerator,
    ChatMessage,
    ChatTurn,
    JsonSchemaFormat,
    ToolResultMessage,
)
from youjian.providers.transport import provider_error


class ToolReceipt(Schema):
    status: Literal["unavailable", "declined", "duplicate", "invalid", "queued"]

    def as_message(self, call_id: str) -> ToolResultMessage:
        return {"role": "tool", "tool_call_id": call_id, "content": self.model_dump_json()}


@dataclass(frozen=True)
class ProposedVisual:
    kind: VisualKind
    prompt: str
    framing: VisualFraming


@dataclass(frozen=True)
class SelectedMedia:
    send_voice: bool
    visuals: list[ProposedVisual]
    results: list[ToolResultMessage]


def resolve_media_calls(
    completion: ChatTurn,
    tools: MediaTools,
    prohibited: frozenset[MediaKind] = frozenset(),
) -> SelectedMedia:
    """Retain at most one authorized request per kind, in original call order."""
    selected: set[MediaKind] = set()
    visuals: list[ProposedVisual] = []
    results: list[ToolResultMessage] = []
    for call in completion.tool_calls:
        command = COMMANDS.get(call.name)
        if command is None or command.kind not in tools.available:
            receipt = ToolReceipt(status="unavailable")
        elif command.kind in prohibited:
            receipt = ToolReceipt(status="declined")
        elif command.kind in selected:
            receipt = ToolReceipt(status="duplicate")
        else:
            try:
                parsed = command.model_validate_json(call.arguments, strict=True)
            except ValidationError:
                receipt = ToolReceipt(status="invalid")
            else:
                if isinstance(parsed, VisualCommand):
                    visuals.append(
                        ProposedVisual(parsed.kind, parsed.prompt.strip(), parsed.framing)
                    )
                selected.add(command.kind)
                receipt = ToolReceipt(status="queued")
        event(
            "agent.tool.decided",
            level=logging.WARNING if receipt.status in {"invalid", "unavailable"} else logging.INFO,
            media_kind=command.kind if command else "unknown",
            decision=receipt.status,
        )
        results.append(receipt.as_message(call.id))
    return SelectedMedia("audio" in selected, visuals, results)


async def complete_tool_turn(
    model: ChatGenerator,
    config: ServiceConfig,
    messages: list[ChatMessage],
    completion: ChatTurn,
    results: list[ToolResultMessage],
    *,
    response_format: JsonSchemaFormat | None = None,
) -> str:
    """Preserve assistant calls and their IDs before requesting the final text or JSON."""
    follow_up = [*messages, completion.as_message(), *results]
    if response_format is None:
        final = await model.complete_turn(config, follow_up)
    else:
        final = await model.complete_turn(config, follow_up, response_format=response_format)
    if final.tool_calls:
        raise provider_error("llm")
    return final.require_text()
