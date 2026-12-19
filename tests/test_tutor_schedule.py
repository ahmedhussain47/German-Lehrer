"""Notification slots, DST, no-burst recovery, daily limits and restart safety."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from telegram.error import BadRequest, TimedOut

from deutsch_lehrer.notify.notifier import Notifier
from deutsch_lehrer.notify.schedule import current_slot, slots_for_day
from deutsch_lehrer.storage.repo import Repo, UserSettings
from tests.conftest import add_word

BERLIN = UserSettings()  # 08:00-17:30, every 30 min, Europe/Berlin


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_default_day_has_20_slots_from_0800_to_1730():
    slots = slots_for_day(date(2027, 1, 11), BERLIN)
    assert len(slots) == 20
    assert slots[0].strftime("%H:%M") == "08:00" and slots[-1].strftime("%H:%M") == "17:30"


@pytest.mark.parametrize(("day", "utc_hour"), [
    (date(2027, 3, 27), 7),  # CET (UTC+1), day before spring forward
    (date(2027, 3, 28), 6),  # CEST (UTC+2), DST started at 02:00
    (date(2027, 10, 31), 7),  # back to CET
])
def test_slots_follow_dst(day, utc_hour):
    first = slots_for_day(day, BERLIN)[0]
    assert first.strftime("%H:%M") == "08:00"
    assert first.astimezone(UTC).hour == utc_hour


def test_missed_slots_are_skipped_not_burst():
    # 08:00 Berlin = 07:00 UTC in winter. Inside the grace window the slot is due...
    assert current_slot(utc(2027, 1, 11, 7, 2), BERLIN).strftime("%H:%M") == "08:00"
    # ...but after a downtime only the latest slot counts, and only if it is fresh.
    assert current_slot(utc(2027, 1, 11, 9, 20), BERLIN) is None  # 10:20, 10:00 slot is stale
    assert current_slot(utc(2027, 1, 11, 9, 31), BERLIN).strftime("%H:%M") == "10:30"
    assert current_slot(utc(2027, 1, 11, 6, 59), BERLIN) is None  # before learning hours
    assert current_slot(utc(2027, 1, 11, 16, 45), BERLIN) is None  # after 17:30 + grace


class FakeSender:
    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.sent: list[tuple[str, str]] = []
        self.errors = list(errors or [])

    async def __call__(self, vocab, header: str) -> int:
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((vocab.lemma, header))
        return 1000 + len(self.sent)


def _stock(repo: Repo, n: int) -> None:
    for i in range(n):
        add_word(repo, f"Wortbildung{i}", delivered=False, meaning=f"meaning number {i}")


@pytest.mark.asyncio
async def test_slot_delivered_once_even_after_restart(repo):
    _stock(repo, 5)
    sender = FakeSender()
    now = utc(2027, 1, 11, 7, 0, 30)
    assert (await Notifier(repo, sender).tick(now)).status == "delivered"
    # Same slot after a "restart" (new notifier object, same database).
    assert (await Notifier(repo, sender).tick(now + timedelta(seconds=40))).status == "slot_used"
    assert len(sender.sent) == 1
    assert sender.sent[0][1] == "📚 B2 Wortschatz · 1/20"
    lemma = sender.sent[0][0]
    assert repo.vocab_by_lemma(lemma).status == "delivered"


@pytest.mark.asyncio
async def test_inflight_send_at_crash_is_never_resent(repo):
    _stock(repo, 3)
    settings = repo.settings()
    vocab = repo.next_reserve(settings)
    repo.claim_slot("new:2027-01-11T08:00+0100", vocab.id, "new", date(2027, 1, 11), 1)
    assert repo.recover_inflight() == 1
    sender = FakeSender()
    result = await Notifier(repo, sender).tick(utc(2027, 1, 11, 7, 1))
    assert result.status == "slot_used" and sender.sent == []


@pytest.mark.asyncio
async def test_daily_limit_and_no_duplicate_words(repo):
    _stock(repo, 6)
    repo.update_setting("daily_target", 3)
    sender = FakeSender()
    notifier = Notifier(repo, sender)
    statuses = []
    for k in range(5):
        now = utc(2027, 1, 11, 7, 0, 10) + timedelta(minutes=30 * k)
        statuses.append((await notifier.tick(now)).status)
    assert statuses == ["delivered"] * 3 + ["daily_limit"] * 2
    assert len({lemma for lemma, _ in sender.sent}) == 3
    # Next day continues with unseen words only.
    await notifier.tick(utc(2027, 1, 12, 7, 0, 10))
    assert len({lemma for lemma, _ in sender.sent}) == 4


@pytest.mark.asyncio
async def test_settings_change_applies_without_restart(repo):
    _stock(repo, 5)
    sender = FakeSender()
    notifier = Notifier(repo, sender)
    t = utc(2027, 1, 11, 7, 15, 10)  # 08:15 Berlin: no slot with a 30 min interval
    assert (await notifier.tick(t)).status == "no_slot"
    repo.update_setting("interval_minutes", 15)
    assert (await notifier.tick(t)).status == "delivered"
    repo.update_setting("paused", True)
    assert (await notifier.tick(t + timedelta(minutes=15))).status == "paused"
    repo.update_setting("paused", False)
    repo.update_setting("timezone", "Asia/Karachi")  # 07:30 UTC = 12:30 Karachi
    assert (await notifier.tick(utc(2027, 1, 11, 7, 30, 5))).status == "delivered"


@pytest.mark.asyncio
async def test_telegram_errors(repo):
    _stock(repo, 4)
    sender = FakeSender([BadRequest("can't parse entities"), TimedOut()])
    notifier = Notifier(repo, sender)
    first = await notifier.tick(utc(2027, 1, 11, 7, 0, 5))
    assert first.status == "failed"
    assert repo.vocab(first.vocab_id).status == "reserve"  # not shown -> still unseen
    second = await notifier.tick(utc(2027, 1, 11, 7, 30, 5))
    assert second.status == "uncertain"
    assert repo.vocab(second.vocab_id).status == "delivered"  # may have arrived: never resend


@pytest.mark.asyncio
async def test_setup_test_is_sent_once_and_reserve_empty_is_reported(repo):
    sender = FakeSender()
    notifier = Notifier(repo, sender)
    assert (await notifier.send_setup_test()).status == "reserve_empty"
    _stock(repo, 2)
    assert (await notifier.send_setup_test()).status == "delivered"
    assert (await notifier.send_setup_test()).status == "already_sent"
    assert len(sender.sent) == 1


@pytest.mark.asyncio
async def test_topic_rotation(repo):
    for i, topic in enumerate(["Bildung", "Bildung", "Umwelt und Nachhaltigkeit"]):
        add_word(repo, f"Fachbegriff{i}", delivered=False, topic=topic, meaning=f"term {i}")
    repo.update_setting("topics", ["Bildung", "Umwelt und Nachhaltigkeit"])
    sender = FakeSender()
    notifier = Notifier(repo, sender)
    await notifier.deliver_manual()
    await notifier.deliver_manual()
    topics = [repo.vocab_by_lemma(lemma).topic for lemma, _ in sender.sent]
    assert topics[0] != topics[1]
