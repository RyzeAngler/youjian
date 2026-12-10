"""Interpret explicit Chinese memory, scheduling and media requests."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Self
from uuid import UUID

from pydantic import model_validator

from youjian.models import NonBlank, Schema

MemoryCategory = Literal["fact", "preference"]
EventAction = Literal["schedule", "reschedule", "cancel"]
VisualKind = Literal["image", "video"]

_WEEKDAYS = {name: index for index, name in enumerate("一二三四五六日")}
_WEEKDAYS.update({"天": 6, "末": 6})
_WEEK = re.compile(r"(下下|上上|下|上|本|这)?(?:个)?(?:星期|礼拜|周)([一二三四五六日天末])")
_ABSOLUTE = re.compile(r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)")
_CALENDAR = re.compile(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})(?:日|号)")
_RESCHEDULE = re.compile(r"改(?:到|成|为|期至?)|推(?:到|迟到)|挪到|延(?:到|期到)|提前到|换到")
_CANCEL = re.compile(r"(?:取消|不去了|不用去|不办了|不面了|不考了|没了)")
_NEGATIVE_CANCEL = re.compile(r"(?:没有|还没|没|不|别|不要)取消|会取消[吗么]")
_NEGATIVE_RESCHEDULE = re.compile(r"(?:没有|还没|没|不|别|不要)(?:改到|改成|改为|改期|推迟|延期)")
_EVENT_TITLES = ("面试", "考试", "体检", "手术", "复诊", "演出", "会议", "答辩", "比赛")

_RESIDENCE = re.compile(
    r"(?:^|[。！？，,\s])(?:我)?(?:现在|目前|已经|刚|最近|以前)?"
    r"(?:住在?|居住在?|搬(?:到|去)|迁(?:到|去))"
    r"([^\s。！？、，,；;]+)"
)
_PREFERENCE = re.compile(
    r"(?:^|[。！？，,\s])(?:我)?(?:现在|一直|从来)?"
    r"(不吃|不喝|不喜欢|喜欢|爱吃|爱喝|讨厌|吃|喝)"
    r"([^\s。！？、，,；;]+)"
)
_PET = re.compile(
    r"我养(?:了|着)?(?:一)?只(猫|狗|兔子|仓鼠|乌龟)(?:[，,， ]*)叫([^。！？、，,；;\s]+)"
)
_IMAGE_REQUEST = re.compile(
    r"(?:发|拍|分享|给我看)(?:我|给我)?(?:一)?(?:张)?(?:你(?:的|做的))?"
    r"(?:照片|图片|自拍|照)(?:看看|给我|吧|呗|吗|呀|一下|[。？！!?\s]|$)"
    r"|(?:想|能|可以)(?:看|看看)你(?:的)?(?:照片|自拍)"
)
_VIDEO_REQUEST = re.compile(r"(?:发|拍|录|给我看)(?:我|给我)?(?:一)?(?:个|段|条)?(?:短)?视频")
_MEDIA_PROHIBITION = re.compile(
    r"(?:不想看|别|不用|不要|不许|不必)[^，,。！？!?\n]{0,6}?(照片|图片|自拍|视频)"
)


class MemoryChange(Schema):
    """A correction or new fact proposed for a stable topic key."""

    key: NonBlank
    kind: MemoryCategory = "fact"
    fact: NonBlank | None = None
    operation: Literal["upsert", "delete"] = "upsert"

    @model_validator(mode="after")
    def require_fact_for_insert(self) -> Self:
        if self.operation == "upsert" and self.fact is None:
            raise ValueError("memory upsert requires fact")
        if len(self.key) > 100 or (self.fact is not None and len(self.fact) > 500):
            raise ValueError("memory is too long")
        return self


@dataclass(frozen=True)
class RememberedFact:
    """A fact and its internal semantic key for later reference."""

    key: str
    kind: MemoryCategory
    fact: str


@dataclass(frozen=True)
class ScheduledEvent:
    """A booked event still relevant to the conversation."""

    id: UUID
    title: str
    day: date
    greeted: bool = False


@dataclass(frozen=True)
class EventChange:
    """A proposed mutation of the current schedule."""

    action: EventAction
    title: str
    day: date | None = None
    target_id: UUID | None = None


def resolve_day(text: str, today: date, *, event_day: date | None = None) -> date | None:
    """Resolve Chinese relative day expressions against the user's send time.

    A bare weekday when moving an event initially uses the week of that event.
    An explicit this-week or next-week expression always uses the send date.
    """
    calendar = _ABSOLUTE.search(text) or _CALENDAR.search(text)
    if calendar is not None:
        year, month, day = calendar.groups()
        try:
            resolved = date(int(year) if year is not None else today.year, int(month), int(day))
            if year is None and resolved < today:
                resolved = resolved.replace(year=today.year + 1)
            return resolved
        except ValueError:
            return None

    for phrase, offset in (("大后天", 3), ("后天", 2), ("明天", 1), ("今天", 0), ("昨天", -1)):
        if phrase in text:
            return today + timedelta(days=offset)

    weekday = _WEEK.search(text)
    if weekday is None:
        return None
    prefix, day_name = weekday.groups()
    if prefix is None:
        anchor = event_day if event_day is not None and event_day >= today else today
        upcoming = anchor + timedelta(days=_WEEKDAYS[day_name] - anchor.weekday())
        return upcoming + timedelta(days=7) if upcoming < today else upcoming

    offset = {"上上": -2, "上": -1, "本": 0, "这": 0, "下": 1, "下下": 2}[prefix]
    return today + timedelta(days=_WEEKDAYS[day_name] - today.weekday() + 7 * offset)


def event_change_allowed(action: EventAction, text: str) -> bool:
    """Treat a stated denial or hypothetical date as insufficient for an update."""
    if re.search(r"如果|假如|要不要|会不会", text):
        return False
    if action == "cancel":
        return not _NEGATIVE_CANCEL.search(text)
    if action == "reschedule":
        return not _NEGATIVE_RESCHEDULE.search(text)
    return True


def interpret_event(text: str, today: date, events: list[ScheduledEvent]) -> EventChange | None:
    """Handle explicit bookings, movements, and cancellations in context."""
    title = next((candidate for candidate in _EVENT_TITLES if candidate in text), None)
    pending = [event for event in events if not event.greeted]
    target = next((event for event in pending if title is None or event.title == title), None)
    if target and _CANCEL.search(text) and event_change_allowed("cancel", text):
        return EventChange("cancel", target.title, target_id=target.id)
    if target and (match := _RESCHEDULE.search(text)) and event_change_allowed("reschedule", text):
        target_day = resolve_day(text[match.end() :], today, event_day=target.day)
        if target_day is not None:
            return EventChange("reschedule", target.title, target_day, target.id)

    if (
        title
        and not _CANCEL.search(text)
        and not _RESCHEDULE.search(text)
        and event_change_allowed("schedule", text)
    ):
        day = resolve_day(text, today)
        if day is not None and not re.search(r"你.{0,3}(?:有|要|去)|没有", text):
            return EventChange("schedule", title, day)
    return None


def interpret_memories(text: str) -> list[MemoryChange]:
    """Recognize explicit examples while letting the model handle broader language."""
    facts: list[MemoryChange] = []
    for clause in re.findall(r"[^。！？!?，,；;\n]+[?？]?", text):
        residence = _RESIDENCE.match(clause.strip())
        if residence is None or re.search(r"以前|曾经|如果|假如|要是|住过|[吗么?？]$", clause):
            continue
        place = re.sub(r"(?:了|呢|那边)$", "", residence[1]).strip()
        if 0 < len(place) <= 80:
            facts.append(MemoryChange(key="residence", fact=f"现在住在{place}。"))
    for preference in _PREFERENCE.finditer(text):
        verb, subject = preference.groups()
        if verb in {"吃", "喝"} and "现在" not in preference[0]:
            continue
        subject = re.sub(r"(?:了|的|呢)$", "", subject)
        if 0 < len(subject) <= 22:
            facts.append(
                MemoryChange(
                    key=f"preference:{subject}", kind="preference", fact=f"{verb}{subject}。"
                )
            )
    for pet in _PET.finditer(text):
        animal, name = pet.groups()
        name = re.sub(r"(?:了|呢)$", "", name)
        if 0 < len(name) <= 40:
            facts.append(MemoryChange(key=f"pet:{animal}", fact=f"养了一只{animal}，叫{name}。"))
    return facts


def requested_visuals(text: str) -> tuple[VisualKind, ...]:
    """Detect independently requested images and videos, including combined asks."""
    kinds: list[VisualKind] = []
    clean = _MEDIA_PROHIBITION.sub("", text)
    if _IMAGE_REQUEST.search(clean):
        kinds.append("image")
    if _VIDEO_REQUEST.search(clean):
        kinds.append("video")
    return tuple(kinds)


def prohibited_visuals(text: str) -> frozenset[VisualKind]:
    """Hold back model-proposed media when the user specifically asks us to."""
    return frozenset(
        "video" if match[1] == "视频" else "image" for match in _MEDIA_PROHIBITION.finditer(text)
    )
