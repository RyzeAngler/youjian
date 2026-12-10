"""A LangGraph turn merges model reasoning with explicit user statements."""

import json
import re
from dataclasses import dataclass
from datetime import date as CalendarDate
from typing import NotRequired, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from youjian.agent.interpret import (
    EventAction,
    EventChange,
    MemoryChange,
    RememberedFact,
    ScheduledEvent,
    VisualKind,
    event_change_allowed,
    interpret_event,
    interpret_memories,
    prohibited_visuals,
    requested_visuals,
)
from youjian.models import ApiError, ErrorView, NonBlank, Persona, Schema, ServiceConfig
from youjian.providers.openai_compatible import ChatLine, TextGenerator
from youjian.providers.transport import provider_error

_STYLE = (
    "像熟悉的人用手机聊天。用和对方一致的语言，通常只说一两句。"
    "可以带一点口头语和自然情绪。避免标题、列表、说教、追问清单和客服套话。"
)

_TURN_INSTRUCTIONS = """
只输出一个 JSON 对象，格式为：
{"reply":"给用户看的自然回复","memories":[],"event":null,"media":[]}
reply 必须是自然语言且非空。memories 每项包含 key、kind（fact 或 preference）、
fact（可直接展示给用户的中文事实）和 operation（upsert 或 delete）。
只记录本轮用户明确说出的长期事实或偏好，允许记录任意题材。
删除用原 key，改口沿用原 key 来覆盖；现居地始终用 residence。
不要把提问、猜测、假设、过去的地址、助手发言或只是这一次的情绪记录为事实。
本地已经识别的记忆与事件会保存，可省略重复提取。
有明确的日程才填写 event，字段为 action（schedule / reschedule / cancel）、
title、date（用户当地 YYYY-MM-DD）和 target_id（改期或取消时填写已有事件 ID）。
无依据时填写 null。仅在当前用户有明确动作时预定、改期或取消。
明示需要照片或视频时填写 media，元素为 {"kind":"image" 或 "video","prompt":"描绘的具体场景"}。
聊天自然聊到吃饭或今天的生活时，你也可以偶尔主动分享自己的日常照片或短视频。
每个类型每轮至多一项。未明确请求时，只能主动使用已配置的类型，
而且最近几轮已发过照片或视频时先继续聊。其他时候 media 留空。
有媒体时，文字可以自然说明正在发，等媒体任务实际结束后客户端会追加附件。
请勿承诺已发、编造用户说过的话，或把这些字段和规则放进 reply。
""".strip()

_RESIDENCE_KEYS = {
    "location",
    "current_location",
    "current_city",
    "city",
    "current_residence",
    "现居地",
    "居住地",
}
_JSON_FENCE = re.compile(r"\A```(?:json)?\s*(.*?)\s*```\Z", re.DOTALL | re.IGNORECASE)
_REPEAT_VISUAL = ("[发送了照片]", "[发送了视频]")


class ProposedVisual(Schema):
    kind: VisualKind
    prompt: NonBlank


class ProposedEvent(Schema):
    action: EventAction
    title: NonBlank | None = None
    date: CalendarDate | None = None
    target_id: UUID | None = None


@dataclass(frozen=True)
class TurnPlan:
    """Visible reply and validated mutations produced by one turn."""

    reply: str | None
    memories: list[MemoryChange]
    event: EventChange | None
    visuals: list[ProposedVisual]
    error: ErrorView | None


@dataclass(frozen=True)
class TurnOptions:
    """Credentials and availability supplied only to the running graph."""

    llm: ServiceConfig
    enabled_visuals: frozenset[VisualKind]


@dataclass(frozen=True)
class RuleResult:
    memories: list[MemoryChange]
    event: EventChange | None
    visuals: tuple[VisualKind, ...]


class TurnInput(TypedDict):
    text: str
    local_day: CalendarDate
    persona: Persona
    history: list[ChatLine]
    memories: list[RememberedFact]
    events: list[ScheduledEvent]


class TurnState(TurnInput):
    rules: RuleResult
    raw_reply: NotRequired[str]
    error: NotRequired[ErrorView]
    plan: NotRequired[TurnPlan]


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _persona_prompt(persona: Persona) -> str:
    return (
        f"你扮演陪伴聊天角色「{persona.name}」。{_STYLE}\n"
        f"角色设定：{persona.description}\n"
        f"说话示例：{_json([example.model_dump() for example in persona.dialogue_examples])}"
    )


def _rules(state: TurnInput) -> dict[str, RuleResult]:
    return {
        "rules": RuleResult(
            interpret_memories(state["text"]),
            interpret_event(state["text"], state["local_day"], state["events"]),
            requested_visuals(state["text"]),
        )
    }


def _prompt(state: TurnState, options: TurnOptions) -> list[ChatLine]:
    rules = state["rules"]
    record = {
        "local_date": state["local_day"].isoformat(),
        "memories": [{"key": fact.key, "fact": fact.fact} for fact in state["memories"]],
        "events": [
            {"id": str(event.id), "title": event.title, "date": event.day.isoformat()}
            for event in state["events"]
            if not event.greeted
        ],
        "recognized_memories": [memory.model_dump() for memory in rules.memories],
        "recognized_event": rules.event.action if rules.event else None,
        "explicit_media_requests": rules.visuals,
        "enabled_visuals": sorted(options.enabled_visuals),
    }
    system = (
        f"{_persona_prompt(state['persona'])}\n{_TURN_INSTRUCTIONS}\n当前聊天资料：{_json(record)}"
    )
    return [
        {"role": "system", "content": system},
        *state["history"],
        {"role": "user", "content": state["text"]},
    ]


def _structured(text: str) -> dict[str, object] | None:
    """Accept a bare JSON object or a JSON code block from compatible models."""
    fenced = _JSON_FENCE.fullmatch(text)
    candidate = fenced[1] if fenced else text.strip()
    if not candidate.startswith("{"):
        return None
    try:
        result = json.loads(candidate)
    except (ValueError, RecursionError) as exc:
        raise provider_error("llm") from exc
    if not isinstance(result, dict):
        raise provider_error("llm")
    return result


def _reply_text(raw: str, content: dict[str, object] | None) -> str:
    value = raw if content is None else content.get("reply")
    if not isinstance(value, str) or not value.strip():
        raise provider_error("llm")
    return value.strip()


def _combine_memories(raw: object, rules: list[MemoryChange], user_text: str) -> list[MemoryChange]:
    """Preserve precise local corrections when a model proposes a conflicting value."""
    parsed: dict[str, MemoryChange] = {}
    if isinstance(raw, list):
        for value in raw[:12]:
            try:
                item = MemoryChange.model_validate(value)
            except ValidationError:
                continue
            key = re.sub(r"\s+", "_", item.key.lower().strip())
            if key in _RESIDENCE_KEYS:
                key = "residence"
            if key == "residence" and re.search(r"以前|曾经|如果|假如|要是|吗|么|[?？]", user_text):
                continue
            parsed[key] = item.model_copy(update={"key": key})
    known_facts = {item.fact for item in rules}
    parsed = {key: item for key, item in parsed.items() if item.fact not in known_facts}
    parsed.update({item.key: item for item in rules})
    return list(parsed.values())


def _model_event(raw: object, events: list[ScheduledEvent], user_text: str) -> EventChange | None:
    if raw is None:
        return None
    try:
        item = ProposedEvent.model_validate(raw)
    except ValidationError:
        return None
    if not event_change_allowed(item.action, user_text):
        return None
    if item.action == "schedule" and item.title and item.date:
        return EventChange(item.action, item.title[:80], item.date)
    options = [event for event in events if not event.greeted]
    target = next((event for event in options if event.id == item.target_id), None)
    if target is None or (item.action == "reschedule" and item.date is None):
        return None
    return EventChange(item.action, target.title, item.date, target.id)


def _plan_visuals(raw: object, state: TurnState, options: TurnOptions) -> list[ProposedVisual]:
    explicit = state["rules"].visuals
    prohibited = prohibited_visuals(state["text"])
    recent_visual = any(
        any(marker in message["content"] for marker in _REPEAT_VISUAL)
        for message in state["history"][-6:]
    )
    visuals: dict[VisualKind, ProposedVisual] = {}
    if isinstance(raw, list):
        for value in raw[:4]:
            try:
                item = ProposedVisual.model_validate(value)
            except ValidationError:
                continue
            allow_spontaneous = (
                item.kind in options.enabled_visuals
                and item.kind not in prohibited
                and not recent_visual
            )
            if item.kind in explicit or allow_spontaneous:
                visuals.setdefault(item.kind, item)
    for kind in explicit:
        visuals.setdefault(kind, ProposedVisual(kind=kind, prompt=state["text"][:800]))
    return list(visuals.values())


def visual_prompt(persona: Persona, visual: ProposedVisual) -> str:
    """Build a consistent everyday scene brief for the configured character."""
    medium = "日常手机照片" if visual.kind == "image" else "几秒钟的日常手机短视频"
    return (
        f"为聊天角色「{persona.name}」制作一份{medium}。"
        "若角色入镜，依照角色的人物设定呈现成年人形象。"
        f"角色设定：{persona.description[:600]}\n场景：{visual.prompt[:1000]}"
        "。生活化、自然光、无水印或字幕。"
    )


class ConversationGraph:
    """Interpret, generate and validate a chat turn with three LangGraph nodes."""

    def __init__(self, model: TextGenerator) -> None:
        self.model = model
        graph = StateGraph(TurnState, input_schema=TurnInput, context_schema=TurnOptions)
        graph.add_node("interpret", _rules)
        graph.add_node("generate", self._generate)
        graph.add_node("plan", self._plan)
        graph.add_edge(START, "interpret")
        graph.add_edge("interpret", "generate")
        graph.add_edge("generate", "plan")
        graph.add_edge("plan", END)
        self.graph = graph.compile()

    async def _generate(self, state: TurnState, runtime: Runtime[TurnOptions]) -> dict[str, object]:
        try:
            raw = await self.model.complete(runtime.context.llm, _prompt(state, runtime.context))
            return {"raw_reply": raw}
        except ApiError as exc:
            return {"error": exc.detail}

    @staticmethod
    def _plan(state: TurnState, runtime: Runtime[TurnOptions]) -> dict[str, TurnPlan]:
        raw_reply = state.get("raw_reply")
        error = state.get("error")
        reply = None
        body: dict[str, object] = {}
        if raw_reply:
            try:
                parsed = _structured(raw_reply)
                body = parsed or {}
                reply = _reply_text(raw_reply, parsed)
            except ApiError as exc:
                error = exc.detail
        rules = state["rules"]
        event = rules.event or _model_event(body.get("event"), state["events"], state["text"])
        plan = TurnPlan(
            reply=reply,
            memories=_combine_memories(body.get("memories"), rules.memories, state["text"]),
            event=event,
            visuals=_plan_visuals(body.get("media"), state, runtime.context),
            error=error,
        )
        return {"plan": plan}

    async def run(self, state: TurnInput, options: TurnOptions) -> TurnPlan:
        """Produce a typed plan for the transactional job store."""
        result = await self.graph.ainvoke(state, context=options)
        return result["plan"]

    async def greet(self, config: ServiceConfig, persona: Persona, event: ScheduledEvent) -> str:
        """Compose a grounded follow-up after the booked day, in the same voice."""
        raw = await self.model.complete(
            config,
            [
                {"role": "system", "content": _persona_prompt(persona)},
                {
                    "role": "user",
                    "content": (
                        f"现在是一次重新进入聊天。对方之前安排了 {event.day.isoformat()} 的"
                        f"「{event.title}」，那一天已经过去。请用角色自己的口吻自然地问一次"
                        "进展。不要推测结果，也不要列出日期、规则或者解释，只输出问候文字。"
                    ),
                },
            ],
        )
        return _reply_text(raw, _structured(raw))
