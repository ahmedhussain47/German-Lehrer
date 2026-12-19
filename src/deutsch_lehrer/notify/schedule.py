"""Notification slots in the learner's timezone (DST-safe), with no catch-up bursts."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from deutsch_lehrer.storage.repo import UserSettings

MAX_GRACE = timedelta(minutes=10)


def slots_for_day(day: date, settings: UserSettings) -> list[datetime]:
    """Aware local datetimes from start to end (inclusive) every interval minutes."""
    tz = settings.tz
    start = datetime.combine(day, settings.start, tzinfo=tz)
    end = datetime.combine(day, settings.end, tzinfo=tz)
    step = timedelta(minutes=settings.interval_minutes)
    slots = []
    # Step in wall-clock time so slots stay at :00/:30 across DST changes.
    current = start
    while current <= end:
        slots.append(current)
        current = current + step
    return slots


def grace(settings: UserSettings) -> timedelta:
    return min(MAX_GRACE, timedelta(minutes=settings.interval_minutes) / 2)


def current_slot(now: datetime, settings: UserSettings) -> datetime | None:
    """The slot to deliver now, or None.

    Only the latest slot that started within the grace window counts: slots missed while
    the bot was down are skipped, never sent in a burst.
    """
    local = now.astimezone(settings.tz)
    due = [s for s in slots_for_day(local.date(), settings) if s <= local]
    if not due:
        return None
    latest = due[-1]
    if now.astimezone(UTC) - latest.astimezone(UTC) > grace(settings):
        return None
    return latest


def slot_key(slot: datetime) -> str:
    return "new:" + slot.strftime("%Y-%m-%dT%H:%M%z")


def local_today(now: datetime, settings: UserSettings) -> date:
    return now.astimezone(settings.tz).date()
