"""Execution limits for a single tutor run."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    max_steps: int = 8
    max_tool_calls: int = 8
    max_total_tokens: int = 16000
    max_output_tokens: int = 3000
    max_execution_seconds: float = 45.0
    max_context_messages: int = 20

    def __post_init__(self) -> None:
        for name in (
            "max_steps",
            "max_tool_calls",
            "max_total_tokens",
            "max_output_tokens",
            "max_context_messages",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if value < (0 if name == "max_tool_calls" else 1):
                raise ValueError(
                    f"{name} must be {'non-negative' if name == 'max_tool_calls' else 'positive'}"
                )

        if (
            isinstance(self.max_execution_seconds, bool)
            or not isinstance(self.max_execution_seconds, (int, float))
            or not isfinite(self.max_execution_seconds)
            or self.max_execution_seconds <= 0
        ):
            raise ValueError("max_execution_seconds must be a positive finite number")
