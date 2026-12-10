"""Immutable chat messages, durable send IDs, visits, and directional cursors."""

import json
import sqlite3
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from youjian.agent.interpret import ScheduledEvent
from youjian.models import (
    ApiError,
    ConversationVisit,
    MediaContent,
    MediaPart,
    Message,
    MessagePage,
    MessagePart,
    TextPart,
)
from youjian.storage.database import Database
from youjian.storage.media import save_media


def message_from_row(row: sqlite3.Row) -> Message:
    return Message(
        id=row["id"],
        role=row["role"],
        created_at=row["created_at"],
        reply_to_message_id=row["reply_to_message_id"],
        parts=json.loads(row["parts"]),
    )


def insert_message(
    connection: sqlite3.Connection,
    *,
    conversation_id: UUID,
    role: Literal["user", "assistant"],
    now: datetime,
    parts: list[MessagePart],
    reply_to: UUID | None = None,
    context_text: str | None = None,
) -> tuple[int, Message]:
    """Append a public message using the current transaction."""
    message = Message(
        id=uuid4(), role=role, created_at=now, parts=parts, reply_to_message_id=reply_to
    )
    cursor = connection.execute(
        """INSERT INTO messages
               (id, conversation_id, role, created_at, reply_to_message_id, context_text, parts)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            str(message.id),
            str(conversation_id),
            role,
            now.isoformat(),
            str(reply_to) if reply_to else None,
            context_text,
            json.dumps([part.model_dump(mode="json") for part in parts], ensure_ascii=False),
        ),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid, message


def _visit_from_row(row: sqlite3.Row) -> ConversationVisit:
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
            row = connection.execute("SELECT id FROM conversations WHERE singleton = 1").fetchone()
        return UUID(row["id"])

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
        order = "ASC" if after is not None else "DESC"
        with self.database.read() as connection:
            params: list[str | int] = [str(conversation_id)]
            boundary = ""
            if cursor is not None:
                sequence = self._cursor_sequence(connection, conversation_id, cursor, start)
                compare = ">" if after is not None else "<"
                boundary = f"AND sequence {compare} ?"
                params.append(sequence)
            params.append(limit + 1)
            rows = connection.execute(
                f"""SELECT * FROM messages WHERE conversation_id = ? {boundary}
                    ORDER BY sequence {order} LIMIT ?""",
                params,
            ).fetchall()

        page = rows[:limit]
        if after is None:
            page.reverse()
        items = [message_from_row(row) for row in page]
        return MessagePage(
            items=items,
            older_cursor=str(items[0].id) if items else None,
            newer_cursor=str(items[-1].id) if items else (cursor or start),
            has_more=len(rows) > limit,
        )

    @staticmethod
    def _cursor_sequence(
        connection: sqlite3.Connection, conversation_id: UUID, cursor: str, start: str
    ) -> int:
        if cursor == start:
            return 0
        row = connection.execute(
            "SELECT sequence FROM messages WHERE conversation_id = ? AND id = ?",
            (str(conversation_id), cursor),
        ).fetchone()
        if row is None:
            raise ApiError(400, "invalid_cursor", "消息游标已失效，请重新加载最近消息。")
        return row["sequence"]

    def replay_send(self, conversation_id: UUID, key: UUID, fingerprint: str) -> Message | None:
        """Return the original user message for a successful matching send."""
        with self.database.read() as connection:
            return self._replay_send(connection, conversation_id, key, fingerprint)

    @staticmethod
    def _replay_send(
        connection: sqlite3.Connection,
        conversation_id: UUID,
        key: UUID,
        fingerprint: str,
    ) -> Message | None:
        existing = connection.execute(
            """SELECT messages.*, sends.fingerprint FROM sends
               JOIN messages ON sends.message_id = messages.id
               WHERE sends.conversation_id = ? AND sends.idempotency_key = ?""",
            (str(conversation_id), str(key)),
        ).fetchone()
        if existing is None:
            return None
        _check_fingerprint(existing["fingerprint"], fingerprint)
        return message_from_row(existing)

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
        """Commit message, upload, send receipt, and reply job together."""
        with self.database.write() as connection:
            replay = self._replay_send(connection, conversation_id, key, fingerprint)
            if replay is not None:
                return replay

            parts: list[MessagePart] = []
            if audio is not None:
                parts.append(MediaPart(type="audio", media=save_media(connection, audio)))
            parts.append(TextPart(text=text))
            sequence, message = insert_message(
                connection, conversation_id=conversation_id, role="user", now=now, parts=parts
            )
            connection.execute(
                """INSERT INTO sends (conversation_id, idempotency_key, fingerprint, message_id)
                   VALUES (?, ?, ?, ?)""",
                (str(conversation_id), str(key), fingerprint, str(message.id)),
            )
            connection.execute(
                "INSERT INTO reply_jobs (message_sequence, timezone) VALUES (?, ?)",
                (sequence, timezone),
            )
        return message

    def replay_visit(self, conversation_id: UUID, key: UUID) -> ConversationVisit | None:
        """Return the exact receipt for a visit already committed."""
        with self.database.read() as connection:
            return self._replay_visit(connection, conversation_id, key)

    @staticmethod
    def _replay_visit(
        connection: sqlite3.Connection, conversation_id: UUID, key: UUID
    ) -> ConversationVisit | None:
        row = connection.execute(
            """SELECT id, created_at, greeting_message_id FROM visits
               WHERE conversation_id = ? AND idempotency_key = ?""",
            (str(conversation_id), str(key)),
        ).fetchone()
        return _visit_from_row(row) if row is not None else None

    def commit_visit(
        self,
        conversation_id: UUID,
        key: UUID,
        now: datetime,
        event: ScheduledEvent | None,
        *,
        parts: list[MessagePart],
        audio: MediaContent | None = None,
        context_text: str | None = None,
    ) -> ConversationVisit | None:
        """Commit the greeting and its claim, or retry after a concurrent send."""
        with self.database.write() as connection:
            replay = self._replay_visit(connection, conversation_id, key)
            if replay is not None:
                return replay

            if connection.execute("SELECT 1 FROM reply_jobs LIMIT 1").fetchone() is not None:
                return None

            greeting_succeeded = audio is not None or any(isinstance(p, TextPart) for p in parts)
            if event is not None and greeting_succeeded:
                claimed = connection.execute(
                    """UPDATE events SET greeted = 1
                       WHERE id = ? AND event_day = ? AND cancelled = 0 AND greeted = 0""",
                    (str(event.id), event.day.isoformat()),
                )
                if not claimed.rowcount:
                    return None

            if audio is not None:
                media_part = MediaPart(type="audio", media=save_media(connection, audio))
                parts = (
                    [p for p in parts if isinstance(p, TextPart)]
                    + [media_part]
                    + [p for p in parts if not isinstance(p, TextPart)]
                )

            greeting_id = None
            if parts:
                _, message = insert_message(
                    connection,
                    conversation_id=conversation_id,
                    role="assistant",
                    now=now,
                    parts=parts,
                    context_text=context_text,
                )
                if greeting_succeeded:
                    greeting_id = message.id

            visit = ConversationVisit(id=uuid4(), created_at=now, greeting_message_id=greeting_id)
            connection.execute(
                """INSERT INTO visits (conversation_id, idempotency_key, id, created_at,
                                       greeting_message_id) VALUES (?, ?, ?, ?, ?)""",
                (
                    str(conversation_id),
                    str(key),
                    str(visit.id),
                    now.isoformat(),
                    str(greeting_id) if greeting_id else None,
                ),
            )
        return visit
