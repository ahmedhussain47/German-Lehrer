"""Persistent-memory contract used by the tutor orchestrator."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from deutsch_lehrer.llm.models import Message, TokenUsage


@dataclass(frozen=True, slots=True)
class MemorySnapshot:
    recent_messages: tuple[Message, ...] = ()
    learner_context: str = ""


@dataclass(frozen=True, slots=True)
class ModelUsageRecord:
    model: str
    usage: TokenUsage
    latency_ms: int


class MemoryInterface(Protocol):
    async def load_context(
        self,
        user_id: str,
        *,
        max_messages: int,
        query: str | None = None,
    ) -> MemorySnapshot:
        """Load bounded conversation history and a learner-context summary."""

    async def append_messages(self, user_id: str, messages: Sequence[Message]) -> None:
        """Persist the messages produced during one tutor interaction."""

    async def record_model_usage(
        self,
        user_id: str,
        *,
        model: str,
        usage: TokenUsage,
        latency_ms: int,
    ) -> None:
        """Persist usage and latency for one completed provider request."""
