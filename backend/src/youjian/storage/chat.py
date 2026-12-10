"""Immutable chat messages, durable send IDs, visits, and directional cursors."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import Connection, RowMapping, select

from youjian.models import (
    ApiError,
    ConversationVisit,
    MediaContent,
    MediaPart,
    MemoryItem,
    Message,
    MessagePage,
    MessagePart,
    TextPart,
)
from youjian.models.chat import ChatLine
from youjian.storage.database import Database
from youjian.storage.media import save_media
from youjian.storage.memories import resolve_visit_events
from youjian.storage.pacing import (
    Pacing,
    ProactiveKind,
    read_pacing,
    record_proactive,
    record_user_message,
)
from youjian.storage.schema import conversations, messages, reply_jobs, sends, visits


def _visit_from_row(row: RowMapping) -> ConversationVisit:
    return ConversationVisit.model_validate(dict(row))


def _check_fingerprint(actual: str, expected: str) -> None:
    if actual != expected:
        raise ApiError(409, "idempotency_conflict", "这个发送标识已用于不同内容。")


class ChatStore:
    """Persist public chat state and the transactions exposed by the API."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def conversation_id(self) -> UUID:
        """Read the durable ID generated once for a fresh data directory."""
        with self.database.read() as connection:
            return UUID(
                connection.execute(
                    select(conversations.c.id).where(conversations.c.singleton == 1)
                ).scalar_one()
            )

    def require_conversation(self, conversation_id: UUID) -> None:
        """Reject unknown conversation paths before doing external work."""
        if conversation_id != self.conversation_id():
            raise ApiError(404, "not_found", "这个会话不存在。")

    def list_messages(
        self, conversation_id: UUID, before: str | None, after: str | None, limit: int
    ) -> MessagePage:
        """Read an adjacent page of messages in persistent commit order."""
        if before is not None and after is not None:
            raise ApiError(400, "invalid_cursor", "请分别读取历史消息和新增消息。")
        self.require_conversation(conversation_id)

        start = f"start:{conversation_id}"
        cursor = after or before
        with self.database.read() as connection:
            query = select(messages).where(messages.c.conversation_id == str(conversation_id))
            sequence_column = messages.c.sequence
            if cursor is not None:
                sequence = self._cursor_sequence(connection, conversation_id, cursor, start)
                query = query.where(
                    sequence_column > sequence if after is not None else sequence_column < sequence
                )
            order = sequence_column.asc() if after is not None else sequence_column.desc()
            rows = connection.execute(query.order_by(order).limit(limit + 1)).mappings().all()

        page = rows[:limit]
        if after is None:
            page.reverse()
        items = [self.database.transcripts.read_row(row).message for row in page]
        return MessagePage(
            items=items,
            older_cursor=str(items[0].id) if items else None,
            newer_cursor=str(items[-1].id) if items else (cursor or start),
            has_more=len(rows) > limit,
        )

    @staticmethod
    def _cursor_sequence(
        connection: Connection, conversation_id: UUID, cursor: str, start: str
    ) -> int:
        if cursor == start:
            return 0
        sequence = connection.scalar(
            select(messages.c.sequence).where(
                messages.c.conversation_id == str(conversation_id), messages.c.id == cursor
            )
        )
        if sequence is None:
            raise ApiError(400, "invalid_cursor", "消息游标已失效，请重新加载最近消息。")
        return sequence

    def replay_send(self, conversation_id: UUID, key: UUID, fingerprint: str) -> Message | None:
        """Return the original user message for a successful matching send."""
        with self.database.read() as connection:
            return self._replay_send(connection, conversation_id, key, fingerprint)

    def _replay_send(
        self,
        connection: Connection,
        conversation_id: UUID,
        key: UUID,
        fingerprint: str,
    ) -> Message | None:
        existing = (
            connection.execute(
                select(messages, sends.c.fingerprint)
                .join(sends, sends.c.message_id == messages.c.id)
                .where(
                    sends.c.conversation_id == str(conversation_id),
                    sends.c.idempotency_key == str(key),
                )
            )
            .mappings()
            .first()
        )
        if existing is None:
            return None
        _check_fingerprint(existing["fingerprint"], fingerprint)
        return self.database.transcripts.read_row(existing).message

    def accept_send(
        self,
        conversation_id: UUID,
        key: UUID,
        fingerprint: str,
        now: datetime,
        timezone: str,
        text: str,
        audio: MediaContent | None,
    ) -> Message:
        """Commit the new send, reply job, and pacing reset together."""
        with self.database.write() as connection:
            replay = self._replay_send(connection, conversation_id, key, fingerprint)
            if replay is not None:
                return replay

            parts: list[MessagePart] = []
            if audio is not None:
                parts.append(MediaPart(type="audio", media=save_media(connection, audio)))
            parts.append(TextPart(text=text))
            sequence, message = self.database.transcripts.append(
                connection,
                conversation_id=conversation_id,
                role="user",
                now=now,
                parts=parts,
                message_id=uuid5(conversation_id, f"send:{key}"),
            )
            record_user_message(connection, conversation_id, message)
            connection.execute(
                sends.insert().values(
                    conversation_id=str(conversation_id),
                    idempotency_key=str(key),
                    fingerprint=fingerprint,
                    message_id=str(message.id),
                )
            )
            connection.execute(
                reply_jobs.insert().values(message_sequence=sequence, timezone=timezone)
            )
        return message

    def replay_visit(self, conversation_id: UUID, key: UUID) -> ConversationVisit | None:
        """Return the exact receipt for a visit already committed."""
        with self.database.read() as connection:
            return self._replay_visit(connection, conversation_id, key)

    @staticmethod
    def _replay_visit(
        connection: Connection, conversation_id: UUID, key: UUID
    ) -> ConversationVisit | None:
        row = (
            connection.execute(
                select(visits.c.id, visits.c.created_at, visits.c.greeting_message_id).where(
                    visits.c.conversation_id == str(conversation_id),
                    visits.c.idempotency_key == str(key),
                )
            )
            .mappings()
            .first()
        )
        return _visit_from_row(row) if row is not None else None

    def visit_context(self, conversation_id: UUID, limit: int = 6) -> tuple[list[ChatLine], int]:
        """Pair the model's input with a version the visit transaction can recheck."""
        with self.database.read() as connection:
            version = self.database.transcripts.committed_end(connection, conversation_id)
            rows = (
                connection.execute(
                    select(messages)
                    .where(messages.c.conversation_id == str(conversation_id))
                    .order_by(messages.c.sequence.desc())
                    .limit(limit)
                )
                .mappings()
                .all()
            )
        entries = (self.database.transcripts.read_row(row) for row in reversed(rows))
        return [line for entry in entries if (line := entry.chat_line())], version

    def pacing(self, conversation_id: UUID) -> Pacing:
        """Read the current cooldown and trigger state."""
        with self.database.read() as connection:
            return read_pacing(connection, conversation_id)

    def commit_visit(
        self,
        conversation_id: UUID,
        key: UUID,
        now: datetime,
        *,
        context_version: int,
        expected_events: Sequence[MemoryItem] | None = (),
        resolved_event_ids: Sequence[UUID] = (),
        parts: list[MessagePart],
        audio: MediaContent | None = None,
        context_text: str | None = None,
        expected_pacing: Pacing | None = None,
    ) -> ConversationVisit | None:
        """Commit the greeting and its claim, or retry after a concurrent send."""
        with self.database.write() as connection:
            replay = self._replay_visit(connection, conversation_id, key)
            if replay is not None:
                return replay

            if not self._claim_greeting(
                connection,
                conversation_id,
                now,
                context_version,
                expected_pacing,
                expected_events,
                resolved_event_ids,
            ):
                return None

            greeting_id = None
            if parts or audio is not None:
                message = self._append_greeting(
                    connection,
                    conversation_id,
                    now,
                    parts,
                    audio=audio,
                    context_text=context_text,
                    message_id=uuid5(conversation_id, f"visit:{key}"),
                )
                if audio is not None or any(isinstance(p, TextPart) for p in parts):
                    greeting_id = message.id
                    record_proactive(connection, conversation_id, "event", now)

            visit = ConversationVisit(id=uuid4(), created_at=now, greeting_message_id=greeting_id)
            connection.execute(
                visits.insert().values(
                    conversation_id=str(conversation_id),
                    idempotency_key=str(key),
                    id=str(visit.id),
                    created_at=now.isoformat(),
                    greeting_message_id=str(greeting_id) if greeting_id else None,
                )
            )
        return visit

    def commit_proactive(
        self,
        conversation_id: UUID,
        now: datetime,
        kind: ProactiveKind,
        *,
        context_version: int,
        expected_pacing: Pacing,
        expected_events: Sequence[MemoryItem],
        resolved_event_ids: Sequence[UUID],
        parts: list[MessagePart],
        audio: MediaContent | None,
        photo: MediaContent | None,
        context_text: str | None,
    ) -> Message | None:
        """Atomically claim the candidate, publish its message, and count the send."""
        with self.database.write() as connection:
            if not self._claim_greeting(
                connection,
                conversation_id,
                now,
                context_version,
                expected_pacing,
                expected_events,
                resolved_event_ids,
            ):
                return None
            if not any(isinstance(part, TextPart) for part in parts) and audio is None:
                return None

            created_at = now
            if kind == "event":
                scheduled = [
                    item.follow_up_after
                    for item in expected_events
                    if item.id in resolved_event_ids and item.follow_up_after is not None
                ]
                if scheduled:
                    # Keep the scheduled follow-up time without moving backward in the chat.
                    latest = (
                        connection.execute(
                            select(messages)
                            .where(messages.c.conversation_id == str(conversation_id))
                            .order_by(messages.c.sequence.desc())
                            .limit(1)
                        )
                        .mappings()
                        .first()
                    )
                    created_at = max(scheduled)
                    if latest is not None:
                        previous = self.database.transcripts.read_row(latest).message.created_at
                        created_at = min(now, max(created_at, previous))
            message = self._append_greeting(
                connection,
                conversation_id,
                created_at,
                parts,
                audio=audio,
                photo=photo,
                context_text=context_text,
            )
            record_proactive(connection, conversation_id, kind, now)
            return message

    def _claim_greeting(
        self,
        connection: Connection,
        conversation_id: UUID,
        now: datetime,
        context_version: int,
        expected_pacing: Pacing | None,
        expected_events: Sequence[MemoryItem] | None,
        resolved_event_ids: Sequence[UUID],
    ) -> bool:
        if self.database.transcripts.committed_end(connection, conversation_id) != context_version:
            return False
        if (
            expected_pacing is not None
            and read_pacing(connection, conversation_id) != expected_pacing
        ):
            return False
        return expected_events is None or resolve_visit_events(
            connection, expected_events, resolved_event_ids, now
        )

    def _append_greeting(
        self,
        connection: Connection,
        conversation_id: UUID,
        now: datetime,
        parts: list[MessagePart],
        *,
        audio: MediaContent | None = None,
        photo: MediaContent | None = None,
        context_text: str | None = None,
        message_id: UUID | None = None,
    ) -> Message:
        attachments: list[MessagePart] = []
        if audio is not None:
            attachments.append(MediaPart(type="audio", media=save_media(connection, audio)))
        if photo is not None:
            attachments.append(MediaPart(type="image", media=save_media(connection, photo)))
        _, message = self.database.transcripts.append(
            connection,
            conversation_id=conversation_id,
            role="assistant",
            now=now,
            parts=[p for p in parts if isinstance(p, TextPart)]
            + attachments
            + [p for p in parts if not isinstance(p, TextPart)],
            context_text=context_text,
            message_id=message_id,
        )
        return message
