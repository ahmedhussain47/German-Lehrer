"""Delivers vocabulary notifications: exactly once per slot, never duplicated after restarts."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

from deutsch_lehrer.notify.schedule import current_slot, local_today, slot_key
from deutsch_lehrer.storage.db import iso, utcnow
from deutsch_lehrer.storage.repo import Repo, Vocab

logger = logging.getLogger(__name__)

# send(vocab, header) -> telegram message id
SendFn = Callable[[Vocab, str], Awaitable[int]]


@dataclass
class TickResult:
    status: str
    vocab_id: int | None = None
    slot: str | None = None


class Notifier:
    def __init__(self, repo: Repo, send: SendFn) -> None:
        self.repo = repo
        self.send = send

    async def tick(self, now: datetime | None = None) -> TickResult:
        now = now or utcnow()
        settings = self.repo.settings()
        if settings.paused:
            return TickResult("paused")
        slot = current_slot(now, settings)
        if slot is None:
            return TickResult("no_slot")
        key = slot_key(slot)
        if self.repo.slot_used(key):
            return TickResult("slot_used", slot=key)
        today = local_today(now, settings)
        sent = self.repo.new_words_sent(today)
        if sent >= settings.daily_target:
            return TickResult("daily_limit", slot=key)
        return await self.deliver(key, "new", today, sent + 1, settings.daily_target)

    async def deliver(
        self, key: str, kind: str, today, sequence: int | None, target: int
    ) -> TickResult:
        settings = self.repo.settings()
        vocab = self.repo.next_reserve(settings)
        if vocab is None:
            logger.warning("No unseen vocabulary in reserve for slot %s", key)
            return TickResult("reserve_empty", slot=key)
        delivery_id = self.repo.claim_slot(key, vocab.id, kind, today, sequence)
        if delivery_id is None:
            return TickResult("slot_used", slot=key)
        level = settings.level
        header = f"📚 {level} Wortschatz · {sequence}/{target}" if sequence else f"📚 {level} Wortschatz"
        try:
            message_id = await self.send(vocab, header)
        except (BadRequest, Forbidden) as exc:
            self.repo.finish_delivery(delivery_id, "failed", error=str(exc)[:200])
            logger.error("Telegram rejected notification for slot %s: %s", key, exc)
            return TickResult("failed", vocab.id, key)
        except RetryAfter as exc:
            self.repo.finish_delivery(delivery_id, "failed", error="RetryAfter")
            logger.warning("Telegram flood control (%ss); slot %s skipped", exc.retry_after, key)
            return TickResult("failed", vocab.id, key)
        except (TimedOut, NetworkError) as exc:
            # May have arrived: never resend, treat the word as delivered.
            self.repo.finish_delivery(delivery_id, "uncertain", error=type(exc).__name__)
            self.repo.mark_delivered(vocab.id)
            logger.warning("Uncertain delivery for slot %s: %s", key, type(exc).__name__)
            return TickResult("uncertain", vocab.id, key)
        self.repo.finish_delivery(delivery_id, "delivered", message_id=message_id)
        self.repo.mark_delivered(vocab.id)
        logger.info("Delivered %s (%s) in slot %s", vocab.lemma, vocab.id, key)
        return TickResult("delivered", vocab.id, key)

    async def send_setup_test(self, now: datetime | None = None) -> TickResult:
        """First notification right after a successful setup (once per database)."""
        if self.repo.get_state("setup_test_sent"):
            return TickResult("already_sent")
        now = now or utcnow()
        settings = self.repo.settings()
        today = local_today(now, settings)
        sent = self.repo.new_words_sent(today)
        result = await self.deliver(f"test:{iso(now)}", "test", today, sent + 1,
                                    settings.daily_target)
        if result.status in ("delivered", "uncertain"):
            self.repo.set_state("setup_test_sent", iso(now))
        return result

    async def deliver_manual(self, now: datetime | None = None) -> TickResult:
        """'Neues Wort jetzt': teach the next reserve word on request (not counted as a slot)."""
        now = now or utcnow()
        settings = self.repo.settings()
        return await self.deliver(f"manual:{iso(now)}:{uuid.uuid4().hex[:8]}", "manual", local_today(now, settings),
                                  None, settings.daily_target)
