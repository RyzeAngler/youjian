"""Chinese relative dates and explicit conversation rules."""

from datetime import date

import pytest

from youjian.agent.interpret import (
    interpret_memories,
    prohibited_visuals,
    requested_visuals,
    resolve_day,
)


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("下周三有个面试", date(2026, 12, 16)),
        ("周三有面试", date(2026, 12, 16)),
        ("本周三", date(2026, 12, 9)),
        ("下下个星期日", date(2026, 12, 27)),
        ("明天改期", date(2026, 12, 11)),
        ("约到大后天", date(2026, 12, 13)),
        ("改到2027-01-05", date(2027, 1, 5)),
        ("改到1月3日", date(2027, 1, 3)),
        ("改到2月30日", None),
        ("日期待定", None),
    ],
)
def test_resolve_relative_dates_from_local_calendar(phrase: str, expected: date | None) -> None:
    assert resolve_day(phrase, date(2026, 12, 10)) == expected


def test_reschedule_bare_weekday_follows_the_event_week() -> None:
    today = date(2026, 12, 10)
    original = date(2026, 12, 16)
    assert resolve_day("周五了", today, event_day=original) == date(2026, 12, 18)
    assert resolve_day("本周五了", today, event_day=original) == date(2026, 12, 11)


@pytest.mark.parametrize(
    "message",
    [
        "我以前住北京。",
        "如果住北京就不远了。",
        "我住北京吗？",
        "我住北京？",
        "你住上海吧。",
        "我不住北京。",
    ],
)
def test_residence_needs_current_statement_by_user(message: str) -> None:
    assert all(memory.key != "residence" for memory in interpret_memories(message))


def test_visual_requests_and_prohibitions_are_independent() -> None:
    assert requested_visuals("发张照片看看，顺便拍个视频吧。") == ("image", "video")
    assert requested_visuals("别发照片，拍个视频吧。") == ("video",)
    assert prohibited_visuals("照片以后发，今天别拍视频。") == frozenset({"video"})
