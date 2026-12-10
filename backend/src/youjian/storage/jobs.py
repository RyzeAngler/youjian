"""A durable queue for language work and each independently attached media output."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from youjian.agent.interpret import EventChange, MemoryChange
from youjian.models import (
    ErrorPart,
    MediaContent,
    MediaKind,
    MediaPart,
    Message,
    MessagePart,
    TextPart,
)
from youjian.providers.openai_compatible import ChatLine
from youjian.storage.chat import insert_message, message_from_row
from youjian.storage.database import Database
from youjian.storage.media import save_media
from youjian.storage.memories import update_event, update_memories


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
    voice_id: str | None = None
    keep_transcript: bool = False


@dataclass(frozen=True)
class MediaJob:
    id: int
    conversation_id: UUID
    user_message_id: UUID
    kind: MediaKind
    prompt: str
    voice_id: str | None
    keep_transcript: bool
    remote_id: str | None
    remote_base_url: str | None


def _context_content(message: Message) -> str:
    snippets: list[str] = []
    for part in message.parts:
        if isinstance(part, TextPart):
            snippets.append(part.text)
        elif isinstance(part, MediaPart) and part.type in {"image", "video"}:
            snippets.append("[发送了照片]" if part.type == "image" else "[发送了视频]")
    return "\n".join(snippets)[:4000]


class JobStore:
    """Commit queue progress atomically with the results it makes visible."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def next_reply(self) -> ReplyJob | None:
        """Always process accepted utterances in their original commit order."""
        with self.database.read() as connection:
            row = connection.execute(
                """SELECT messages.*, reply_jobs.timezone FROM reply_jobs
                   JOIN messages ON reply_jobs.message_sequence = messages.sequence
                   ORDER BY reply_jobs.message_sequence LIMIT 1"""
            ).fetchone()
        if row is None:
            return None
        return ReplyJob(
            sequence=row["sequence"],
            conversation_id=UUID(row["conversation_id"]),
            message=message_from_row(row),
            timezone=row["timezone"],
        )

    def chat_context(self, job: ReplyJob, limit: int = 24) -> list[ChatLine]:
        """Use earlier logical turns, even when an older reply committed later."""
        with self.database.read() as connection:
            rows = connection.execute(
                """SELECT m.* FROM messages AS m LEFT JOIN messages AS source
                   ON m.reply_to_message_id = source.id
                   WHERE m.conversation_id = ? AND COALESCE(source.sequence, m.sequence) < ?
                   ORDER BY COALESCE(source.sequence, m.sequence) DESC, m.sequence DESC LIMIT ?""",
                (str(job.conversation_id), job.sequence, limit),
            ).fetchall()
        context: list[ChatLine] = []
        for row in reversed(rows):
            message = message_from_row(row)
            content = row["context_text"] or _context_content(message)
            if content:
                context.append({"role": message.role, "content": content})
        return context

    def finish_reply(
        self,
        job: ReplyJob,
        *,
        now: datetime,
        memory_changes: list[MemoryChange],
        event_change: EventChange | None,
        parts: list[MessagePart],
        requests: list[MediaRequest],
    ) -> None:
        """Apply the turn and schedule attachments at the same commit boundary."""
        with self.database.write() as connection:
            deleted = connection.execute(
                "DELETE FROM reply_jobs WHERE message_sequence = ?", (job.sequence,)
            )
            if not deleted.rowcount:
                return
            update_memories(connection, memory_changes, now)
            if event_change is not None:
                update_event(connection, event_change, now)
            if parts:
                insert_message(
                    connection,
                    conversation_id=job.conversation_id,
                    role="assistant",
                    now=now,
                    reply_to=job.message.id,
                    parts=parts,
                )
            connection.executemany(
                """INSERT INTO media_jobs (conversation_id, user_message_id, kind, prompt,
                                           voice_id, keep_transcript)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        str(job.conversation_id),
                        str(job.message.id),
                        request.kind,
                        request.prompt,
                        request.voice_id,
                        int(request.keep_transcript),
                    )
                    for request in requests
                ],
            )

    def next_media(self, kind: MediaKind) -> MediaJob | None:
        """Read the oldest pending attachment for an individual channel."""
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM media_jobs WHERE kind = ? ORDER BY id LIMIT 1", (kind,)
            ).fetchone()
        if row is None:
            return None
        return MediaJob(
            id=row["id"],
            conversation_id=UUID(row["conversation_id"]),
            user_message_id=UUID(row["user_message_id"]),
            kind=row["kind"],
            prompt=row["prompt"],
            voice_id=row["voice_id"],
            keep_transcript=bool(row["keep_transcript"]),
            remote_id=row["remote_id"],
            remote_base_url=row["remote_base_url"],
        )

    def save_remote_submission(self, job: MediaJob, remote_id: str, base_url: str) -> None:
        """Keep a vendor job ID before polling to avoid re-submitting after restart."""
        with self.database.write() as connection:
            connection.execute(
                "UPDATE media_jobs SET remote_id = ?, remote_base_url = ? WHERE id = ?",
                (remote_id, base_url, job.id),
            )

    def finish_media(self, job: MediaJob, now: datetime, result: MediaContent | ErrorPart) -> None:
        """Append exactly one logical media or error result for this queued part."""
        with self.database.write() as connection:
            deleted = connection.execute("DELETE FROM media_jobs WHERE id = ?", (job.id,))
            if not deleted.rowcount:
                return
            if isinstance(result, ErrorPart):
                part: MessagePart = result
                context_text = None
            else:
                part = MediaPart(type=job.kind, media=save_media(connection, result))
                context_text = job.prompt if job.keep_transcript else None
            insert_message(
                connection,
                conversation_id=job.conversation_id,
                role="assistant",
                now=now,
                reply_to=job.user_message_id,
                parts=[part],
                context_text=context_text,
            )
