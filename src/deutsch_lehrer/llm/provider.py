"""Asynchronous LLM provider contract and deterministic test provider."""

from collections.abc import Sequence
from typing import Protocol

from deutsch_lehrer.llm.models import (
    CompletionRequest,
    LLMResponse,
    Message,
    ToolDefinition,
)


class LLMProviderError(RuntimeError):
    """Raised when an LLM provider cannot complete a request."""


class LLMProviderTimeout(LLMProviderError):
    """Raised when a provider request times out."""


class LLMProvider(Protocol):
    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        max_output_tokens: int,
    ) -> LLMResponse:
        """Return one model response, including any native tool calls."""


class MockLLMProvider:
    """Return queued responses in order and retain requests for assertions."""

    def __init__(self, responses: Sequence[LLMResponse | Exception]) -> None:
        self._responses = list(responses)
        self._requests: list[CompletionRequest] = []

    @property
    def requests(self) -> tuple[CompletionRequest, ...]:
        return tuple(self._requests)

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        max_output_tokens: int,
    ) -> LLMResponse:
        self._requests.append(
            CompletionRequest(tuple(messages), tuple(tools), max_output_tokens)
        )
        if not self._responses:
            raise RuntimeError("Mock LLM provider has no queued responses")

        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response
