"""Turn accepted messages into replies and durable media requests."""

import asyncio
from collections.abc import Callable
from zoneinfo import ZoneInfo

from youjian.agent.graph import ConversationGraph, TurnOptions, visual_prompt
from youjian.agent.tools import MediaTools, media_enabled
from youjian.application import Clock
from youjian.models import ErrorPart, MediaContent, MediaPart, MessagePart, TextPart
from youjian.observability import operation
from youjian.storage.jobs import JobStore, MediaRequest
from youjian.storage.memories import MemoryStore
from youjian.storage.settings import SettingsStore
from youjian.workers.queue import WorkLane


class TurnProcessor:
    """Publish queued replies and schedule their independent background work."""

    def __init__(
        self,
        jobs: JobStore,
        memories: MemoryStore,
        settings: SettingsStore,
        graph: ConversationGraph,
        clock: Clock,
        wake_media: Callable[[], None],
        wake_memory: Callable[[], None],
        current_portrait: Callable[[], MediaContent],
    ) -> None:
        self.jobs = jobs
        self.memories = memories
        self.settings = settings
        self.graph = graph
        self.clock = clock
        self.wake_media = wake_media
        self.wake_memory = wake_memory
        self.current_portrait = current_portrait
        self.bursts = WorkLane("reply-bursts")

    def wake_bursts(self) -> None:
        """Recalculate the next release when a burst or its audio becomes ready."""
        self.bursts.wake()

    async def run_bursts(self) -> None:
        """Resume pending bubbles at startup and process further releases independently."""
        await self.bursts.run(self._drain_bursts)

    async def _drain_bursts(self) -> None:
        while (due := self.jobs.next_burst_at()) is not None:
            now = self.clock()
            delay = (due - now).total_seconds()
            if delay <= 0:
                self.jobs.publish_next_bubble(now)
                continue
            self.bursts.pending.clear()
            try:
                await asyncio.wait_for(self.bursts.pending.wait(), timeout=delay)
            except TimeoutError:
                continue

    async def drain(self) -> None:
        """Process accepted turns in send order without waiting for attachments or memory."""
        while (job := self.jobs.next_reply()) is not None:
            with operation(
                "job.reply",
                conversation_id=str(job.conversation_id),
                message_id=str(job.message.id),
                job_id=job.sequence,
                stage="reply",
            ) as outcome:
                current = self.settings.get()
                history, last_message_at = self.jobs.chat_context(job, limit=19)
                plan = await self.graph.run(
                    {
                        "text": job.text,
                        "is_user_recording": any(
                            isinstance(part, MediaPart) and part.type == "audio"
                            for part in job.message.parts
                        ),
                        "persona": current.persona,
                        "history": history,
                        "memories": self.memories.current(),
                        "local_now": self.clock().astimezone(ZoneInfo(current.timezone)),
                        "timezone": current.timezone,
                        "last_message_at": last_message_at,
                    },
                    TurnOptions(current.services["llm"], MediaTools.for_settings(current)),
                )
                latest = self.settings.get()
                parts: list[MessagePart] = []
                requests: list[MediaRequest] = []
                visuals = [
                    MediaRequest(
                        kind=visual.kind,
                        prompt=visual_prompt(current.persona, visual),
                        framing=visual.framing,
                    )
                    for visual in plan.visuals
                    if media_enabled(latest, visual.kind)
                ]
                send_voice = plan.send_voice and media_enabled(latest, "audio")
                following = () if send_voice and visuals else plan.bubbles[1:]
                if plan.bubbles:
                    if send_voice and (script := plan.reply):
                        requests.append(
                            MediaRequest(kind="audio", prompt=script, keep_transcript=not following)
                        )
                    if following or not send_voice:
                        parts.append(TextPart(text=plan.bubbles[0]))
                parts.extend(ErrorPart(error=error) for error in plan.errors)
                requests.extend(visuals)
                portrait = (
                    self.current_portrait()
                    if any(req.kind == "image" and req.framing == "selfie" for req in requests)
                    else None
                )
                self.jobs.finish_reply(
                    job,
                    now=self.clock(),
                    parts=parts,
                    requests=requests,
                    portrait=portrait,
                    following_bubbles=following,
                    emotion_tag=plan.emotion_tag,
                )
                deferred_for_visual = bool(visuals) and not following
                outcome.update(
                    published_part_count=0 if deferred_for_visual else len(parts),
                    queued_bubble_count=len(following),
                    error_count=len(plan.errors),
                    attachment_count=len(requests),
                    voice_queued=bool(plan.bubbles) and send_voice,
                    deferred_for_visual=deferred_for_visual,
                )
                self.wake_memory()
                if following:
                    self.wake_bursts()
                if requests:
                    self.wake_media()
