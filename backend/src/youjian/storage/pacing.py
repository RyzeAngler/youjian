"""Conversation pacing state updated alongside the message transactions."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import Connection, select

from youjian.models import Message
from youjian.storage.schema import conversation_pacing, visits
from youjian.storage.transcript import Transcripts

ProactiveKind = Literal["event", "emotion", "life"]
_p = conversation_pacing.c
_DAILY_TIMESTAMPS = {"emotion": _p.last_emotion_follow_up_at, "life": _p.last_life_slice_at}


@dataclass(frozen=True)
class Pacing:
    last_user_message_id: UUID | None
    last_user_message_at: datetime | None
    last_proactive_at: datetime | None
    unanswered_proactive_count: int
    last_emotion_tag: str
    last_emotion_follow_up_at: datetime | None
    last_life_slice_at: datetime | None


def _instant(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


def read_pacing(connection: Connection, conversation_id: UUID) -> Pacing:
    """Read one snapshot to check again when publishing generated content."""
    row = (
        connection.execute(
            select(conversation_pacing).where(_p.conversation_id == str(conversation_id))
        )
        .mappings()
        .one()
    )
    user_id = row["last_user_message_id"]
    return Pacing(
        last_user_message_id=UUID(user_id) if user_id else None,
        last_user_message_at=_read_time(row["last_user_message_at"]),
        last_proactive_at=_read_time(row["last_proactive_at"]),
        unanswered_proactive_count=row["unanswered_proactive_count"],
        last_emotion_tag=row["last_emotion_tag"],
        last_emotion_follow_up_at=_read_time(row["last_emotion_follow_up_at"]),
        last_life_slice_at=_read_time(row["last_life_slice_at"]),
    )


def _read_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def initialize_pacing(
    connection: Connection, transcripts: Transcripts, conversation_id: UUID, committed_end: int
) -> None:
    """Seed an older installation from committed sends and successful visit receipts."""
    if connection.scalar(
        select(_p.conversation_id).where(_p.conversation_id == str(conversation_id))
    ):
        return
    greetings = set(
        connection.scalars(
            select(visits.c.greeting_message_id).where(
                visits.c.conversation_id == str(conversation_id),
                visits.c.greeting_message_id.is_not(None),
            )
        )
    )
    last_user = None
    last_proactive = None
    unanswered = 0
    for entry in transcripts.history(conversation_id, committed_end):
        message = entry.message
        if message.role == "user":
            last_user = message
            unanswered = 0
        elif str(message.id) in greetings:
            last_proactive = message.created_at
            unanswered += 1
    connection.execute(
        conversation_pacing.insert().values(
            conversation_id=str(conversation_id),
            last_user_message_id=str(last_user.id) if last_user else None,
            last_user_message_at=_instant(last_user.created_at) if last_user else None,
            last_proactive_at=_instant(last_proactive) if last_proactive else None,
            unanswered_proactive_count=unanswered,
        )
    )


def record_user_message(connection: Connection, conversation_id: UUID, message: Message) -> None:
    """Reset unanswered follow-ups in the same write as the newly accepted send."""
    connection.execute(
        conversation_pacing.update()
        .where(_p.conversation_id == str(conversation_id))
        .values(
            last_user_message_id=str(message.id),
            last_user_message_at=_instant(message.created_at),
            unanswered_proactive_count=0,
            last_emotion_tag="neutral",
        )
    )


def record_emotion(
    connection: Connection, conversation_id: UUID, user_message_id: UUID, emotion_tag: str
) -> None:
    """Ignore the mood of a reply that completed after a newer user send."""
    connection.execute(
        conversation_pacing.update()
        .where(
            _p.conversation_id == str(conversation_id),
            _p.last_user_message_id == str(user_message_id),
        )
        .values(last_emotion_tag=emotion_tag)
    )


def record_proactive(
    connection: Connection, conversation_id: UUID, kind: ProactiveKind, at: datetime
) -> None:
    """Count a successfully committed message and remember its real send time."""
    timestamp = _instant(at)
    values = {
        _p.last_proactive_at: timestamp,
        _p.unanswered_proactive_count: _p.unanswered_proactive_count + 1,
    }
    if kind in _DAILY_TIMESTAMPS:
        values[_DAILY_TIMESTAMPS[kind]] = timestamp
    connection.execute(
        conversation_pacing.update()
        .where(_p.conversation_id == str(conversation_id))
        .values(values)
    )
