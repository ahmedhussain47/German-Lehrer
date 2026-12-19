"""Daily LLM request budgets, one per provider, persisted in SQLite.

Free tiers cap requests per day (OpenRouter: across all free models; Gemini: per
project and model). Every HTTP attempt (including retries and failures) is counted
against the provider that received it. Part of each budget is reserved for vocabulary
generation so notifications never starve. ``BudgetBook`` adds the providers up.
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
        provider: str = "openrouter",
    ) -> None:
        self.db = db
        self.daily_budget = daily_budget
        self.generation_reserve = min(generation_reserve, daily_budget)
        self._clock = clock
        self.provider = provider
        # OpenRouter keeps the Phase 1 key so an exhaustion recorded today still counts.
        self._exhausted_key = (
            EXHAUSTED_KEY if provider == "openrouter" else f"{EXHAUSTED_KEY}:{provider}"
        )

    def day(self) -> str:
        return self._clock().astimezone(UTC).date().isoformat()

    def used(self, purpose: str | None = None) -> int:
        if purpose is None:
            return int(self.db.scalar(
                "SELECT COUNT(*) FROM llm_usage WHERE usage_day=? AND provider=?",
                (self.day(), self.provider),
            ))
        return int(self.db.scalar(
            "SELECT COUNT(*) FROM llm_usage WHERE usage_day=? AND provider=? AND purpose=?",
            (self.day(), self.provider, purpose),
        ))

    def _flag(self, key: str) -> bool:
        return self.db.scalar("SELECT value FROM app_state WHERE key=?", (key,)) == self.day()

    def _set_flag(self, key: str) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO app_state(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, self.day(), iso(utcnow())),
            )

    def provider_exhausted(self) -> bool:
        return self._flag(self._exhausted_key)

    def mark_provider_exhausted(self) -> None:
        self._set_flag(self._exhausted_key)

    def model_exhausted(self, model: str) -> bool:
        return self.provider_exhausted() or self._flag(f"{self._exhausted_key}:{model}")

    def mark_model_exhausted(self, model: str) -> None:
        self._set_flag(f"{self._exhausted_key}:{model}")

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
                "INSERT INTO llm_usage(usage_day, provider, model, purpose, created_at) "
                "VALUES (?,?,?,?,?)",
                (self.day(), self.provider, model, purpose, iso(utcnow())),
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
            "SELECT provider, model, purpose, outcome, COUNT(*) AS n FROM llm_usage "
            "WHERE usage_day=? AND provider=? "
            "GROUP BY model, purpose, outcome ORDER BY n DESC",
            (self.day(), self.provider),
        )
        return {
            "provider": self.provider,
            "day_utc": self.day(),
            "used": self.used(),
            "budget": self.daily_budget,
            "generation_reserve": self.generation_reserve,
            "remaining_interactive": self.remaining("tutor"),
            "remaining_generation": self.remaining(GENERATION),
            "provider_exhausted": self.provider_exhausted(),
            "by_model": [dict(r) for r in rows],
        }


class BudgetBook:
    """All provider budgets together: what the bot and the Mini App ask about."""

    def __init__(self, budgets: dict[str, LLMBudget]) -> None:
        self.budgets = budgets

    def __getitem__(self, provider: str) -> LLMBudget:
        return self.budgets[provider]

    def remaining(self, purpose: str = "tutor") -> int:
        return sum(b.remaining(purpose) for b in self.budgets.values())

    def used(self, purpose: str | None = None) -> int:
        return sum(b.used(purpose) for b in self.budgets.values())

    def summary(self) -> dict[str, object]:
        providers = {name: b.summary() for name, b in self.budgets.items()}
        return {
            "used": self.used(),
            "budget": sum(b.daily_budget for b in self.budgets.values()),
            "remaining_interactive": self.remaining("tutor"),
            "remaining_generation": self.remaining(GENERATION),
            "providers": providers,
            "by_model": [row for p in providers.values() for row in p["by_model"]],  # type: ignore[union-attr]
        }
