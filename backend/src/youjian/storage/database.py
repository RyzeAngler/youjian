"""SQLite lifecycle and transaction boundaries for the single-user app."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    id TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS settings (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    document TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS avatar (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    mime_type TEXT NOT NULL,
    data BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS media (
    id TEXT NOT NULL UNIQUE,
    mime_type TEXT NOT NULL,
    data BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    created_at TEXT NOT NULL,
    reply_to_message_id TEXT REFERENCES messages(id),
    context_text TEXT,
    parts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS messages_by_conversation
ON messages (conversation_id, sequence);

CREATE TABLE IF NOT EXISTS sends (
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    idempotency_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    message_id TEXT NOT NULL REFERENCES messages(id),
    PRIMARY KEY (conversation_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS visits (
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    idempotency_key TEXT NOT NULL,
    id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    greeting_message_id TEXT REFERENCES messages(id),
    PRIMARY KEY (conversation_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT NOT NULL UNIQUE,
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('fact', 'preference')),
    fact TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    event_day TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0,
    greeted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reply_jobs (
    message_sequence INTEGER PRIMARY KEY REFERENCES messages(sequence),
    timezone TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    user_message_id TEXT NOT NULL REFERENCES messages(id),
    kind TEXT NOT NULL CHECK (kind IN ('audio', 'image', 'video')),
    prompt TEXT NOT NULL,
    voice_id TEXT,
    keep_transcript INTEGER NOT NULL DEFAULT 0,
    remote_id TEXT,
    remote_base_url TEXT,
    UNIQUE (user_message_id, kind)
);

CREATE INDEX IF NOT EXISTS media_jobs_by_kind ON media_jobs (kind, id);
"""


class Database:
    """Open independent short-lived connections to a local database."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "youjian.sqlite3"

    def initialize(self) -> None:
        """Create the schema and the durable singleton conversation."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.read() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
            connection.execute(
                "INSERT OR IGNORE INTO conversations (singleton, id) VALUES (1, ?)",
                (str(uuid4()),),
            )

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Open a connection and close it even when a request fails."""
        connection = sqlite3.connect(
            self.path, timeout=5, isolation_level=None, check_same_thread=False
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
        finally:
            connection.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """Serialize writes across each complete application transaction."""
        with self.read() as connection:
            connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection
