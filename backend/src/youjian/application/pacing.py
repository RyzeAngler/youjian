"""Eligibility rules for unsolicited messages in the user's local time."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from youjian.storage.pacing import Pacing, ProactiveKind

_NEGATIVE_EMOTIONS = frozenset({"tired", "anxious", "sad", "stressed", "upset"})
LIFE_SLICE_CHANCE = 0.01
LIFE_PHOTO_CHANCE = 0.03


def outreach_block_reason(pacing: Pacing, now: datetime) -> str | None:
    """Return the rule blocking a send, when the conversation is in backoff."""
    if pacing.unanswered_proactive_count >= 2:
        return "unanswered_limit"
    if pacing.last_proactive_at is None:
        return None
    hours = 24 if pacing.unanswered_proactive_count == 1 else 4
    return "cooldown" if now - pacing.last_proactive_at < timedelta(hours=hours) else None


def _sent_today(at: datetime | None, local_now: datetime) -> bool:
    return at is not None and at.astimezone(local_now.tzinfo).date() == local_now.date()


def eligible_check_in(pacing: Pacing, now: datetime, timezone: str) -> ProactiveKind | None:
    """Choose the first eligible non-event check-in before the random draw."""
    if pacing.last_user_message_at is None:
        return None
    local_now = now.astimezone(ZoneInfo(timezone))
    hour = local_now.time()
    if hour >= time(23) or hour < time(8, 30):
        return None
    silence = now - pacing.last_user_message_at
    if (
        pacing.last_emotion_tag in _NEGATIVE_EMOTIONS
        and timedelta(minutes=30) <= silence <= timedelta(minutes=90)
        and not _sent_today(pacing.last_emotion_follow_up_at, local_now)
    ):
        return "emotion"
    if (
        silence >= timedelta(hours=6)
        and time(9, 30) <= hour <= time(22, 30)
        and not _sent_today(pacing.last_life_slice_at, local_now)
    ):
        return "life"
    return None
