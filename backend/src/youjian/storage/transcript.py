"""Append-only JSON Lines transcripts. SQLite commits only the offsets into these files."""

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, Connection, Integer, MetaData, RowMapping, Table, inspect, select

from youjian.models import MediaPart, Message, MessagePart, Schema, TextPart
from youjian.models.chat import ChatLine
from youjian.observability import event
from youjian.storage.schema import messages


class TranscriptEntry(Schema):
    sequence: int
    message: Message
    context_text: str | None = None

    def chat_line(self) -> ChatLine | None:
        snippets: list[str] = []
        for part in self.message.parts:
            if isinstance(part, TextPart):
                snippets.append(part.text)
            elif isinstance(part, MediaPart) and part.type in {"image", "video"}:
                snippets.append("[发送了照片]" if part.type == "image" else "[发送了视频]")
        content = self.context_text or "\n".join(snippets)
        return {"role": self.message.role, "content": content} if content else None


class Transcripts:
    def __init__(self, data_dir: Path) -> None:
        self.root = data_dir / "conversations"

    def path(self, conversation_id: UUID) -> Path:
        return self.root / str(conversation_id) / "messages.jsonl"

    @staticmethod
    def committed_end(connection: Connection, conversation_id: UUID) -> int:
        end = connection.scalar(
            select(messages.c.file_offset + messages.c.byte_count)
            .where(messages.c.conversation_id == str(conversation_id))
            .order_by(messages.c.sequence.desc())
            .limit(1)
        )
        return end or 0

    def recover(self, conversation_id: UUID, committed_end: int) -> None:
        """Remove only an uncommitted tail. Never pad a lost or truncated transcript."""
        path = self.path(conversation_id)
        if not path.exists() and committed_end == 0:
            return
        size = path.stat().st_size
        if size < committed_end:
            event("storage.transcript.incomplete", level=logging.ERROR)
            raise OSError("Committed transcript is incomplete")
        if size > committed_end:
            with path.open("r+b") as stream:
                stream.truncate(committed_end)
            event(
                "storage.transcript.tail_recovered",
                level=logging.WARNING,
                bytes_removed=size - committed_end,
            )

    def _write(self, conversation_id: UUID, offset: int, entry: TranscriptEntry) -> int:
        path = self.path(conversation_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.recover(conversation_id, offset)
        created = not path.exists()
        if created:
            path.touch(mode=0o600)
        encoded = (entry.model_dump_json() + "\n").encode()
        with path.open("ab") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if created and os.name == "posix":
            # Publish the new file and its directory entries before SQLite can commit a pointer.
            for directory in (path.parent, self.root, self.root.parent):
                fd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        return len(encoded)

    def append(
        self,
        connection: Connection,
        *,
        conversation_id: UUID,
        role: Literal["user", "assistant"],
        now: datetime,
        parts: list[MessagePart],
        reply_to: UUID | None = None,
        context_text: str | None = None,
        message_id: UUID | None = None,
    ) -> tuple[int, Message]:
        """Caller holds BEGIN IMMEDIATE until all related receipts and jobs are committed."""
        message = Message(
            id=message_id or uuid4(),
            role=role,
            created_at=now,
            parts=parts,
            reply_to_message_id=reply_to,
        )
        offset = self.committed_end(connection, conversation_id)
        result = connection.execute(
            messages.insert().values(
                id=str(message.id),
                conversation_id=str(conversation_id),
                file_offset=offset,
                byte_count=0,
            )
        )
        sequence = result.inserted_primary_key.sequence
        length = self._write(
            conversation_id,
            offset,
            TranscriptEntry(sequence=sequence, message=message, context_text=context_text),
        )
        connection.execute(
            messages.update().where(messages.c.sequence == sequence).values(byte_count=length)
        )
        return sequence, message

    def read_row(self, row: RowMapping) -> TranscriptEntry:
        path = self.path(UUID(row["conversation_id"]))
        with path.open("rb") as stream:
            stream.seek(row["file_offset"])
            record = TranscriptEntry.model_validate_json(stream.read(row["byte_count"]))
        if record.sequence != row["sequence"] or str(record.message.id) != row["id"]:
            raise OSError("Transcript and committed index disagree")
        return record

    def history(self, conversation_id: UUID, committed_end: int) -> list[TranscriptEntry]:
        """Read an immutable snapshot directly from the local conversation file."""
        if not committed_end:
            return []
        with self.path(conversation_id).open("rb") as stream:
            data = stream.read(committed_end)
        if len(data) != committed_end or not data.endswith(b"\n"):
            raise OSError("Committed transcript is incomplete")
        return [TranscriptEntry.model_validate_json(line) for line in data.splitlines()]

    def migrate(self, connection: Connection) -> None:
        """Export pre-file message bodies, keeping the original IDs, sequence and foreign keys."""
        columns = {field["name"] for field in inspect(connection).get_columns(messages.name)}
        if "parts" not in columns:
            return
        old = Table(messages.name, MetaData(), autoload_with=connection)
        ddl = Operations(MigrationContext.configure(connection))
        for name in ("file_offset", "byte_count"):
            ddl.add_column(messages.name, Column(name, Integer, nullable=False, server_default="0"))
        ends: dict[UUID, int] = {}
        migrated = 0
        for row in connection.execute(select(old).order_by(old.c.sequence)).mappings():
            conversation_id = UUID(row["conversation_id"])
            message = Message(
                id=row["id"],
                role=row["role"],
                created_at=row["created_at"],
                reply_to_message_id=row["reply_to_message_id"],
                parts=json.loads(row["parts"]),
            )
            entry = TranscriptEntry(
                sequence=row["sequence"], message=message, context_text=row["context_text"]
            )
            offset = ends.get(conversation_id, 0)
            length = self._write(conversation_id, offset, entry)
            ends[conversation_id] = offset + length
            connection.execute(
                messages.update()
                .where(messages.c.sequence == row["sequence"])
                .values(file_offset=offset, byte_count=length)
            )
            migrated += 1
        for name in ("role", "created_at", "reply_to_message_id", "context_text", "parts"):
            ddl.drop_column(messages.name, name)
        event("storage.transcript.exported", message_count=migrated, conversation_count=len(ends))
