"""Daily LLM request budget, persisted in SQLite.

OpenRouter's free tier caps requests per UTC day across all free models. Every HTTP
attempt (including retries and failures) is counted. Part of the budget is reserved
for vocabulary generation so notifications never starve.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from deutsch_lehrer.storage.db import Database, iso, utcnow

GENERATION = "generation"
EXHAUSTED_KEY = "llm_provider_exhausted_day"


class BudgetExhausted(RuntimeError):
    """No LLM requests left today for this purpose."""


class LLMBudget:
    def __init__(
        self,
        db: Database,
        daily_budget: int,
        generation_reserve: int,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.db = db
        self.daily_budget = daily_budget
        self.generation_reserve = min(generation_reserve, daily_budget)
        self._clock = clock

    def day(self) -> str:
        return self._clock().astimezone(UTC).date().isoformat()

    def used(self, purpose: str | None = None) -> int:
        if purpose is None:
            return int(
                self.db.scalar("SELECT COUNT(*) FROM llm_usage WHERE usage_day=?", (self.day(),))
            )
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM llm_usage WHERE usage_day=? AND purpose=?",
                (self.day(), purpose),
            )
        )

    def provider_exhausted(self) -> bool:
        return (
            self.db.scalar("SELECT value FROM app_state WHERE key=?", (EXHAUSTED_KEY,))
            == self.day()
        )

    def mark_provider_exhausted(self) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO app_state(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (EXHAUSTED_KEY, self.day(), iso(utcnow())),
            )

    def limit_for(self, purpose: str) -> int:
        if purpose == GENERATION:
            return self.daily_budget
        return self.daily_budget - self.generation_reserve

    def remaining(self, purpose: str = "tutor") -> int:
        if self.provider_exhausted():
            return 0
        if purpose == GENERATION:
            return max(0, self.daily_budget - self.used())
        interactive_used = self.used() - self.used(GENERATION)
        # Interactive use may not eat into the generation reserve, and the total is capped too.
        return max(0, min(self.limit_for(purpose) - interactive_used, self.daily_budget - self.used()))

    def acquire(self, model: str, purpose: str) -> int:
        """Count one request before sending it. Raises BudgetExhausted."""
        with self.db.tx() as conn:
            if self.remaining(purpose) <= 0:
                msg = f"daily LLM budget exhausted for {purpose}"
                raise BudgetExhausted(msg)
            cur = conn.execute(
                "INSERT INTO llm_usage(usage_day, model, purpose, created_at) VALUES (?,?,?,?)",
                (self.day(), model, purpose, iso(utcnow())),
            )
            return int(cur.lastrowid)

    def finish(
        self,
        usage_id: int,
        outcome: str,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
    ) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE llm_usage SET outcome=?, prompt_tokens=?, completion_tokens=?, latency_ms=? "
                "WHERE id=?",
                (outcome[:60], prompt_tokens, completion_tokens, latency_ms, usage_id),
            )

    def summary(self) -> dict[str, object]:
        rows = self.db.query(
            "SELECT model, purpose, outcome, COUNT(*) AS n FROM llm_usage WHERE usage_day=? "
            "GROUP BY model, purpose, outcome ORDER BY n DESC",
            (self.day(),),
        )
        return {
            "day_utc": self.day(),
            "used": self.used(),
            "budget": self.daily_budget,
            "generation_reserve": self.generation_reserve,
            "remaining_interactive": self.remaining("tutor"),
            "remaining_generation": self.remaining(GENERATION),
            "provider_exhausted": self.provider_exhausted(),
            "by_model": [dict(r) for r in rows],
        }
