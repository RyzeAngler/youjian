"""Exercise proactive pacing and visit claims against the real local store."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    MutableClock,
    ProviderStub,
    assistant_parts,
    chat_path,
    configure,
    conversation,
    messages,
    say,
    until,
    visit,
)
from youjian.models import ConversationVisit, Message
from youjian.models.memory import MemoryOperation
from youjian.storage.database import Database
from youjian.storage.memories import apply_memory_operations
from youjian.storage.schema import conversation_pacing
from youjian.workers import proactive as proactive_worker


def schedule_event(client: TestClient, due: datetime, fact: str) -> str:
    """Seed memory without making the pacing tests depend on extraction."""
    services = client.app.state.services
    operation = MemoryOperation(
        action="add",
        kind="event",
        fact=fact,
        event_at=due - timedelta(hours=1),
        follow_up_after=due,
    )
    with services.chat.database.write() as connection:
        apply_memory_operations(connection, [operation], due)
    return str(next(item.id for item in services.memories.current() if item.fact == fact))


def tick(client: TestClient) -> Message | None:
    assert client.portal is not None
    return client.portal.call(client.app.state.services.visits.tick)


def proactive_messages(client: TestClient) -> list[dict]:
    return [
        message
        for message in messages(client)
        if message["role"] == "assistant" and message["reply_to_message_id"] is None
    ]


def test_proactive_requires_configured_llm(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("YOUJIAN_ARK_API_KEY", raising=False)
    with stub.client(tmp_path, clock) as client:
        schedule_event(client, clock.current, "今天有面试。")

        assert tick(client) is None
        assert visit(client)["greeting_message_id"] is None
        assert stub.paths() == []
        assert proactive_messages(client) == []
        assert client.get("/api/v1/memories").json()["items"][0]["status"] == "pending"


def test_twenty_four_hour_backoff_and_two_unanswered_greetings_reset_on_new_send(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    chat = client.app.state.services.chat
    conversation_id = UUID(conversation(client))
    original_send_key = str(uuid4())
    original = say(client, "今天事情比较多。", key=original_send_key)
    until(lambda: assistant_parts(client, original["id"]))
    clock.current += timedelta(hours=1)
    first_at = clock.current
    schedule_event(client, first_at, "上午有面试。")
    first = tick(client)
    assert first is not None
    assert first.created_at == first_at
    assert chat.pacing(conversation_id).unanswered_proactive_count == 1

    schedule_event(client, first_at + timedelta(minutes=1), "下午有复诊。")
    clock.current = first_at + timedelta(hours=24) - timedelta(seconds=1)
    assert tick(client) is None
    assert visit(client)["greeting_message_id"] is None
    assert len(stub.chat_calls("visit")) == 1

    clock.current += timedelta(seconds=1)
    second = tick(client)
    assert second is not None
    assert chat.pacing(conversation_id).unanswered_proactive_count == 2
    assert chat.pacing(conversation_id).last_proactive_at == clock.current

    clock.current += timedelta(days=3)
    schedule_event(client, clock.current, "今天有分享会。")
    assert tick(client) is None
    assert visit(client)["greeting_message_id"] is None
    assert len(stub.chat_calls("visit")) == 2
    assert say(client, "今天事情比较多。", key=original_send_key) == original
    assert chat.pacing(conversation_id).unanswered_proactive_count == 2

    gate = Event()
    stub.gates["/v1/chat/completions"] = gate
    try:
        fresh = say(client, "我回来啦。")
        pacing = chat.pacing(conversation_id)
        assert pacing.unanswered_proactive_count == 0
        assert pacing.last_user_message_at == clock.current
        assert assistant_parts(client, fresh["id"]) == []
    finally:
        gate.set()
    until(lambda: assistant_parts(client, fresh["id"]))
    third = tick(client)
    assert third is not None
    assert chat.pacing(conversation_id).unanswered_proactive_count == 1
    assert [item["id"] for item in proactive_messages(client)] == [
        str(message.id) for message in (first, second, third)
    ]


def test_proactive_cooldown_stays_four_hours_after_user_replies(
    client: TestClient, clock: MutableClock, stub: ProviderStub
) -> None:
    configure(client, "llm")
    first_at = clock.current
    schedule_event(client, first_at, "上午有面试。")
    assert tick(client) is not None
    clock.current += timedelta(minutes=5)
    user = say(client, "已经聊完了。")
    until(lambda: assistant_parts(client, user["id"]))
    schedule_event(client, clock.current, "下午有复诊。")

    clock.current = first_at + timedelta(hours=4) - timedelta(seconds=1)
    assert tick(client) is None
    assert len(stub.chat_calls("visit")) == 1

    clock.current += timedelta(seconds=1)
    assert tick(client) is not None
    assert len(stub.chat_calls("visit")) == 2


def test_lifespan_sends_due_greeting_before_the_user_returns_next_day(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    intervals: list[tuple[float, float]] = []

    def short_interval(low: float, high: float) -> float:
        intervals.append((low, high))
        return 0.03

    monkeypatch.setattr(proactive_worker, "uniform", short_interval)
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        due = clock.current - timedelta(seconds=90)
        schedule_event(client, due, "今天有面试。")

        (greeting,) = until(lambda: proactive_messages(client))
        assert intervals and set(intervals) == {(60, 120)}
        assert datetime.fromisoformat(greeting["created_at"]) == due
        chat = client.app.state.services.chat
        assert chat.pacing(UUID(conversation(client))).last_proactive_at == clock.current

        clock.current += timedelta(days=1)
        assert visit(client)["greeting_message_id"] is None
        assert proactive_messages(client) == [greeting]


def test_pacing_backfills_committed_sends_and_visit_receipts_in_an_older_store(
    tmp_path: Path, clock: MutableClock, stub: ProviderStub
) -> None:
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        conversation_id = UUID(conversation(client))
        schedule_event(client, clock.current, "昨天有面试。")
        assert visit(client)["greeting_message_id"] is not None

        clock.current += timedelta(days=1)
        user = say(client, "已经拿到面试结果了。")
        until(lambda: assistant_parts(client, user["id"]))
        last_user_at = clock.current
        clock.current += timedelta(hours=1)
        schedule_event(client, clock.current, "今天有复诊。")
        receipt_key = str(uuid4())
        receipt = visit(client, key=receipt_key)
        assert receipt["greeting_message_id"] is not None
        original_history = messages(client)

    with Database(tmp_path).write() as connection:
        conversation_pacing.drop(connection)  # The previous SQLite schema had no pacing table.

    with stub.client(tmp_path, clock) as reopened:
        pacing = reopened.app.state.services.chat.pacing(conversation_id)
        assert pacing.last_user_message_id == UUID(user["id"])
        assert pacing.last_user_message_at == last_user_at
        assert pacing.last_proactive_at == clock.current
        assert pacing.unanswered_proactive_count == 1
        assert messages(reopened) == original_history
        assert visit(reopened, key=receipt_key) == receipt


@pytest.mark.parametrize(
    ("hour", "minute", "silent_minutes", "expected"),
    [
        (8, 29, 45, False),
        (8, 30, 45, True),
        (22, 59, 45, True),
        (23, 0, 45, False),
        (12, 0, 29, False),
        (12, 0, 30, True),
        (12, 0, 90, True),
        (12, 0, 91, False),
    ],
    ids=[
        "quiet-morning",
        "morning-boundary",
        "before-quiet-night",
        "quiet-night",
        "before-window",
        "start-of-window",
        "end-of-window",
        "after-window",
    ],
)
def test_emotion_follow_up_respects_local_quiet_hours_and_silence_window(
    client: TestClient,
    clock: MutableClock,
    stub: ProviderStub,
    hour: int,
    minute: int,
    silent_minutes: int,
    expected: bool,
) -> None:
    configure(client, "llm")
    zone = "America/Los_Angeles"
    assert client.patch("/api/v1/settings", json={"timezone": zone}).status_code == 200
    now = datetime(2026, 12, 11, hour, minute, tzinfo=ZoneInfo(zone)).astimezone(UTC)
    clock.current = now - timedelta(minutes=silent_minutes)
    stub.reply = lambda _: '{"bubbles":["我在听。"],"emotion_tag":"anxious"}'
    user = say(client, "我有点焦虑。")
    until(lambda: assistant_parts(client, user["id"]))
    chat = client.app.state.services.chat
    assert chat.pacing(UUID(conversation(client))).last_emotion_tag == "anxious"

    stub.reply = lambda _: "刚才好些了吗？"
    before = len(stub.chat_calls("chat"))
    clock.current = now
    result = tick(client)

    if expected:
        assert result is not None
        assert result.reply_to_message_id is None
        assert proactive_messages(client)[0]["parts"] == [
            {"type": "text", "text": "刚才好些了吗？"}
        ]
    else:
        assert result is None
        assert len(stub.chat_calls("chat")) == before
        assert proactive_messages(client) == []


def test_life_slice_respects_local_hours_and_sends_once_per_day(
    client: TestClient, clock: MutableClock, stub: ProviderStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(client, "llm")
    visits = client.app.state.services.visits
    monkeypatch.setattr(visits, "random", lambda: 0)
    clock.current = datetime(2026, 12, 10, 12, tzinfo=UTC)
    user = say(client, "今天过得挺好。")
    until(lambda: assistant_parts(client, user["id"]))

    stub.reply = lambda _: "刚出锅的热面包闻着好香。"
    clock.current = datetime(2026, 12, 11, 1, 29, tzinfo=UTC)  # 09:29 in Shanghai
    assert tick(client) is None

    clock.current += timedelta(minutes=1)
    assert tick(client) is not None
    assert proactive_messages(client)[0]["parts"] == [
        {"type": "text", "text": "刚出锅的热面包闻着好香。"}
    ]

    stub.reply = None
    clock.current += timedelta(minutes=15)
    user = say(client, "听着很香。")
    until(lambda: assistant_parts(client, user["id"]))
    clock.current += timedelta(hours=11)
    assert tick(client) is None
    assert len(proactive_messages(client)) == 1

    clock.current = datetime(2026, 12, 12, 1, 30, tzinfo=UTC)
    stub.reply = lambda _: "雨停了，窗边还有水珠。"
    assert tick(client) is not None
    assert len(proactive_messages(client)) == 2


@pytest.mark.parametrize(
    ("user_text", "image_error", "image_calls", "photo_expected"),
    [
        ("我去忙会儿。", False, 1, True),
        ("我去忙会儿。", True, 1, False),
        ("今天别发照片。", False, 0, False),
    ],
    ids=["photo-sent", "text-on-image-error", "respects-image-opt-out"],
)
def test_life_slice_publishes_text_with_an_optional_photo(
    client: TestClient,
    clock: MutableClock,
    stub: ProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    user_text: str,
    image_error: bool,
    image_calls: int,
    photo_expected: bool,
) -> None:
    configure(client, "llm", "image")
    monkeypatch.setattr(client.app.state.services.visits, "random", lambda: 0)
    image_path = "/v1/images/generations"
    if image_error:
        stub.failed_paths.add(image_path)
    stub.reply = lambda _: "好呀。"
    user = say(client, user_text)
    until(lambda: assistant_parts(client, user["id"]))

    clock.current += timedelta(hours=7)
    text = "雨停了，窗边还有水珠。"
    stub.reply = lambda _: text
    assert tick(client) is not None

    (message,) = proactive_messages(client)
    text_part, *media_parts = message["parts"]
    assert text_part == {"type": "text", "text": text}
    assert stub.paths().count(image_path) == image_calls
    if photo_expected:
        (photo,) = media_parts
        assert photo["type"] == "image"
        assert client.get(photo["media"]["url"]).content == stub.image
    else:
        assert media_parts == []


@pytest.mark.parametrize("scheduler_first", [True, False], ids=["scheduler-first", "visit-first"])
def test_background_and_http_visit_claim_the_same_due_event_once_during_quiet_hours(
    client: TestClient,
    clock: MutableClock,
    stub: ProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    scheduler_first: bool,
) -> None:
    assert client.portal is not None
    configure(client, "llm")
    clock.current = datetime(2026, 12, 11, 16, tzinfo=UTC)  # Midnight in Shanghai
    memory_id = schedule_event(client, clock.current, "今天有面试。")
    visits = client.app.state.services.visits
    original_visit = visits.visit
    visit_entered = Event()
    tick_entered = Event()
    provider_release = Event()
    stub.gates["/v1/chat/completions"] = provider_release

    async def tracked_visit(conversation_id: UUID, key: UUID) -> ConversationVisit:
        visit_entered.set()
        return await original_visit(conversation_id, key)

    async def tracked_tick() -> Message | None:
        tick_entered.set()
        return await visits.tick()

    monkeypatch.setattr(visits, "visit", tracked_visit)
    cursor = client.get(f"{chat_path(client)}/messages").json()["newer_cursor"]
    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            if scheduler_first:
                scheduled = client.portal.start_task_soon(tracked_tick)
                until(lambda: stub.chat_calls("visit"))
                opened = executor.submit(visit, client)
                assert visit_entered.wait(timeout=4)
            else:
                opened = executor.submit(visit, client)
                until(lambda: stub.chat_calls("visit"))
                scheduled = client.portal.start_task_soon(tracked_tick)
                assert tick_entered.wait(timeout=4)
        finally:
            provider_release.set()
        scheduled_message = scheduled.result(timeout=4)
        visited = opened.result(timeout=4)

    page = client.get(f"{chat_path(client)}/messages", params={"after": cursor}).json()
    (greeting,) = page["items"]
    assert greeting["role"] == "assistant"
    assert greeting["reply_to_message_id"] is None
    assert datetime.fromisoformat(greeting["created_at"]) == clock.current
    assert page["newer_cursor"] == greeting["id"]
    if scheduler_first:
        assert scheduled_message is not None
        assert str(scheduled_message.id) == greeting["id"]
        assert visited["greeting_message_id"] is None
    else:
        assert scheduled_message is None
        assert visited["greeting_message_id"] == greeting["id"]
    assert len(stub.chat_calls("visit")) == 1
    (memory,) = client.get("/api/v1/memories").json()["items"]
    assert memory["id"] == memory_id
    assert memory["status"] == "followed_up"
