"""Public chat commands, ordered semantic work, and visit greetings."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID
from zoneinfo import ZoneInfo

from youjian.agent.graph import ConversationGraph, TurnOptions, visual_prompt
from youjian.agent.interpret import ScheduledEvent, VisualKind
from youjian.models import (
    ApiError,
    ConversationVisit,
    ErrorPart,
    MediaContent,
    Message,
    MessagePart,
    Settings,
    TextPart,
)
from youjian.providers.openai_compatible import SpeechGenerator, Transcriber
from youjian.providers.transport import configured
from youjian.storage.chat import ChatStore
from youjian.storage.jobs import JobStore, MediaRequest
from youjian.storage.memories import MemoryStore
from youjian.storage.settings import SettingsStore

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class SendInput:
    """Exactly one validated text or recording."""

    text: str | None = None
    audio: MediaContent | None = None

    def fingerprint(self) -> str:
        if self.audio is not None:
            digest = sha256(self.audio.mime_type.encode("ascii") + b"\0")
            digest.update(self.audio.data)
            return digest.hexdigest()
        assert self.text is not None
        return sha256(b"text\0" + self.text.encode("utf-8")).hexdigest()


class MessageSender:
    """Transcribe at most one in-flight request per idempotency key."""

    def __init__(
        self,
        chat: ChatStore,
        settings: SettingsStore,
        transcriber: Transcriber,
        clock: Clock,
    ) -> None:
        self.chat = chat
        self.settings = settings
        self.transcriber = transcriber
        self.clock = clock
        self.sends_in_progress: dict[tuple[UUID, UUID], str] = {}

    async def send(self, conversation_id: UUID, key: UUID, content: SendInput) -> Message:
        self.chat.require_conversation(conversation_id)
        fingerprint = content.fingerprint()
        replay = self.chat.replay_send(conversation_id, key, fingerprint)
        if replay is not None:
            return replay

        action = (conversation_id, key)
        existing = self.sends_in_progress.get(action)
        if existing is not None:
            if existing != fingerprint:
                raise ApiError(409, "idempotency_conflict", "这个发送标识已用于不同内容。")
            raise ApiError(409, "request_in_progress", "这条消息正在处理，请稍后使用同一标识重试。")

        self.sends_in_progress[action] = fingerprint
        try:
            current = self.settings.get()
            now = self.clock()
            text = content.text
            if content.audio is not None:
                text = await self.transcriber.transcribe(current.services["stt"], content.audio)
            assert text is not None
            return self.chat.accept_send(
                conversation_id, key, fingerprint, now, current.timezone, text, content.audio
            )
        finally:
            self.sends_in_progress.pop(action)


class TurnProcessor:
    """Apply queued turns in order before following up on events."""

    def __init__(
        self,
        jobs: JobStore,
        memories: MemoryStore,
        settings: SettingsStore,
        graph: ConversationGraph,
        clock: Clock,
        wake_media: Callable[[], None],
    ) -> None:
        self.jobs = jobs
        self.memories = memories
        self.settings = settings
        self.graph = graph
        self.clock = clock
        self.wake_media = wake_media
        self.lock = asyncio.Lock()

    async def drain(self) -> None:
        """Process accepted replies with no concurrent memory mutations."""
        async with self.lock:
            await self.process_waiting()

    async def process_waiting(self) -> None:
        """Run under the semantic lock so visits see the latest accepted changes."""
        while (job := self.jobs.next_reply()) is not None:
            current = self.settings.get()
            local_day = job.message.created_at.astimezone(ZoneInfo(job.timezone)).date()
            visual_kinds: tuple[VisualKind, ...] = ("image", "video")
            enabled: frozenset[VisualKind] = frozenset(
                kind for kind in visual_kinds if configured(current.services[kind])
            )
            plan = await self.graph.run(
                {
                    "text": job.text,
                    "local_day": local_day,
                    "persona": current.persona,
                    "history": self.jobs.chat_context(job),
                    "memories": self.memories.facts(),
                    "events": self.memories.events(),
                },
                TurnOptions(current.services["llm"], enabled),
            )
            parts: list[MessagePart] = []
            requests: list[MediaRequest] = []
            if plan.reply:
                if current.reply_mode in {"text", "both"}:
                    parts.append(TextPart(text=plan.reply))
                if current.reply_mode in {"audio", "both"}:
                    requests.append(
                        MediaRequest(
                            kind="audio",
                            prompt=plan.reply,
                            voice_id=current.voice_id,
                            keep_transcript=current.reply_mode == "audio",
                        )
                    )
            if plan.error is not None:
                parts.append(ErrorPart(error=plan.error))
            requests.extend(
                MediaRequest(kind=visual.kind, prompt=visual_prompt(current.persona, visual))
                for visual in plan.visuals
            )
            self.jobs.finish_reply(
                job,
                now=self.clock(),
                memory_changes=plan.memories,
                event_change=plan.event,
                parts=parts,
                requests=requests,
            )
            if requests:
                self.wake_media()


@dataclass
class Greeting:
    parts: list[MessagePart] = field(default_factory=list)
    audio: MediaContent | None = None
    context_text: str | None = None


class VisitService:
    """Check the newest schedule on entry and commit a greeting at most once."""

    def __init__(
        self,
        chat: ChatStore,
        memories: MemoryStore,
        settings: SettingsStore,
        turns: TurnProcessor,
        graph: ConversationGraph,
        speech: SpeechGenerator,
        clock: Clock,
    ) -> None:
        self.chat = chat
        self.memories = memories
        self.settings = settings
        self.turns = turns
        self.graph = graph
        self.speech = speech
        self.clock = clock

    async def visit(self, conversation_id: UUID, key: UUID) -> ConversationVisit:
        self.chat.require_conversation(conversation_id)
        existing = self.chat.replay_visit(conversation_id, key)
        if existing is not None:
            return existing

        async with self.turns.lock:
            existing = self.chat.replay_visit(conversation_id, key)
            if existing is not None:
                return existing

            while True:
                await self.turns.process_waiting()
                settings = self.settings.get()
                today = self.clock().astimezone(ZoneInfo(settings.timezone)).date()
                event = self.memories.next_due(today)
                greeting = await self._greeting(settings, event) if event else Greeting()
                latest = self.settings.get()
                if event and (
                    latest.reply_mode != settings.reply_mode or latest.timezone != settings.timezone
                ):
                    continue
                visit = self.chat.commit_visit(
                    conversation_id,
                    key,
                    self.clock(),
                    event,
                    parts=greeting.parts,
                    audio=greeting.audio,
                    context_text=greeting.context_text,
                )
                if visit is not None:
                    return visit

    async def _greeting(self, settings: Settings, event: ScheduledEvent) -> Greeting:
        greeting = Greeting()
        try:
            reply = await self.graph.greet(settings.services["llm"], settings.persona, event)
        except ApiError as exc:
            greeting.parts.append(ErrorPart(error=exc.detail))
            return greeting
        if settings.reply_mode in {"text", "both"}:
            greeting.parts.append(TextPart(text=reply))
        if settings.reply_mode in {"audio", "both"}:
            try:
                greeting.audio = await self.speech.speak(
                    settings.services["tts"], reply, settings.voice_id
                )
                if settings.reply_mode == "audio":
                    greeting.context_text = reply
            except ApiError as exc:
                greeting.parts.append(ErrorPart(error=exc.detail))
        return greeting
