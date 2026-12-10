"""Check readable operational traces from the HTTP boundary through durable work."""

import json
import logging
import re
import shlex
from datetime import timedelta
from pathlib import Path

import pytest

from tests.conftest import (
    MutableClock,
    ProviderStub,
    assistant_parts,
    chat_path,
    configure,
    idem,
    messages,
    say,
    until,
)
from youjian.models.memory import MemoryOperation
from youjian.observability import event, runtime_logging
from youjian.storage.memories import apply_memory_operations
from youjian.workers import proactive as proactive_worker

_HEADER = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}Z ([A-Z ]{8}) youjian\.events")


def log_path(directory: Path) -> Path:
    return directory / "logs" / "system.log"


def parse_line(line: str) -> dict[str, str]:
    header, separator, message = line.partition(" - ")
    match = _HEADER.fullmatch(header)
    assert separator and match is not None, line
    name, *fields = shlex.split(message)
    return {
        "level": match[1].strip(),
        "event": name,
        **dict(field.split("=", 1) for field in fields),
    }


def read_events(directory: Path) -> list[dict[str, str]]:
    return [
        parse_line(line) for line in log_path(directory).read_text(encoding="utf-8").splitlines()
    ]


@pytest.mark.parametrize("debug_enabled", [False, True], ids=["default-info", "debug-enabled"])
def test_console_and_rotating_file_use_the_same_readable_format(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    debug_enabled: bool,
) -> None:
    monkeypatch.delenv("YOUJIAN_LOG_LEVEL", raising=False)
    if debug_enabled:
        monkeypatch.setenv("YOUJIAN_LOG_LEVEL", "DEBUG")
    old_log = tmp_path / "logs" / "system.jsonl"
    old_log.parent.mkdir()
    old_log.write_text('{"event":"previous.run"}\n', encoding="utf-8")
    with runtime_logging(tmp_path):
        event("system.diagnostic", status="测试 ready", has_message=False, message_id=None)
        event("system.diagnostic_detail", level=logging.DEBUG, task_count=2)

    on_disk = log_path(tmp_path).read_text(encoding="utf-8")
    assert capsys.readouterr().err == on_disk
    expected = [
        {
            "event": "system.diagnostic",
            "level": "INFO",
            "status": "测试 ready",
            "has_message": "False",
        }
    ]
    if debug_enabled:
        expected.append({"event": "system.diagnostic_detail", "level": "DEBUG", "task_count": "2"})
    assert read_events(tmp_path) == expected
    assert old_log.read_text(encoding="utf-8") == '{"event":"previous.run"}\n'


def test_request_worker_trace_and_private_fields(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock
) -> None:
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm", "image")
        response = client.post(
            chat_path(client) + "/messages?debug=private-query",
            headers=idem(),
            json={"text": "请发一张照片，private-conversation"},
        )
        assert response.status_code == 201
        request_id = response.headers["X-Request-ID"]
        message_id = response.json()["id"]
        until(lambda: [p["type"] for p in assistant_parts(client, message_id)] == ["image", "text"])
        until(lambda: any(e["event"] == "job.memory.completed" for e in read_events(tmp_path)))

    entries = read_events(tmp_path)
    request = [e for e in entries if e.get("request_id") == request_id]
    assert any(
        e["event"] == "chat.send.accepted" and e["message_id"] == message_id for e in request
    )
    assert any(e["event"] == "http.request" and e["status"] == "201" for e in request)
    turn = [e for e in entries if e.get("message_id") == message_id]
    assert {
        "job.reply.completed",
        "agent.tool.decided",
        "job.memory.completed",
        "job.media.completed",
    } <= {e["event"] for e in turn}
    assert any(
        e["event"] == "job.reply.completed" and e["deferred_for_visual"] == "True" for e in turn
    )
    assert any(
        e["event"] == "job.media.completed" and e["visual_reply"] == "released" for e in turn
    )
    assert any(
        e["event"] == "provider.call.completed"
        and e["service"] == "image"
        and int(e["duration_ms"]) >= 0
        for e in turn
    )
    assert entries[0]["event"] == "storage.initialize.started"
    assert entries[-1]["event"] == "system.stopped"
    raw = log_path(tmp_path).read_text(encoding="utf-8")
    for marker in (
        "private-query",
        "private-conversation",
        "private-llm-test",
        "model.example.test",
    ):
        assert marker not in raw


def test_provider_failure_is_correlated_without_provider_payload(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock
) -> None:
    stub.failed_paths.add("/v1/chat/completions")
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        response = client.post("/api/v1/settings/services/llm/checks")
        assert response.status_code == 502
    entries = read_events(tmp_path)
    failed = [e for e in entries if e.get("request_id") == response.headers["X-Request-ID"]]
    assert {"provider.call.failed", "service.check.failed", "api.rejected"} <= {
        e["event"] for e in failed
    }
    assert all(e["level"] == "WARNING" for e in failed if e["event"].endswith(".failed"))
    assert "provider-private-debug-token" not in log_path(tmp_path).read_text(encoding="utf-8")


def test_visit_without_due_events_logs_a_normal_no_greeting_outcome(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock
) -> None:
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        response = client.post(f"{chat_path(client)}/visits", headers=idem())
        assert response.status_code == 201
        assert response.json()["greeting_message_id"] is None

    request_id = response.headers["X-Request-ID"]
    (outcome,) = [
        entry
        for entry in read_events(tmp_path)
        if entry.get("request_id") == request_id and entry["event"] == "visit.committed"
    ]
    assert outcome["level"] == "INFO"
    assert outcome["outcome"] == "no_greeting"
    assert outcome["reason"] == "no_due_event"
    assert "message_id" not in outcome


def test_recovered_bubble_is_logged_by_the_background_worker(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock
) -> None:
    stub.reply = lambda _: json.dumps({"bubbles": ["先听听。", "我在这儿。"]}, ensure_ascii=False)
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        user = say(client, "private-bubble-source")
        until(lambda: assistant_parts(client, user["id"]))

    clock.current += timedelta(seconds=3)
    with stub.client(tmp_path, clock) as client:

        def delayed_bubble_logged() -> list[dict[str, str]]:
            return [e for e in read_events(tmp_path) if e["event"] == "job.reply.bubble.published"]

        (published,) = until(delayed_bubble_logged)
        delayed_reply = messages(client)[-1]

    assert delayed_reply["reply_to_message_id"] == user["id"]
    assert published["message_id"] == user["id"]
    assert published["reply_message_id"] == delayed_reply["id"]
    assert published["bubble_index"] == published["bubble_count"] == "2"
    entries = read_events(tmp_path)
    (recovered,) = [entry for entry in entries if entry["event"] == "storage.work_recovered"]
    assert recovered["reply_bursts"] == "1"
    (queued,) = [
        entry
        for entry in entries
        if entry["event"] == "job.reply.completed" and entry["message_id"] == user["id"]
    ]
    assert queued["queued_bubble_count"] == "1"
    raw = log_path(tmp_path).read_text(encoding="utf-8")
    assert "private-bubble-source" not in raw
    assert "我在这儿。" not in raw


def test_background_proactive_worker_logs_its_committed_greeting(
    tmp_path: Path, stub: ProviderStub, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proactive_worker, "uniform", lambda _low, _high: 0.05)
    with stub.client(tmp_path, clock) as client:
        configure(client, "llm")
        services = client.app.state.services
        operation = MemoryOperation(
            action="add",
            kind="event",
            fact="private-event-fact",
            event_at=clock.current - timedelta(hours=1),
            follow_up_after=clock.current,
        )
        with services.chat.database.write() as connection:
            apply_memory_operations(connection, [operation], clock.current)

        def proactive_published() -> list[dict[str, str]]:
            return [e for e in read_events(tmp_path) if e["event"] == "proactive.committed"]

        (published,) = until(proactive_published)
        (greeting,) = messages(client)

    (worker,) = [e for e in read_events(tmp_path) if e["event"] == "proactive.worker.started"]
    assert worker["level"] == published["level"] == "INFO"
    assert published["proactive_kind"] == "event"
    assert published["message_id"] == greeting["id"]
    assert published["unanswered_proactive_count"] == "1"
    assert "request_id" not in published
    raw = log_path(tmp_path).read_text(encoding="utf-8")
    assert "private-event-fact" not in raw
    assert greeting["parts"][0]["text"] not in raw
