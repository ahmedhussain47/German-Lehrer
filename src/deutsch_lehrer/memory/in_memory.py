"""Ephemeral conversation memory for CLI sessions and local testing."""

from collections.abc import Sequence

from deutsch_lehrer.llm.models import Message, TokenUsage
from deutsch_lehrer.memory.interface import MemorySnapshot, ModelUsageRecord


class InMemoryMemory:
    """Keep conversation messages in process memory; nothing is persisted."""

    def __init__(self) -> None:
        self._messages: dict[str, list[Message]] = {}
        self.model_usage: dict[str, list[ModelUsageRecord]] = {}

    async def load_context(
        self,
        user_id: str,
        *,
        max_messages: int,
        query: str | None = None,
    ) -> MemorySnapshot:
        messages = self._messages.get(user_id, [])
        return MemorySnapshot(recent_messages=tuple(messages[-max_messages:]))

    async def append_messages(self, user_id: str, messages: Sequence[Message]) -> None:
        self._messages.setdefault(user_id, []).extend(messages)

    async def record_model_usage(
        self,
        user_id: str,
        *,
        model: str,
        usage: TokenUsage,
        latency_ms: int,
    ) -> None:
        self.model_usage.setdefault(user_id, []).append(
            ModelUsageRecord(model, usage, latency_ms)
        )
