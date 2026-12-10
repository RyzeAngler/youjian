"""Evaluate whether a chat visit calls for a follow-up greeting."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, StrictBool, ValidationError, model_validator

from youjian.agent.interpret import prohibited_media
from youjian.agent.prompts import (
    PROACTIVE_VISIT_PROMPT,
    VISIT_PREFERENCE_GUIDANCE,
    compact_json,
    local_time_label,
    memories_json,
    relationship_description,
    render_prompt,
)
from youjian.agent.structured import json_object, strict_response_format
from youjian.agent.tools import MediaTools, complete_tool_turn, resolve_media_calls
from youjian.models import ApiError, MemoryItem, NonBlank, Schema, ServiceConfig, Settings
from youjian.observability import event
from youjian.providers.chat import ChatGenerator, ChatLine, ChatMessage


class VisitDecision(Schema):
    """Model's greeting decision scoped to the supplied events."""

    should_greet: StrictBool
    resolved_event_ids: tuple[UUID, ...]
    greeting_text: NonBlank | None = Field(max_length=240)

    @model_validator(mode="after")
    def check_greeting(self) -> Self:
        if self.should_greet != (self.greeting_text is not None):
            raise ValueError("greeting text is required only for sending a greeting")
        return self


class RepairedVisitEvent(Schema):
    resolved_event_ids: tuple[UUID, ...] = Field(max_length=1)


_VISIT_FORMAT = strict_response_format("visit_decision", VisitDecision)
_REPAIR_FORMAT = strict_response_format("visit_event_repair", RepairedVisitEvent)


@dataclass(frozen=True)
class VisitPlan:
    """A validated decision and the model's optional request to voice it."""

    decision: VisitDecision
    send_voice: bool


def _read_decision(raw: str) -> VisitDecision | None:
    body = json_object(raw)
    if body is None:
        return None

    try:
        return VisitDecision.model_validate(body)
    except ValidationError:
        if body.get("should_greet") is not True:
            return None

    # A complete greeting can be repaired when only its ID field failed validation.
    try:
        return VisitDecision.model_validate(body | {"resolved_event_ids": ()})
    except ValidationError:
        return None


class VisitEvaluator:
    """Decide whether and what to say immediately before a greeting is sent."""

    def __init__(self, model: ChatGenerator) -> None:
        self.model = model

    async def evaluate(
        self,
        settings: Settings,
        events: Sequence[MemoryItem],
        recent: Sequence[ChatLine],
        now: datetime,
        *,
        preferences: Sequence[str] = (),
        background: bool = False,
    ) -> VisitPlan | None:
        zone = ZoneInfo(settings.timezone)
        candidates = memories_json(events, zone)
        tools = MediaTools.for_settings(settings, ("audio",))
        prompt = render_prompt(
            PROACTIVE_VISIT_PROMPT + VISIT_PREFERENCE_GUIDANCE,
            {
                "persona.name": settings.persona.name,
                "persona.description": relationship_description(settings.persona),
                "trigger_context": (
                    "这是在用户没有发消息时，到点留一句问候。"
                    if background
                    else "用户刚刚重新打开了和你的聊天窗口。"
                ),
                "current_local_datetime": local_time_label(now.astimezone(zone)),
                "timezone": settings.timezone,
                "due_events_json": candidates,
                "recent_messages": compact_json(recent),
                "reply_mode": tools.reply_mode,
                "relationship_preferences": compact_json(preferences),
            },
        )
        instruction = (
            "请判断是否值得跟进这些已经结束的事件。\n"
            f"本次可选的到期事件（id 可逐字复制）：{candidates}\n"
            "fact 里的‘今天’‘明天’‘下周三’是记录时的说法，请以 event_at 的绝对日期时间为准。"
            "到期事件的发生时间都已经过去，只问事后的过程、感受或结果，不能再问准备进度。问候直接提事件，不要复述记录中的相对日期。\n"
            "若最近对话已交代某事件的结果，不再追问它，并把其 id 填入 resolved_event_ids。"
            "请按模板返回三个字段，should_greet 为 false 时 greeting_text 填 null。\n"
            "如果 should_greet 为 true，resolved_event_ids 必须包含问候正文对应事件的完整 id。"
            "每个返回的 id 都必须从清单逐字复制。"
        )
        if "audio" in tools.available:
            instruction += (
                "\n如果这条问候适合用语音发，先调用 send_voice，再按原格式返回 JSON。"
                "greeting_text 就是语音正文。"
            )
        config = settings.services["llm"]
        messages: list[ChatMessage] = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": instruction},
        ]
        completion = await self.model.complete_turn(
            config, messages, tools.definitions(), response_format=_VISIT_FORMAT
        )
        latest_user_text = next(
            (line["content"] for line in reversed(recent) if line["role"] == "user"), ""
        )
        selected = resolve_media_calls(completion, tools, prohibited_media(latest_user_text))
        raw = (
            await complete_tool_turn(
                self.model,
                config,
                messages,
                completion,
                selected.results,
                response_format=_VISIT_FORMAT,
            )
            if selected.results
            else completion.require_text()
        )
        decision = _read_decision(raw)
        if decision is None:
            raise ApiError(
                502,
                "provider_invalid_response",
                "对话模型返回了无效的回访结果。",
                "llm",
            )

        known_ids = {event.id for event in events}
        requested_ids = tuple(dict.fromkeys(decision.resolved_event_ids))
        resolved = tuple(event_id for event_id in requested_ids if event_id in known_ids)
        if decision.should_greet and (not resolved or resolved != requested_ids):
            assert decision.greeting_text is not None
            event("visit.evaluation.repair_requested", candidate_count=len(known_ids))
            resolved = await self._repair_event(
                config, decision.greeting_text, candidates, known_ids
            )
            if not resolved:
                event("visit.evaluation.unresolved_event", level=logging.WARNING)
                return None
        decision = decision.model_copy(update={"resolved_event_ids": resolved})
        event(
            "visit.evaluation.decided",
            should_greet=decision.should_greet,
            send_voice=selected.send_voice and decision.should_greet,
            resolved_count=len(resolved),
        )
        return VisitPlan(decision, selected.send_voice and decision.should_greet)

    async def _repair_event(
        self, config: ServiceConfig, greeting: str, candidates: str, known_ids: set[UUID]
    ) -> tuple[UUID, ...]:
        request = (
            "给已写好的问候补填事件 ID。只处理这条原问候所指的单个到期事件。\n"
            f"原问候：{compact_json(greeting)}\n"
            f"本次可选的到期事件（id 可逐字复制）：{candidates}\n"
            '只输出 JSON {"resolved_event_ids":["完整 id"]}。'
            '原问候无法对应单个事件时，输出 {"resolved_event_ids":[]}。'
        )
        try:
            raw = await self.model.complete(
                config, [{"role": "user", "content": request}], response_format=_REPAIR_FORMAT
            )
            result = RepairedVisitEvent.model_validate_json(raw)
        except ApiError as exc:
            event(
                "visit.evaluation.repair_failed", level=logging.WARNING, error_code=exc.detail.code
            )
            return ()
        except ValidationError:
            event("visit.evaluation.repair_invalid", level=logging.WARNING)
            return ()
        return result.resolved_event_ids if set(result.resolved_event_ids) <= known_ids else ()
