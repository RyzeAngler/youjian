"""A durable queue for language work and each independently attached media output."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid5

from pydantic import TypeAdapter
from sqlalchemy import Connection, Table, and_, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.sql.elements import ColumnElement

from youjian.models import (
    ErrorPart,
    MediaContent,
    MediaKind,
    MediaPart,
    Message,
    MessagePart,
    TextPart,
)
from youjian.models.chat import ChatLine, VisualFraming
from youjian.observability import event
from youjian.storage.database import Database
from youjian.storage.legacy_media import legacy_visual_prompt
from youjian.storage.media import save_media
from youjian.storage.pacing import record_emotion
from youjian.storage.schema import (
    deferred_visual_replies,
    media_jobs,
    memory_jobs,
    messages,
    reply_bursts,
    reply_jobs,
    turn_portraits,
)
from youjian.storage.transcript import TranscriptEntry


@dataclass(frozen=True)
class ReplyJob:
    sequence: int
    conversation_id: UUID
    message: Message
    timezone: str

    @property
    def text(self) -> str:
        return next(part.text for part in self.message.parts if isinstance(part, TextPart))


@dataclass(frozen=True)
class MediaRequest:
    kind: MediaKind
    prompt: str
    keep_transcript: bool = False
    framing: VisualFraming | None = None


@dataclass(frozen=True)
class MediaJob:
    id: int
    conversation_id: UUID
    user_message_id: UUID
    kind: MediaKind
    prompt: str
    keep_transcript: bool
    remote_id: str | None
    remote_base_url: str | None
    framing: VisualFraming | None


_PARTS = TypeAdapter(list[MessagePart])
_REQUESTS = TypeAdapter(list[MediaRequest])
_BUBBLES = TypeAdapter(list[str])
_EMPTY_PARTS = "[]"
_VISUAL_KINDS = ("video", "image")
_MEDIA_ORDER = (*_VISUAL_KINDS, "audio")


def _bubble_due(now: datetime, text: str) -> str:
    delay = timedelta(seconds=min(2.8, max(1.2, 1.0 + len(text) * 0.08)))
    return (now.astimezone(UTC) + delay).isoformat()


def _sendable_bursts() -> ColumnElement[bool]:
    waiting_caption = (
        select(deferred_visual_replies.c.user_message_id)
        .join(messages, messages.c.id == deferred_visual_replies.c.user_message_id)
        .where(
            messages.c.sequence == reply_bursts.c.message_sequence,
            deferred_visual_replies.c.parts != _EMPTY_PARTS,
        )
        .correlate(reply_bursts)
    )
    return and_(
        ~waiting_caption.exists(),
        or_(
            reply_bursts.c.next_number < reply_bursts.c.last_number,
            reply_bursts.c.audio_pending == 0,
        ),
    )


def _burst_for_message(user_message_id: str | ColumnElement[str]) -> ColumnElement[bool]:
    sequence = (
        select(messages.c.sequence).where(messages.c.id == user_message_id).correlate(media_jobs)
    )
    return reply_bursts.c.message_sequence == sequence.scalar_subquery()


VisualReplyProgress = Literal["waiting_for_visual", "released", "cancelled"]


def _job_key(job: MediaJob) -> ColumnElement[bool]:
    """Identify a job even when a legacy table can reuse its numeric row ID."""
    return and_(
        media_jobs.c.id == job.id,
        media_jobs.c.user_message_id == str(job.user_message_id),
        media_jobs.c.kind == job.kind,
    )


def _enqueue_media(
    connection: Connection,
    conversation_id: UUID,
    user_message_id: UUID,
    requests: list[MediaRequest],
) -> None:
    if requests:
        connection.execute(
            media_jobs.insert(),
            [
                {
                    "conversation_id": str(conversation_id),
                    "user_message_id": str(user_message_id),
                    "kind": request.kind,
                    "prompt": request.prompt,
                    "keep_transcript": int(request.keep_transcript),
                    "framing": request.framing,
                }
                for request in requests
            ],
        )


class JobStore:
    """Commit queue progress atomically with the results it makes visible."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def pending_counts(self) -> dict[str, int]:
        """Count persisted work for the startup diagnostic before any worker drains it."""
        queues = {
            "reply_jobs": reply_jobs,
            "reply_bursts": reply_bursts,
            "memory_jobs": memory_jobs,
            "media_jobs": media_jobs,
        }
        with self.database.read() as connection:
            return {
                name: connection.execute(select(func.count()).select_from(queue)).scalar_one()
                for name, queue in queues.items()
            }

    def next_reply(self) -> ReplyJob | None:
        """Always process accepted utterances in their original commit order."""
        return self._next_turn(reply_jobs)

    def next_memory(self) -> ReplyJob | None:
        """Read the next extraction after earlier accepted messages have been processed."""
        return self._next_turn(memory_jobs)

    def _next_turn(self, queue: Table) -> ReplyJob | None:
        query = (
            select(messages, queue.c.timezone)
            .join(queue, queue.c.message_sequence == messages.c.sequence)
            .order_by(queue.c.message_sequence)
            .limit(1)
        )
        if queue is memory_jobs:
            # Test the head of the queue so a later correction cannot overtake it.
            waiting = select(media_jobs.c.id).where(
                media_jobs.c.user_message_id == messages.c.id,
                media_jobs.c.kind.in_(_VISUAL_KINDS),
            )
            query = query.add_columns(waiting.exists().label("waiting_for_visual"))
        with self.database.read() as connection:
            row = connection.execute(query).mappings().first()
        if row is None or row.get("waiting_for_visual"):
            return None
        return ReplyJob(
            sequence=row["sequence"],
            conversation_id=UUID(row["conversation_id"]),
            message=self.database.transcripts.read_row(row).message,
            timezone=row["timezone"],
        )

    def chat_context(
        self, job: ReplyJob, limit: int = 19
    ) -> tuple[list[ChatLine], datetime | None]:
        """Read the logical turn history and the last arrival time from one file snapshot."""
        with self.database.read() as connection:
            end = self.database.transcripts.committed_end(connection, job.conversation_id)
        entries = self.database.transcripts.history(job.conversation_id, end)
        sequences = {entry.message.id: entry.sequence for entry in entries}

        def turn(entry: TranscriptEntry) -> tuple[int, int]:
            parent = entry.message.reply_to_message_id
            return (sequences[parent] if parent else entry.sequence, entry.sequence)

        previous = sorted((entry for entry in entries if turn(entry)[0] < job.sequence), key=turn)
        latest = previous[-limit:] if limit > 0 else []
        history = [line for entry in latest if (line := entry.chat_line())]
        last_message_at = next(
            (
                entry.message.created_at
                for entry in reversed(entries)
                if entry.sequence < job.sequence
            ),
            None,
        )
        return history, last_message_at

    def turn_context(self, job: ReplyJob) -> list[ChatLine]:
        """Read a turn including generated text that is waiting to be published."""
        with self.database.read() as connection:
            end = self.database.transcripts.committed_end(connection, job.conversation_id)
            pending_voice = connection.scalar(
                select(media_jobs.c.prompt).where(
                    media_jobs.c.user_message_id == str(job.message.id),
                    media_jobs.c.kind == "audio",
                    media_jobs.c.keep_transcript == 1,
                )
            )
            pending_bubbles = connection.scalar(
                select(reply_bursts.c.bubbles).where(
                    reply_bursts.c.message_sequence == job.sequence
                )
            )
        entries = self.database.transcripts.history(job.conversation_id, end)
        lines = [
            line
            for entry in entries
            if entry.message.id == job.message.id
            or entry.message.reply_to_message_id == job.message.id
            if (line := entry.chat_line())
        ]
        if pending_voice:
            lines.append({"role": "assistant", "content": pending_voice})
        if pending_bubbles:
            lines.extend(
                {"role": "assistant", "content": text}
                for text in _BUBBLES.validate_json(pending_bubbles)
            )
        return lines

    def finish_memory(self, job: ReplyJob, apply: Callable[[Connection], None]) -> None:
        """Commit extraction outcomes once, along with their durable queue acknowledgement."""
        with self.database.write() as connection:
            deleted = connection.execute(
                memory_jobs.delete().where(memory_jobs.c.message_sequence == job.sequence)
            )
            if deleted.rowcount:
                apply(connection)

    def finish_reply(
        self,
        job: ReplyJob,
        *,
        now: datetime,
        parts: list[MessagePart],
        requests: list[MediaRequest],
        portrait: MediaContent | None = None,
        following_bubbles: tuple[str, ...] = (),
        emotion_tag: str = "neutral",
    ) -> None:
        """Apply the turn and schedule attachments at the same commit boundary."""
        with self.database.write() as connection:
            deleted = connection.execute(
                reply_jobs.delete().where(reply_jobs.c.message_sequence == job.sequence)
            )
            if not deleted.rowcount:
                return
            record_emotion(connection, job.conversation_id, job.message.id, emotion_tag)
            if portrait is not None:
                connection.execute(
                    turn_portraits.insert().values(
                        user_message_id=str(job.message.id),
                        mime_type=portrait.mime_type,
                        data=portrait.data,
                    )
                )
            connection.execute(
                memory_jobs.insert().values(message_sequence=job.sequence, timezone=job.timezone)
            )
            if following_bubbles:
                connection.execute(
                    reply_bursts.insert().values(
                        message_sequence=job.sequence,
                        bubbles=_BUBBLES.dump_json(list(following_bubbles)).decode(),
                        next_number=2,
                        last_number=1 + len(following_bubbles),
                        available_at=_bubble_due(now, following_bubbles[0]),
                        audio_pending=int(any(request.kind == "audio" for request in requests)),
                    )
                )
            ordered = sorted(requests, key=lambda request: _MEDIA_ORDER.index(request.kind))
            if ordered and ordered[0].kind in _VISUAL_KINDS:
                first, *following = ordered
                connection.execute(
                    deferred_visual_replies.insert().values(
                        user_message_id=str(job.message.id),
                        parts=_EMPTY_PARTS
                        if following_bubbles
                        else _PARTS.dump_json(parts).decode(),
                        requests=_REQUESTS.dump_json(following).decode(),
                    )
                )
                _enqueue_media(connection, job.conversation_id, job.message.id, [first])
                if not following_bubbles:
                    return
                requests = []
            self._publish(connection, job.conversation_id, job.message.id, now, "reply", parts)
            _enqueue_media(connection, job.conversation_id, job.message.id, requests)

    def next_burst_at(self) -> datetime | None:
        """Find the next scheduled bubble whose required audio is ready."""
        with self.database.read() as connection:
            due = connection.scalar(
                select(reply_bursts.c.available_at)
                .where(_sendable_bursts())
                .order_by(reply_bursts.c.available_at)
                .limit(1)
            )
        return datetime.fromisoformat(due) if due else None

    def publish_next_bubble(self, now: datetime) -> None:
        """Advance the durable burst and append its next bubble together."""
        with self.database.write() as connection:
            row = (
                connection.execute(
                    select(reply_bursts, messages.c.id, messages.c.conversation_id)
                    .join(messages, messages.c.sequence == reply_bursts.c.message_sequence)
                    .where(
                        _sendable_bursts(),
                        reply_bursts.c.available_at <= now.astimezone(UTC).isoformat(),
                    )
                    .order_by(reply_bursts.c.available_at, reply_bursts.c.message_sequence)
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if row is None:
                return
            text, *remaining = _BUBBLES.validate_json(row["bubbles"])
            parts: list[MessagePart] = [TextPart(text=text)]
            key = reply_bursts.c.message_sequence == row["message_sequence"]
            if remaining:
                connection.execute(
                    reply_bursts.update()
                    .where(key)
                    .values(
                        bubbles=_BUBBLES.dump_json(remaining).decode(),
                        next_number=row["next_number"] + 1,
                        available_at=_bubble_due(now, remaining[0]),
                    )
                )
            else:
                if row["audio_parts"]:
                    parts.extend(_PARTS.validate_json(row["audio_parts"]))
                connection.execute(reply_bursts.delete().where(key))
            user_message_id = UUID(row["id"])
            message = self._publish(
                connection,
                UUID(row["conversation_id"]),
                user_message_id,
                now,
                f"reply:{row['next_number']}",
                parts,
            )
        if message is not None:
            event(
                "job.reply.bubble.published",
                conversation_id=row["conversation_id"],
                message_id=str(user_message_id),
                reply_message_id=str(message.id),
                bubble_index=row["next_number"],
                bubble_count=row["last_number"],
                has_audio=any(
                    isinstance(part, MediaPart) and part.type == "audio" for part in parts
                ),
            )

    def _publish(
        self,
        connection: Connection,
        conversation_id: UUID,
        user_message_id: UUID,
        now: datetime,
        kind: str,
        parts: list[MessagePart],
        context_text: str | None = None,
    ) -> Message | None:
        if not parts:
            return None
        _, message = self.database.transcripts.append(
            connection,
            conversation_id=conversation_id,
            role="assistant",
            now=now,
            reply_to=user_message_id,
            message_id=uuid5(user_message_id, kind),
            parts=parts,
            context_text=context_text,
        )
        return message

    def get_turn_portrait(self, user_message_id: UUID) -> MediaContent | None:
        """Read the portrait shared by this turn's selfie requests."""
        with self.database.read() as connection:
            return self._read_turn_portrait(connection, user_message_id)

    @staticmethod
    def _read_turn_portrait(connection: Connection, user_message_id: UUID) -> MediaContent | None:
        row = connection.execute(
            select(turn_portraits.c.data, turn_portraits.c.mime_type).where(
                turn_portraits.c.user_message_id == str(user_message_id)
            )
        ).first()
        return MediaContent(row.data, row.mime_type) if row else None

    def capture_turn_portrait(self, user_message_id: UUID, portrait: MediaContent) -> MediaContent:
        """Keep the first reference chosen when a pre-framing turn resumes."""
        with self.database.write() as connection:
            inserted = connection.execute(
                insert(turn_portraits)
                .values(
                    user_message_id=str(user_message_id),
                    mime_type=portrait.mime_type,
                    data=portrait.data,
                )
                .on_conflict_do_nothing()
            )
            if inserted.rowcount:
                return portrait
            existing = self._read_turn_portrait(connection, user_message_id)
            assert existing is not None
            return existing

    def next_media(self, kind: MediaKind) -> MediaJob | None:
        """Read the oldest pending attachment for an individual channel."""
        query = select(media_jobs).where(media_jobs.c.kind == kind)
        if kind != "video":
            # Earlier versions could enqueue all of a turn's attachments together.
            sibling = media_jobs.alias("sibling_visual")
            preceding_kinds = _MEDIA_ORDER[: _MEDIA_ORDER.index(kind)]
            waiting = select(sibling.c.id).where(
                sibling.c.user_message_id == media_jobs.c.user_message_id,
                sibling.c.kind.in_(preceding_kinds),
            )
            query = query.where(~waiting.exists())
        with self.database.read() as connection:
            row = connection.execute(query.order_by(media_jobs.c.id).limit(1)).mappings().first()
        if row is None:
            return None
        prompt, framing = row["prompt"], row["framing"]
        if kind != "audio" and framing is None:
            framing, prompt = legacy_visual_prompt(prompt)
        return MediaJob(
            id=row["id"],
            conversation_id=UUID(row["conversation_id"]),
            user_message_id=UUID(row["user_message_id"]),
            kind=row["kind"],
            prompt=prompt,
            keep_transcript=bool(row["keep_transcript"]),
            remote_id=row["remote_id"],
            remote_base_url=row["remote_base_url"],
            framing=framing,
        )

    def save_remote_submission(self, job: MediaJob, remote_id: str, base_url: str) -> None:
        """Keep a vendor job ID before polling to avoid re-submitting after restart."""
        with self.database.write() as connection:
            connection.execute(
                media_jobs.update()
                .where(_job_key(job))
                .values(remote_id=remote_id, remote_base_url=base_url)
            )

    def finish_media(
        self, job: MediaJob, now: datetime, result: MediaContent | ErrorPart | TextPart | None
    ) -> VisualReplyProgress | None:
        """Append a standalone attachment and advance its turn in one transaction."""
        with self.database.write() as connection:
            deleted = connection.execute(media_jobs.delete().where(_job_key(job)))
            if not deleted.rowcount:
                return None
            parts: list[MessagePart] = []
            context_text = None
            if isinstance(result, MediaContent):
                parts.append(MediaPart(type=job.kind, media=save_media(connection, result)))
                context_text = job.prompt if job.keep_transcript else None
            elif result is not None:
                if job.kind == "audio" and job.keep_transcript and isinstance(result, ErrorPart):
                    parts.append(TextPart(text=job.prompt))
                parts.append(result)
            if job.kind == "audio":
                saved = connection.execute(
                    reply_bursts.update()
                    .where(_burst_for_message(str(job.user_message_id)))
                    .values(audio_pending=0, audio_parts=_PARTS.dump_json(parts).decode())
                )
                if saved.rowcount:
                    self._release_portrait(connection, job.user_message_id)
                    return None
            self._publish(
                connection,
                job.conversation_id,
                job.user_message_id,
                now,
                job.kind,
                parts,
                context_text,
            )
            progress = (
                self._advance_visual_reply(connection, job, now, isinstance(result, MediaContent))
                if job.kind in _VISUAL_KINDS
                else None
            )
            self._release_portrait(connection, job.user_message_id)
            return progress

    def _advance_visual_reply(
        self, connection: Connection, job: MediaJob, now: datetime, succeeded: bool
    ) -> VisualReplyProgress | None:
        """Release another visual or the final reply only after this visual succeeds."""
        owner = str(job.user_message_id)
        match = deferred_visual_replies.c.user_message_id == owner
        siblings = media_jobs.c.user_message_id == owner
        deferred = (
            connection.execute(select(deferred_visual_replies).where(match)).mappings().first()
        )
        if not succeeded:
            connection.execute(deferred_visual_replies.delete().where(match))
            if deferred is not None and deferred["parts"] != _EMPTY_PARTS:
                connection.execute(reply_bursts.delete().where(_burst_for_message(owner)))
            cleared = connection.execute(media_jobs.delete().where(siblings))
            return "cancelled" if deferred is not None or cleared.rowcount else None
        if deferred is None:
            pending = connection.scalars(select(media_jobs.c.kind).where(siblings)).all()
            if any(kind in _VISUAL_KINDS for kind in pending):
                return "waiting_for_visual"
            return "released" if "audio" in pending else None
        remaining = sorted(
            _REQUESTS.validate_json(deferred["requests"]),
            key=lambda request: _MEDIA_ORDER.index(request.kind),
        )
        if remaining and remaining[0].kind in _VISUAL_KINDS:
            visual, *following = remaining
            connection.execute(
                deferred_visual_replies.update()
                .where(match)
                .values(requests=_REQUESTS.dump_json(following).decode())
            )
            _enqueue_media(connection, job.conversation_id, job.user_message_id, [visual])
            return "waiting_for_visual"
        connection.execute(deferred_visual_replies.delete().where(match))
        parts = _PARTS.validate_json(deferred["parts"])
        self._publish(
            connection,
            job.conversation_id,
            job.user_message_id,
            now,
            "reply",
            parts,
        )
        _enqueue_media(connection, job.conversation_id, job.user_message_id, remaining)
        has_burst = bool(parts) and self._start_burst_after_visual(connection, owner, now)
        return "released" if parts or remaining or has_burst else None

    @staticmethod
    def _start_burst_after_visual(connection: Connection, owner: str, now: datetime) -> bool:
        """Start pacing after the final visual and the first caption are published."""
        match = _burst_for_message(owner)
        bubbles = connection.scalar(select(reply_bursts.c.bubbles).where(match))
        if not bubbles:
            return False
        text = _BUBBLES.validate_json(bubbles)[0]
        connection.execute(
            reply_bursts.update().where(match).values(available_at=_bubble_due(now, text))
        )
        return True

    @staticmethod
    def _release_portrait(connection: Connection, user_message_id: UUID) -> None:
        """Keep a captured avatar only while it might be needed by a visual job."""
        owner = str(user_message_id)
        pending_visual = select(media_jobs.c.id).where(
            media_jobs.c.user_message_id == owner,
            media_jobs.c.kind.in_(_VISUAL_KINDS),
        )
        connection.execute(
            turn_portraits.delete().where(
                turn_portraits.c.user_message_id == owner, ~pending_visual.exists()
            )
        )
