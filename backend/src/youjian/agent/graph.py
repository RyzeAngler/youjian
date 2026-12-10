"""Generate the conversational reply and plan model-requested media."""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from youjian.agent.interpret import (
    caption_text,
    prohibited_media,
    requested_visuals,
)
from youjian.agent.prompts import (
    COMPANION_SYSTEM_PROMPT,
    FIRST_PERSON_TOOL_GUIDANCE,
    PHOTO_IDENTITY_GUIDANCE,
    local_time_label,
    relationship_description,
    render_prompt,
)
from youjian.agent.structured import json_object
from youjian.agent.tools import (
    MediaTools,
    ProposedVisual,
    complete_tool_turn,
    resolve_media_calls,
)
from youjian.models import ApiError, ErrorView, MemoryItem, Persona, ServiceConfig
from youjian.observability import event
from youjian.providers.chat import ChatGenerator, ChatLine, ChatMessage, ChatTurn
from youjian.providers.transport import SERVICE_LABELS

_SURROUNDING_JSON = re.compile(r"^[^{]*(\{.*\})", re.DOTALL)
_EMOTION_TAGS = {"neutral", "tired", "anxious", "sad", "stressed", "upset", "happy"}
_SPOKEN_PAUSES = ("。", "！", "？", "，", "；", "、", "…", ".", "!", "?", ",", ";")


def _read_reply(text: str) -> tuple[tuple[str, ...], str]:
    """Read a bubble group, retaining the original text on an invalid response."""
    payload = json_object(text)
    if payload is None and (match := _SURROUNDING_JSON.match(text)) is not None:
        payload = json_object(match[1])
    if payload is not None:
        bubbles = payload.get("bubbles")
        if (
            isinstance(bubbles, list)
            and 1 <= len(bubbles) <= 3
            and all(isinstance(bubble, str) and bubble.strip() for bubble in bubbles)
        ):
            emotion = payload.get("emotion_tag")
            return tuple(bubble.strip() for bubble in bubbles), (
                emotion if isinstance(emotion, str) and emotion in _EMOTION_TAGS else "neutral"
            )
    return (text,), "neutral"


@dataclass(frozen=True)
class TurnPlan:
    """Visible text and accepted attachment requests for one turn."""

    bubbles: tuple[str, ...]
    visuals: list[ProposedVisual]
    errors: list[ErrorView]
    send_voice: bool = False
    emotion_tag: str = "neutral"

    @property
    def reply(self) -> str | None:
        """Build one speech script, adding a pause only where necessary."""
        if not self.bubbles:
            return None
        spoken = [
            text if text.endswith(_SPOKEN_PAUSES) else f"{text}，" for text in self.bubbles[:-1]
        ]
        return "".join((*spoken, self.bubbles[-1]))


@dataclass(frozen=True)
class TurnOptions:
    """Model configuration and the tools available for this turn."""

    llm: ServiceConfig
    media: MediaTools


class TurnInput(TypedDict):
    text: str
    is_user_recording: NotRequired[bool]
    persona: Persona
    history: list[ChatLine]
    memories: list[MemoryItem]
    local_now: datetime
    timezone: str
    last_message_at: datetime | None


class TurnState(TurnInput):
    messages: NotRequired[list[ChatMessage]]
    completion: NotRequired[ChatTurn]
    error: NotRequired[ErrorView]
    plan: NotRequired[TurnPlan]


def _gap_label(now: datetime, last: datetime | None) -> str:
    if last is None:
        return "暂无"
    seconds = max(0, int((now.astimezone(UTC) - last.astimezone(UTC)).total_seconds()))
    minutes = seconds // 60
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return f"{minutes}分钟前"
    days = (now.date() - last.astimezone(now.tzinfo).date()).days
    if days == 1:
        return "昨天"
    if days > 1:
        return f"{days}天前"
    return f"{minutes // 60}小时前"


def _prompt(state: TurnState, options: TurnOptions) -> list[ChatMessage]:
    persona = state["persona"]
    system = render_prompt(
        COMPANION_SYSTEM_PROMPT,
        {
            "persona.name": persona.name,
            "persona.description": relationship_description(persona),
            "persona.dialogue_examples": "\n".join(
                f"用户：{example.user}\n{persona.name}：{example.assistant}"
                for example in persona.dialogue_examples
            )
            or "暂无",
            "reply_mode": options.media.reply_mode,
            "timezone": state["timezone"],
            "current_local_datetime": local_time_label(state["local_now"]),
            "gap_since_last_message": _gap_label(state["local_now"], state["last_message_at"]),
            "memories_block": "\n".join(f"[{item.kind}] {item.fact}" for item in state["memories"])
            or "暂无",
            "available_media_tools": options.media.visual_description(),
        },
    )
    system += "\n- 每轮每种媒体最多调用一次。"
    if options.media.available.intersection({"image", "video"}):
        system += "\n- " + FIRST_PERSON_TOOL_GUIDANCE
    if state.get("is_user_recording"):
        system += "\n- 用户刚发来一条录音，最后一条用户消息是它的转写。"
    return [
        {"role": "system", "content": system},
        *state["history"][-19:],
        {"role": "user", "content": state["text"]},
    ]


def visual_prompt(persona: Persona, visual: ProposedVisual) -> str:
    """Produce a consistent everyday scene brief for the media worker."""
    medium = "日常手机照片" if visual.kind == "image" else "几秒钟的日常手机短视频"
    framing = (
        f"「{persona.name}」的前置镜头近景。"
        f"动作和神态参考角色设定：{persona.description[:600]}。"
        if visual.framing == "selfie"
        else "第一人称手机视角，只拍眼前的景物或物品，画面中没有人物。"
    )
    if visual.kind == "image" and visual.framing == "selfie":
        framing += PHOTO_IDENTITY_GUIDANCE
    return f"{framing}{medium}，分享给恋人。场景：{visual.prompt}。自然光，无水印或字幕。"


class ConversationGraph:
    """Use the companion prompt and process a single round of media tool calls."""

    def __init__(self, model: ChatGenerator) -> None:
        self.model = model
        graph = StateGraph(TurnState, input_schema=TurnInput, context_schema=TurnOptions)
        graph.add_node("respond", self._respond)
        graph.add_node("plan", self._plan)
        graph.add_edge(START, "respond")
        graph.add_edge("respond", "plan")
        graph.add_edge("plan", END)
        self.graph = graph.compile()

    async def _respond(self, state: TurnState, runtime: Runtime[TurnOptions]) -> dict[str, object]:
        options = runtime.context
        messages = _prompt(state, options)
        event(
            "agent.reply.requested",
            history_count=len(state["history"]),
            memory_count=len(state["memories"]),
            tool_count=len(options.media.available),
        )
        try:
            completion = await self.model.complete_turn(
                options.llm, messages, options.media.definitions()
            )
        except ApiError as exc:
            event("agent.reply.failed", level=logging.WARNING, error_code=exc.detail.code)
            return {"error": exc.detail}
        return {"messages": messages, "completion": completion}

    async def _plan(self, state: TurnState, runtime: Runtime[TurnOptions]) -> dict[str, TurnPlan]:
        options = runtime.context
        user_text = state["text"]
        prohibited = prohibited_media(user_text)
        requested = requested_visuals(user_text)
        errors = [
            ErrorView(
                code="service_not_configured",
                message=f"请先在设置中配置{SERVICE_LABELS[kind]}服务。",
                service=kind,
            )
            for kind in requested
            if kind in options.media.unconfigured and kind not in prohibited
        ]
        for error in errors:
            event("agent.media.unconfigured", level=logging.WARNING, media_kind=error.service)
        completion = state.get("completion")
        if completion is None:
            return {"plan": TurnPlan((), [], [state["error"], *errors])}
        reply = completion.text
        selected = resolve_media_calls(completion, options.media, prohibited)
        if selected.results:
            try:
                reply = await complete_tool_turn(
                    self.model, options.llm, state["messages"], completion, selected.results
                )
            except ApiError as exc:
                event(
                    "agent.tool.followup_failed", level=logging.WARNING, error_code=exc.detail.code
                )
                errors.insert(0, exc.detail)
        bubbles: tuple[str, ...] = ()
        emotion_tag = "neutral"
        if reply:
            visual_context = bool(
                requested
                or any(call.name in {"send_photo", "send_video"} for call in completion.tool_calls)
            )
            proposed, emotion_tag = _read_reply(reply)
            bubbles = tuple(
                caption
                for text in proposed
                if (caption := caption_text(text, visual_context=visual_context))
            )
            if not bubbles and not selected.visuals and not errors:
                bubbles = ("我在呢。",)
        event(
            "agent.reply.planned",
            has_text=bool(bubbles),
            visual_count=len(selected.visuals),
            voice_selected=selected.send_voice and bool(bubbles),
            error_count=len(errors),
        )
        return {
            "plan": TurnPlan(
                bubbles,
                selected.visuals,
                errors,
                selected.send_voice and bool(bubbles),
                emotion_tag,
            )
        }

    async def run(self, state: TurnInput, options: TurnOptions) -> TurnPlan:
        """Return a typed reply for the durable publication queue."""
        result = await self.graph.ainvoke(state, context=options)
        return result["plan"]
