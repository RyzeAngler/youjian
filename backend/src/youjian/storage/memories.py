"""Persist current facts, soft invalidations, and event follow-up state."""

import json
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Connection, MetaData, Table, and_, case, inspect, select

from youjian.models import MemoryItem
from youjian.models.memory import MemoryOperation
from youjian.observability import event
from youjian.storage.schema import memory_records, pending_event, settings

if TYPE_CHECKING:
    from youjian.storage.database import Database

m = memory_records.c
_VIEW = select(m.id, m.kind, m.fact, m.event_at, m.follow_up_after, m.status, m.updated_at)


def _instant(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _legacy_zone(connection: Connection) -> ZoneInfo:
    saved = connection.scalar(select(settings.c.document).where(settings.c.singleton == 1))
    if saved is not None:
        try:
            return ZoneInfo(json.loads(saved)["timezone"])
        except (TypeError, ValueError, KeyError, ZoneInfoNotFoundError):
            event("storage.migration.timezone_fallback", level=logging.WARNING)
    return ZoneInfo("Asia/Shanghai")


def _legacy_timestamp(value: str, zone: ZoneInfo) -> str:
    parsed = datetime.fromisoformat(value)
    return _instant(parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=zone))


def import_legacy_memories(connection: Connection) -> None:
    """Populate a newly created memory_records table once, in the same transaction."""
    schema = inspect(connection)
    if not schema.has_table("memories") and not schema.has_table("events"):
        return
    zone = _legacy_zone(connection)
    if schema.has_table("memories"):
        old = Table("memories", MetaData(), autoload_with=connection)
        for row in connection.execute(select(old)).mappings():
            connection.execute(
                memory_records.insert().values(
                    id=row["id"],
                    kind=row["kind"],
                    fact=row["fact"],
                    updated_at=_legacy_timestamp(row["updated_at"], zone),
                )
            )
    if schema.has_table("events"):
        old = Table("events", MetaData(), autoload_with=connection)
        for row in connection.execute(select(old)).mappings():
            day = date.fromisoformat(row["event_day"])
            updated = _legacy_timestamp(row["updated_at"], zone)
            connection.execute(
                memory_records.insert().values(
                    id=row["id"],
                    kind="event",
                    fact=f"{day}有{row['title']}。",
                    event_at=_instant(datetime.combine(day, time.min, tzinfo=zone)),
                    follow_up_after=_instant(
                        datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
                    ),
                    status="followed_up" if row["greeted"] else "pending",
                    updated_at=updated,
                    invalidated_at=updated if row["cancelled"] else None,
                )
            )


def apply_memory_operations(
    connection: Connection, operations: Sequence[MemoryOperation], at: datetime
) -> None:
    """Write extraction outcomes inside the transaction that acknowledges this turn."""
    updated = _instant(at)
    for operation in operations:
        target = str(operation.target_id) if operation.target_id is not None else None
        active = m.invalidated_at.is_(None)
        if operation.action == "invalidate":
            connection.execute(
                memory_records.update()
                .where(m.id == target, active)
                .values(invalidated_at=updated, updated_at=updated)
            )
            continue

        event_at = _instant(operation.event_at) if operation.event_at else None
        follow_up = _instant(operation.follow_up_after) if operation.follow_up_after else None
        values = dict(
            kind=operation.kind,
            fact=operation.fact,
            event_at=event_at,
            follow_up_after=follow_up,
            updated_at=updated,
        )
        status = "pending" if operation.kind == "event" else None
        same_times = and_(
            m.event_at.is_not_distinct_from(event_at),
            m.follow_up_after.is_not_distinct_from(follow_up),
        )
        unchanged = and_(m.kind == operation.kind, m.fact == operation.fact, same_times)
        if operation.action == "add":
            if not connection.scalar(select(select(m.id).where(active, unchanged).exists())):
                connection.execute(
                    memory_records.insert().values(id=str(uuid4()), status=status, **values)
                )
        else:
            preserved_status = case((and_(m.kind == "event", same_times), m.status), else_=status)
            connection.execute(
                memory_records.update()
                .where(m.id == target, active, ~unchanged)
                .values(status=preserved_status, **values)
            )


def _due_events(connection: Connection, now: datetime) -> list[MemoryItem]:
    rows = connection.execute(
        _VIEW.where(pending_event, m.follow_up_after <= _instant(now)).order_by(
            m.follow_up_after, m.id
        )
    ).mappings()
    return [MemoryItem.model_validate(row) for row in rows]


def resolve_visit_events(
    connection: Connection,
    expected_events: Sequence[MemoryItem],
    resolved_event_ids: Sequence[UUID],
    now: datetime,
) -> bool:
    """Reject stale decisions and mark covered events in the visit transaction."""
    due = _due_events(connection, now)
    if due != list(expected_events) or not set(resolved_event_ids).issubset(
        item.id for item in due
    ):
        return False
    if resolved_event_ids:
        claimed = connection.execute(
            memory_records.update()
            .where(pending_event, m.id.in_([str(item) for item in resolved_event_ids]))
            .values(status="followed_up", updated_at=_instant(now))
        )
        # BEGIN IMMEDIATE keeps the verified rows unchanged until this transaction commits.
        if claimed.rowcount != len(set(resolved_event_ids)):
            raise RuntimeError("The pending event claim did not match the verified events")
    return True


class MemoryStore:
    def __init__(self, database: "Database") -> None:
        self.database = database

    def current(self) -> list[MemoryItem]:
        """List active facts, preferences and events."""
        with self.database.read() as connection:
            rows = connection.execute(
                _VIEW.where(m.invalidated_at.is_(None)).order_by(m.updated_at.desc(), m.id)
            ).mappings()
            return [MemoryItem.model_validate(row) for row in rows]

    def due(self, now: datetime) -> list[MemoryItem]:
        with self.database.read() as connection:
            return _due_events(connection, now)
