"""Connection lifecycle and transaction boundaries for the single-user application."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import URL, Column, Connection, Text, create_engine, event, inspect, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.pool import ConnectionPoolEntry, NullPool
from sqlglot import exp

from youjian.storage.memories import import_legacy_memories
from youjian.storage.pacing import initialize_pacing
from youjian.storage.schema import (
    conversations,
    deferred_visual_replies,
    media_jobs,
    memory_records,
    metadata,
)
from youjian.storage.transcript import Transcripts


def _pragma(option: str, value: str) -> str:
    assignment = exp.EQ(this=exp.var(option), expression=exp.var(value))
    return exp.Pragma(this=assignment).sql(dialect="sqlite")


# SQLite's DBAPI has no connection option for WAL or foreign keys in Python 3.11.
# Only these driver controls use SQLite syntax trees. Data access uses SQLAlchemy.
_ENABLE_FOREIGN_KEYS = _pragma("foreign_keys", "ON")
_ENABLE_WAL = _pragma("journal_mode", "WAL")
_READ_TRANSACTION = exp.Transaction().sql(dialect="sqlite")
_WRITE_TRANSACTION = exp.Transaction(this="IMMEDIATE").sql(dialect="sqlite")


class Database:
    """Open independent short-lived connections to a local database."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "youjian.sqlite3"
        self.transcripts = Transcripts(data_dir)
        self.engine = create_engine(
            URL.create("sqlite+pysqlite", database=str(self.path)),
            connect_args={"timeout": 5, "isolation_level": None, "check_same_thread": False},
            poolclass=NullPool,
            hide_parameters=True,
        )
        event.listen(self.engine, "connect", self._configure_connection)
        event.listen(self.engine, "begin", self._begin)

    @staticmethod
    def _configure_connection(driver: sqlite3.Connection, record: ConnectionPoolEntry) -> None:
        with closing(driver.cursor()) as cursor:
            cursor.execute(_ENABLE_FOREIGN_KEYS)

    @staticmethod
    def _begin(connection: Connection) -> None:
        write = connection.get_execution_options().get("youjian_write", False)
        connection.exec_driver_sql(_WRITE_TRANSACTION if write else _READ_TRANSACTION)

    def initialize(self) -> None:
        """Initialize once per startup under the application's data directory lock."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(self.engine.raw_connection()) as driver, closing(driver.cursor()) as cursor:
            cursor.execute(_ENABLE_WAL)
        with self.write() as connection:
            inspector = inspect(connection)
            import_memories = not inspector.has_table(memory_records.name)
            migrations = Operations(MigrationContext.configure(connection))
            if inspector.has_table("deferred_video_replies") and not inspector.has_table(
                deferred_visual_replies.name
            ):
                migrations.rename_table("deferred_video_replies", deferred_visual_replies.name)
            metadata.create_all(connection)
            if media_jobs.c.framing.name not in {
                col["name"] for col in inspect(connection).get_columns(media_jobs.name)
            }:
                migrations.add_column(media_jobs.name, Column("framing", Text))
            self.transcripts.migrate(connection)
            # create_all skips indexes when the table already exists in an earlier file.
            for table in metadata.tables.values():
                for index in table.indexes:
                    index.create(connection, checkfirst=True)
            connection.execute(
                insert(conversations).values(singleton=1, id=str(uuid4())).on_conflict_do_nothing()
            )
            conversation_id = UUID(
                connection.scalar(select(conversations.c.id).where(conversations.c.singleton == 1))
            )
            committed_end = self.transcripts.committed_end(connection, conversation_id)
            self.transcripts.recover(conversation_id, committed_end)
            initialize_pacing(connection, self.transcripts, conversation_id, committed_end)
            if import_memories:
                import_legacy_memories(connection)

    @contextmanager
    def read(self) -> Iterator[Connection]:
        """Keep all reads in this scope on one consistent snapshot."""
        with self.engine.connect() as connection, connection.begin():
            yield connection

    @contextmanager
    def write(self) -> Iterator[Connection]:
        """Reserve SQLite's writer slot before reading state for a mutation."""
        with self.engine.connect() as connection:
            connection.execution_options(youjian_write=True)
            with connection.begin():
                yield connection
