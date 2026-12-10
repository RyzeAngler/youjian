"""Evaluate a return visit and commit at most one greeting."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from random import random
from uuid import UUID

from youjian.agent.proactive import ProactiveComposer
from youjian.agent.tools import media_enabled
from youjian.agent.visit import VisitEvaluator
from youjian.application import Clock
from youjian.application.pacing import (
    LIFE_PHOTO_CHANCE,
    LIFE_SLICE_CHANCE,
    eligible_check_in,
    outreach_block_reason,
)
from youjian.models import (
    ApiError,
    ConversationVisit,
    ErrorPart,
    MediaContent,
    MemoryItem,
    Message,
    MessagePart,
    Settings,
    TextPart,
)
from youjian.observability import event, log_context, operation
from youjian.providers.chat import ChatLine
from youjian.providers.speech import SpeechGenerator
from youjian.storage.chat import ChatStore
from youjian.storage.memories import MemoryStore
from youjian.storage.settings import SettingsStore


@dataclass
class Greeting:
    parts: list[MessagePart] = field(default_factory=list)
    audio: MediaContent | None = None
    photo: MediaContent | None = None
    context_text: str | None = None
    resolved_event_ids: tuple[UUID, ...] = ()
    skip_reason: str | None = None


class VisitService:
    """Coordinate event greetings from visits and background proactive messages."""

    def __init__(
        self,
        chat: ChatStore,
        memories: MemoryStore,
        settings: SettingsStore,
        evaluator: VisitEvaluator,
        speech: SpeechGenerator,
        clock: Clock,
        composer: ProactiveComposer,
        *,
        draw: Callable[[], float] = random,
    ) -> None:
        self.chat = chat
        self.memories = memories
        self.settings = settings
        self.evaluator = evaluator
        self.speech = speech
        self.clock = clock
        self.composer = composer
        self.random = draw
        self.lock = asyncio.Lock()

    async def visit(self, conversation_id: UUID, key: UUID) -> ConversationVisit:
        with log_context(conversation_id=str(conversation_id), stage="visit"):
            self.chat.require_conversation(conversation_id)
            existing = self.chat.replay_visit(conversation_id, key)
            if existing is not None:
                event("visit.replayed", visit_id=str(existing.id))
                return existing

            async with self.lock:
                existing = self.chat.replay_visit(conversation_id, key)
                if existing is not None:
                    event("visit.replayed", visit_id=str(existing.id))
                    return existing

                while True:
                    settings = self.settings.get()
                    now = self.clock()
                    pacing = self.chat.pacing(conversation_id)
                    blocked = (
                        outreach_block_reason(pacing, now)
                        if settings.services["llm"].is_configured
                        else "llm_not_configured"
                    )
                    events = self.memories.due(now) if blocked is None else None
                    recent, version = self.chat.visit_context(conversation_id, limit=6)
                    event(
                        "visit.evaluating",
                        level=logging.DEBUG,
                        due_count=len(events or ()),
                        history_count=len(recent),
                    )
                    greeting = (
                        await self._greeting(settings, events, recent, now)
                        if events
                        else Greeting(skip_reason=blocked or "no_due_event")
                    )
                    if events and self.settings.get() != settings:
                        event("visit.retry", reason="settings_changed")
                        continue
                    visit = self.chat.commit_visit(
                        conversation_id,
                        key,
                        self.clock(),
                        context_version=version,
                        expected_events=events,
                        resolved_event_ids=greeting.resolved_event_ids,
                        parts=greeting.parts,
                        audio=greeting.audio,
                        context_text=greeting.context_text,
                        expected_pacing=pacing,
                    )
                    if visit is not None:
                        event(
                            "visit.committed",
                            outcome="greeting_sent" if visit.greeting_message_id else "no_greeting",
                            reason=greeting.skip_reason,
                            visit_id=str(visit.id),
                            message_id=str(visit.greeting_message_id)
                            if visit.greeting_message_id
                            else None,
                            has_audio=greeting.audio is not None
                            if visit.greeting_message_id
                            else None,
                            resolved_count=len(greeting.resolved_event_ids),
                        )
                        return visit
                    event("visit.retry", reason="context_changed")

    async def tick(self) -> Message | None:
        """Evaluate one proactive opportunity and publish it if the context still matches."""
        async with self.lock:
            settings = self.settings.get()
            if not settings.services["llm"].is_configured:
                event("proactive.scan.skipped", level=logging.DEBUG, reason="llm_not_configured")
                return None
            conversation_id = self.chat.conversation_id()
            with log_context(conversation_id=str(conversation_id), stage="proactive"):
                return await self._tick(conversation_id, settings)

    async def _tick(self, conversation_id: UUID, settings: Settings) -> Message | None:
        now = self.clock()
        pacing = self.chat.pacing(conversation_id)
        blocked = outreach_block_reason(pacing, now)
        if blocked is not None:
            event(
                "proactive.scan.skipped",
                level=logging.DEBUG,
                reason=blocked,
                unanswered_proactive_count=pacing.unanswered_proactive_count,
            )
            return None
        events = self.memories.due(now)
        kind = "event" if events else eligible_check_in(pacing, now, settings.timezone)
        if kind is None:
            event("proactive.scan.skipped", level=logging.DEBUG, reason="no_eligible_check_in")
            return None
        if kind == "life" and self.random() >= LIFE_SLICE_CHANCE:
            event("proactive.scan.skipped", level=logging.DEBUG, reason="life_slice_draw_missed")
            return None

        event("proactive.evaluating", proactive_kind=kind, due_count=len(events))
        recent, version = self.chat.visit_context(conversation_id, limit=6)
        if kind == "event":
            greeting = await self._greeting(settings, events, recent, now, background=True)
        else:
            try:
                text, photo = await self.composer.compose(
                    kind,
                    settings,
                    recent,
                    now,
                    with_photo=kind == "life" and self.random() < LIFE_PHOTO_CHANCE,
                )
            except ApiError as exc:
                event(
                    "proactive.generation.failed", level=logging.WARNING, error_code=exc.detail.code
                )
                return None
            if not text:
                event("proactive.scan.skipped", level=logging.DEBUG, reason="empty_reply")
                return None
            greeting = Greeting(parts=[TextPart(text=text)], photo=photo)

        published_at = self.clock()
        if self.settings.get() != settings:
            event("proactive.scan.skipped", level=logging.DEBUG, reason="settings_changed")
            return None
        if kind != "event" and eligible_check_in(pacing, published_at, settings.timezone) != kind:
            event("proactive.scan.skipped", level=logging.DEBUG, reason="eligibility_changed")
            return None
        message = self.chat.commit_proactive(
            conversation_id,
            published_at,
            kind,
            context_version=version,
            expected_pacing=pacing,
            expected_events=events,
            resolved_event_ids=greeting.resolved_event_ids,
            parts=greeting.parts,
            audio=greeting.audio,
            photo=greeting.photo,
            context_text=greeting.context_text,
        )
        if message is not None:
            event(
                "proactive.committed",
                proactive_kind=kind,
                message_id=str(message.id),
                unanswered_proactive_count=pacing.unanswered_proactive_count + 1,
                resolved_count=len(greeting.resolved_event_ids),
                has_audio=greeting.audio is not None,
                has_photo=greeting.photo is not None,
            )
        else:
            event(
                "proactive.scan.skipped",
                level=logging.DEBUG,
                proactive_kind=kind,
                reason=greeting.skip_reason or "context_changed",
            )
        return message

    async def _greeting(
        self,
        settings: Settings,
        events: list[MemoryItem],
        recent: list[ChatLine],
        now: datetime,
        *,
        background: bool = False,
    ) -> Greeting:
        greeting = Greeting()
        preferences = [item.fact for item in self.memories.current() if item.kind == "preference"]
        try:
            plan = await self.evaluator.evaluate(
                settings, events, recent, now, preferences=preferences, background=background
            )
        except ApiError as exc:
            event("visit.evaluation.failed", level=logging.WARNING, error_code=exc.detail.code)
            greeting.parts.append(ErrorPart(error=exc.detail))
            greeting.skip_reason = "evaluation_failed"
            return greeting
        if plan is None:
            greeting.skip_reason = "unresolved_event"
            return greeting
        decision = plan.decision
        greeting.resolved_event_ids = decision.resolved_event_ids
        if not decision.should_greet:
            greeting.skip_reason = "model_declined"
            return greeting
        assert decision.greeting_text is not None
        reply = decision.greeting_text.strip()
        if plan.send_voice and media_enabled(self.settings.get(), "audio"):
            try:
                with operation("visit.speech", service="tts"):
                    greeting.audio = await self.speech.speak(
                        settings.services["tts"], reply, settings.voice_id
                    )
            except ApiError as exc:
                greeting.parts.append(ErrorPart(error=exc.detail))
            else:
                greeting.context_text = reply
                return greeting
        greeting.parts.insert(0, TextPart(text=reply))
        return greeting
