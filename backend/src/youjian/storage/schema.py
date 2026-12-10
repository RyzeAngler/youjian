"""SQLAlchemy Core schema for the local SQLite store."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    and_,
    column,
    or_,
)

metadata = MetaData()


def _singleton() -> Column:
    return Column("singleton", Integer, primary_key=True)


conversations = Table(
    "conversations",
    metadata,
    _singleton(),
    Column("id", Text, nullable=False, unique=True),
)
conversation_pacing = Table(
    "conversation_pacing",
    metadata,
    Column("conversation_id", ForeignKey(conversations.c.id), primary_key=True),
    Column("last_user_message_id", Text),
    Column("last_user_message_at", Text),
    Column("last_proactive_at", Text),
    Column("unanswered_proactive_count", Integer, nullable=False, server_default="0"),
    Column("last_emotion_tag", Text, nullable=False, server_default="neutral"),
    Column("last_emotion_follow_up_at", Text),
    Column("last_life_slice_at", Text),
)
settings = Table("settings", metadata, _singleton(), Column("document", Text, nullable=False))
avatar = Table(
    "avatar",
    metadata,
    _singleton(),
    Column("mime_type", Text, nullable=False),
    Column("data", LargeBinary, nullable=False),
)
for table in (conversations, settings, avatar):
    table.append_constraint(CheckConstraint(table.c.singleton == 1))

media = Table(
    "media",
    metadata,
    Column("id", Text, nullable=False, unique=True),
    Column("mime_type", Text, nullable=False),
    Column("data", LargeBinary, nullable=False),
)
messages = Table(
    "messages",
    metadata,
    Column("sequence", Integer, primary_key=True),
    Column("id", Text, nullable=False, unique=True),
    Column("conversation_id", ForeignKey(conversations.c.id), nullable=False),
    Column("file_offset", Integer, nullable=False),
    Column("byte_count", Integer, nullable=False),
    sqlite_autoincrement=True,
)
Index("messages_by_conversation", messages.c.conversation_id, messages.c.sequence)
sends = Table(
    "sends",
    metadata,
    Column("conversation_id", ForeignKey(conversations.c.id), primary_key=True),
    Column("idempotency_key", Text, primary_key=True),
    Column("fingerprint", Text, nullable=False),
    Column("message_id", ForeignKey(messages.c.id), nullable=False),
)
visits = Table(
    "visits",
    metadata,
    Column("conversation_id", ForeignKey(conversations.c.id), primary_key=True),
    Column("idempotency_key", Text, primary_key=True),
    Column("id", Text, nullable=False, unique=True),
    Column("created_at", Text, nullable=False),
    Column("greeting_message_id", ForeignKey(messages.c.id)),
)
reply_jobs = Table(
    "reply_jobs",
    metadata,
    Column("message_sequence", ForeignKey(messages.c.sequence), primary_key=True),
    Column("timezone", Text, nullable=False),
)
memory_jobs = Table(
    "memory_jobs",
    metadata,
    Column("message_sequence", ForeignKey(messages.c.sequence), primary_key=True),
    Column("timezone", Text, nullable=False),
)
reply_bursts = Table(
    "reply_bursts",
    metadata,
    Column("message_sequence", ForeignKey(messages.c.sequence), primary_key=True),
    Column("bubbles", Text, nullable=False),
    Column("next_number", Integer, nullable=False),
    Column("last_number", Integer, nullable=False),
    Column("available_at", Text, nullable=False),
    Column("audio_pending", Integer, nullable=False),
    Column("audio_parts", Text),
)
media_jobs = Table(
    "media_jobs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("conversation_id", ForeignKey(conversations.c.id), nullable=False),
    Column("user_message_id", ForeignKey(messages.c.id), nullable=False),
    Column("kind", Text, nullable=False),
    Column("prompt", Text, nullable=False),
    Column("keep_transcript", Integer, nullable=False, server_default="0"),
    Column("remote_id", Text),
    Column("remote_base_url", Text),
    Column("framing", Text),
    CheckConstraint(column("kind").in_(["audio", "image", "video"])),
    UniqueConstraint("user_message_id", "kind"),
    sqlite_autoincrement=True,
)
Index("media_jobs_by_kind", media_jobs.c.kind, media_jobs.c.id)
turn_portraits = Table(
    "turn_portraits",
    metadata,
    Column("user_message_id", ForeignKey(messages.c.id), primary_key=True),
    Column("mime_type", Text, nullable=False),
    Column("data", LargeBinary, nullable=False),
)
deferred_visual_replies = Table(
    "deferred_visual_replies",
    metadata,
    Column("user_message_id", ForeignKey(messages.c.id), primary_key=True),
    Column("parts", Text, nullable=False),
    Column("requests", Text, nullable=False),
)
memory_records = Table(
    "memory_records",
    metadata,
    Column("id", Text, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("fact", Text, nullable=False),
    Column("event_at", Text),
    Column("follow_up_after", Text),
    Column("status", Text),
    Column("updated_at", Text, nullable=False),
    Column("invalidated_at", Text),
)
m = memory_records.c
memory_records.append_constraint(CheckConstraint(m.kind.in_(["fact", "preference", "event"])))
memory_records.append_constraint(CheckConstraint(m.status.in_(["pending", "followed_up"])))
memory_records.append_constraint(
    CheckConstraint(
        or_(
            and_(
                m.kind == "event",
                m.event_at.is_not(None),
                m.follow_up_after.is_not(None),
                m.status.is_not(None),
                m.follow_up_after > m.event_at,
            ),
            and_(
                m.kind != "event",
                m.event_at.is_(None),
                m.follow_up_after.is_(None),
                m.status.is_(None),
            ),
        )
    )
)
pending_event = and_(m.kind == "event", m.status == "pending", m.invalidated_at.is_(None))
Index("memory_records_due", m.follow_up_after, m.id, sqlite_where=pending_event)
