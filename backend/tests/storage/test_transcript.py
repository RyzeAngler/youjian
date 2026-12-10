"""The file log and SQL receipts must tell the same story after retries and migration."""

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    CheckConstraint,
    Column,
    Connection,
    ForeignKey,
    Integer,
    MetaData,
    Table,
    Text,
    event,
    func,
    inspect,
    select,
)
from sqlalchemy.exc import IntegrityError, OperationalError

from youjian.models import TextPart
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore
from youjian.storage.schema import conversations, messages, reply_jobs, sends, settings

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


def test_send_rolls_back_partial_publish_and_restart_discards_uncommitted_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    key = uuid4()
    append = database.transcripts.append

    def fail_after_append(conn, **kwargs):
        append(conn, **kwargs)
        conn.execute(reply_jobs.insert().values(message_sequence=-1, timezone="UTC"))

    with monkeypatch.context() as patch:
        patch.setattr(database.transcripts, "append", fail_after_append)
        with pytest.raises(IntegrityError):
            chat.accept_send(conversation, key, "same", NOW, "Asia/Shanghai", "一条消息", None)
    assert chat.list_messages(conversation, None, None, 20).items == []
    assert chat.replay_send(conversation, key, "same") is None
    path = database.transcripts.path(conversation)
    assert "一条消息" in path.read_text()

    reopened = Database(tmp_path)
    reopened.initialize()
    assert path.read_bytes() == b""
    chat = ChatStore(reopened)
    sent = chat.accept_send(conversation, key, "same", NOW, "Asia/Shanghai", "一条消息", None)
    assert sent == chat.accept_send(
        conversation, key, "same", NOW, "Asia/Shanghai", "一条消息", None
    )
    assert [json.loads(line)["message"]["id"] for line in path.read_text().splitlines()] == [
        str(sent.id)
    ]


def test_migration_preserves_ids_order_transcripts_receipt_and_queued_reply(tmp_path: Path) -> None:
    conversation, user, assistant, key = (uuid4() for _ in range(4))
    database = Database(tmp_path)
    old = MetaData()
    conversations.to_metadata(old)
    Table(
        "messages",
        old,
        Column("sequence", Integer, primary_key=True),
        Column("id", Text, nullable=False, unique=True),
        Column("conversation_id", ForeignKey("conversations.id"), nullable=False),
        Column(
            "role",
            Text,
            CheckConstraint(Column("role", Text).in_(["user", "assistant"])),
            nullable=False,
        ),
        Column("created_at", Text, nullable=False),
        Column("context_text", Text),
        Column("parts", Text, nullable=False),
        sqlite_autoincrement=True,
    )
    reply_jobs.to_metadata(old)
    sends.to_metadata(old)
    recording = {"id": str(uuid4()), "url": "/api/v1/media/example", "mime_type": "audio/wav"}
    with database.write() as conn:
        old.create_all(conn)
        # SQLite stored the legacy self-reference on the column, not as a table constraint.
        migration = Operations(MigrationContext.configure(conn))
        migration.add_column(
            "messages",
            Column("reply_to_message_id", Text, ForeignKey("messages.id")),
            inline_references=True,
        )
        legacy_messages = Table("messages", MetaData(), autoload_with=conn)
        conn.execute(conversations.insert().values(singleton=1, id=str(conversation)))
        conn.execute(
            legacy_messages.insert(),
            [
                dict(
                    sequence=3,
                    id=str(user),
                    conversation_id=str(conversation),
                    role="user",
                    created_at=NOW.isoformat(),
                    reply_to_message_id=None,
                    context_text=None,
                    parts=json.dumps([{"type": "text", "text": "旧库\n换行消息"}]),
                ),
                dict(
                    sequence=8,
                    id=str(assistant),
                    conversation_id=str(conversation),
                    role="assistant",
                    created_at=NOW.isoformat(),
                    reply_to_message_id=str(user),
                    context_text="旧的语音稿",
                    parts=json.dumps([{"type": "audio", "media": recording}]),
                ),
            ],
        )
        conn.execute(reply_jobs.insert().values(message_sequence=3, timezone="Asia/Shanghai"))
        conn.execute(
            sends.insert().values(
                conversation_id=str(conversation),
                idempotency_key=str(key),
                fingerprint="old",
                message_id=str(user),
            )
        )
    database.initialize()
    database.initialize()
    chat, jobs = ChatStore(database), JobStore(database)
    assert chat.conversation_id() == conversation
    public = chat.list_messages(conversation, None, None, 20)
    assert [message.id for message in public.items] == [user, assistant]
    assert public.items[0].parts == [TextPart(text="旧库\n换行消息")]
    assert chat.list_messages(conversation, str(assistant), None, 1).items == [public.items[0]]
    assert chat.replay_send(conversation, key, "old") == public.items[0]
    pending = jobs.next_reply()
    assert pending is not None and pending.sequence == 3
    assert jobs.turn_context(pending)[-1]["content"] == "旧的语音稿"
    with database.read() as conn:
        fields = {row["name"] for row in inspect(conn).get_columns(messages.name)}
        assert "messages_by_conversation" in {
            index["name"] for index in inspect(conn).get_indexes("messages")
        }
        assert fields == {"file_offset", "byte_count", "sequence", "id", "conversation_id"}
        assert (
            conn.scalar(
                select(func.count()).select_from(
                    func.pragma_foreign_key_check().table_valued("table")
                )
            )
            == 0
        )
    lines = database.transcripts.path(conversation).read_text().splitlines()
    assert [json.loads(line)["sequence"] for line in lines] == [3, 8]


def test_context_caps_raw_messages_and_orders_late_replies_before_next_turn(tmp_path: Path) -> None:
    database = Database(tmp_path)
    database.initialize()
    chat, jobs = ChatStore(database), JobStore(database)
    conversation = chat.conversation_id()
    for n in range(12):
        chat.accept_send(conversation, uuid4(), str(n), NOW, "UTC", f"问{n}", None)
    for n in range(11):
        job = jobs.next_reply()
        assert job is not None
        jobs.finish_reply(job, now=NOW, parts=[TextPart(text=f"答{n}")], requests=[])
    job = jobs.next_reply()
    assert job is not None and job.text == "问11"
    history, last_message_at = jobs.chat_context(job)
    assert last_message_at == NOW
    assert [line["content"] for line in history] == [
        "答1",
        *[value for n in range(2, 11) for value in (f"问{n}", f"答{n}")],
    ]
    assert [line["content"] for line in chat.visit_context(conversation)[0]] == [
        f"答{n}" for n in range(5, 11)
    ]
    extraction = jobs.next_memory()
    assert extraction is not None and extraction.text == "问0"
    applied: list[UUID] = []

    def fail_after_write(conn: Connection) -> None:
        Table("partial_extraction", MetaData(), Column("id", Text)).create(conn)
        raise RuntimeError("interrupted memory commit")

    with pytest.raises(RuntimeError, match="interrupted memory commit"):
        jobs.finish_memory(extraction, fail_after_write)
    assert jobs.next_memory() == extraction
    with database.read() as conn:
        assert not inspect(conn).has_table("partial_extraction")
    jobs.finish_memory(extraction, lambda _: applied.append(extraction.message.id))
    jobs.finish_memory(extraction, lambda _: applied.append(extraction.message.id))
    assert applied == [extraction.message.id]


def test_visit_rechecks_context_and_can_commit_while_a_user_reply_is_pending(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    _, old = chat.visit_context(conversation)
    chat.accept_send(conversation, uuid4(), "unique", NOW, "UTC", "我已经说过结果啦。", None)
    visit_key = uuid4()
    assert (
        chat.commit_visit(
            conversation, visit_key, NOW, context_version=old, parts=[TextPart(text="面试怎么样？")]
        )
        is None
    )
    recent, fresh = chat.visit_context(conversation)
    assert recent[-1]["content"] == "我已经说过结果啦。"
    receipt = chat.commit_visit(conversation, visit_key, NOW, context_version=fresh, parts=[])
    assert receipt is not None and receipt.greeting_message_id is None
    assert chat.replay_visit(conversation, visit_key) == receipt
    assert len(chat.list_messages(conversation, None, None, 20).items) == 1


def test_wal_reader_keeps_snapshot_while_another_connection_commits(tmp_path: Path) -> None:
    db = Database(tmp_path)
    db.initialize()
    document = select(settings.c.document).where(settings.c.singleton == 1)
    with db.read() as reader:
        assert reader.scalar(document) is None
        with db.write() as writer:
            writer.execute(settings.insert().values(singleton=1, document="{}"))
        assert reader.scalar(document) is None
    with db.read() as fresh:
        assert fresh.scalar(document) == "{}"


def test_writer_reserves_slot_before_reading_and_releases_it_on_exit(tmp_path: Path) -> None:
    db = Database(tmp_path)
    db.initialize()
    contender = Database(tmp_path)

    @event.listens_for(contender.engine, "do_connect")
    def no_wait(dialect, record, args, options):
        options["timeout"] = 0

    with db.write():
        with pytest.raises(OperationalError, match="locked"), contender.write():
            pytest.fail("a second writer entered the reserved transaction")
    with contender.write() as writer:
        writer.execute(settings.insert().values(singleton=1, document="{}"))
