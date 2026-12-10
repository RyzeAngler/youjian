"""Store current facts and the scheduling state behind visit greetings."""

import sqlite3
from datetime import date, datetime
from uuid import UUID, uuid4

from youjian.agent.interpret import EventChange, MemoryChange, RememberedFact, ScheduledEvent
from youjian.models import MemoryItem
from youjian.storage.database import Database


def update_memories(
    connection: sqlite3.Connection,
    changes: list[MemoryChange],
    updated_at: datetime,
) -> None:
    """Apply topic-level corrections in the same transaction as the turn."""
    for change in changes:
        if change.operation == "delete":
            connection.execute("DELETE FROM memories WHERE key = ?", (change.key,))
            continue
        connection.execute(
            """INSERT INTO memories (id, key, kind, fact, updated_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (key) DO UPDATE SET
                   kind = excluded.kind, fact = excluded.fact, updated_at = excluded.updated_at
               WHERE kind != excluded.kind OR fact != excluded.fact""",
            (str(uuid4()), change.key, change.kind, change.fact, updated_at.isoformat()),
        )


def update_event(
    connection: sqlite3.Connection,
    change: EventChange,
    updated_at: datetime,
) -> None:
    """Update the existing event in place when its date changes."""
    if change.action == "cancel" and change.target_id:
        connection.execute(
            "UPDATE events SET cancelled = 1, updated_at = ? WHERE id = ?",
            (updated_at.isoformat(), str(change.target_id)),
        )
    elif change.action == "reschedule" and change.target_id and change.day:
        connection.execute(
            """UPDATE events SET event_day = ?, updated_at = ?
               WHERE id = ? AND cancelled = 0 AND event_day != ?""",
            (
                change.day.isoformat(),
                updated_at.isoformat(),
                str(change.target_id),
                change.day.isoformat(),
            ),
        )
    elif change.action == "schedule" and change.day:
        connection.execute(
            """INSERT INTO events (id, title, event_day, updated_at)
               SELECT ?, ?, ?, ?
               WHERE NOT EXISTS (
                   SELECT 1 FROM events WHERE title = ? AND event_day = ? AND cancelled = 0
               )""",
            (
                str(uuid4()),
                change.title,
                change.day.isoformat(),
                updated_at.isoformat(),
                change.title,
                change.day.isoformat(),
            ),
        )


def _event_from_row(row: sqlite3.Row) -> ScheduledEvent:
    return ScheduledEvent(
        id=UUID(row["id"]),
        title=row["title"],
        day=date.fromisoformat(row["event_day"]),
        greeted=bool(row["greeted"]),
    )


class MemoryStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def current(self) -> list[MemoryItem]:
        """List the current version of each memory and of each uncancelled event."""
        with self.database.read() as connection:
            rows = connection.execute(
                """SELECT id, kind, fact, updated_at FROM memories
                   UNION ALL
                   SELECT id, 'event', event_day || '有' || title || '。', updated_at
                   FROM events WHERE cancelled = 0 ORDER BY updated_at DESC, id"""
            ).fetchall()
        return [MemoryItem.model_validate(dict(row)) for row in rows]

    def facts(self, limit: int = 35) -> list[RememberedFact]:
        """Return a bounded snapshot for use in the next model prompt."""
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT key, kind, fact FROM memories ORDER BY updated_at DESC, id LIMIT ?",
                (limit,),
            ).fetchall()
        return [RememberedFact(**dict(row)) for row in rows]

    def events(self, limit: int = 30) -> list[ScheduledEvent]:
        """Return recent live events including ones whose outcome was asked about."""
        with self.database.read() as connection:
            rows = connection.execute(
                """SELECT * FROM events WHERE cancelled = 0
                   ORDER BY updated_at DESC, rowid DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [_event_from_row(row) for row in rows]

    def next_due(self, today: date) -> ScheduledEvent | None:
        """Choose one event whose entire local calendar day has passed."""
        with self.database.read() as connection:
            row = connection.execute(
                """SELECT * FROM events WHERE cancelled = 0 AND greeted = 0 AND event_day < ?
                   ORDER BY event_day, rowid LIMIT 1""",
                (today.isoformat(),),
            ).fetchone()
        return _event_from_row(row) if row is not None else None
