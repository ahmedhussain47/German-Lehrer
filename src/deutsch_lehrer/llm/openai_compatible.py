"""OpenAI Chat Completions adapter for OpenAI-compatible gateways (legacy tutor)."""

import logging
from collections.abc import Sequence

from openai import APIError, APITimeoutError, AsyncOpenAI

from deutsch_lehrer.config import LLMSettings
from deutsch_lehrer.llm.models import (
    LLMResponse,
    Message,
    MessageRole,
    TokenUsage,
    ToolCall,
    ToolDefinition,
)
from deutsch_lehrer.llm.provider import LLMProviderError, LLMProviderTimeout

logger = logging.getLogger(__name__)


class OpenAICompatibleProvider:
    """Use the official async SDK against an OpenAI-compatible base URL."""

    def __init__(
        self, settings: LLMSettings, *, client: AsyncOpenAI | None = None
    ) -> None:
        self._settings = settings
        self._client = client or AsyncOpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            max_retries=0,
        )

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        max_output_tokens: int,
    ) -> LLMResponse:
        request: dict[str, object] = {
            "model": self._settings.model,
            "messages": [_serialize_message(message) for message in messages],
            "max_tokens": max_output_tokens,
        }
        if tools:
            request["tools"] = [_serialize_tool(tool) for tool in tools]
            request["tool_choice"] = "auto"

        try:
            completion = await self._client.chat.completions.create(**request)
        except APITimeoutError as exc:
            raise LLMProviderTimeout("LLM gateway request timed out") from exc
        except APIError as exc:
            status_code = getattr(exc, "status_code", None)
            logger.warning(
                "llm_request_failed",
                extra={
                    "event_name": "llm_request_failed",
                    "model": self._settings.model,
                    "error_type": type(exc).__name__,
                    "http_status": status_code
                    if isinstance(status_code, int)
                    else None,
                },
            )
            raise LLMProviderError("LLM gateway Chat Completions request failed") from exc

        if not completion.choices:
            raise LLMProviderError("LLM gateway returned no completion choices")

        usage = completion.usage
        if usage is None:
            raise LLMProviderError("LLM gateway response did not include token usage")
        try:
            usage_details = getattr(usage, "completion_tokens_details", None)
            token_usage = TokenUsage(
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                reasoning_tokens=(getattr(usage_details, "reasoning_tokens", 0) or 0),
            )
        except (AttributeError, TypeError, ValueError) as exc:
            raise LLMProviderError("LLM gateway returned invalid token usage") from exc

        message = completion.choices[0].message
        content = message.content
        if content is not None and not isinstance(content, str):
            raise LLMProviderError("LLM gateway returned invalid message content")

        try:
            tool_calls = tuple(
                ToolCall(
                    id=tool_call.id,
                    name=tool_call.function.name,
                    arguments_json=tool_call.function.arguments,
                )
                for tool_call in (message.tool_calls or ())
            )
        except (AttributeError, TypeError) as exc:
            raise LLMProviderError("LLM gateway returned malformed tool calls") from exc

        return LLMResponse(
            content,
            tool_calls,
            token_usage,
            model=getattr(completion, "model", None) or self._settings.model,
            finish_reason=getattr(completion.choices[0], "finish_reason", None),
        )

    async def aclose(self) -> None:
        await self._client.close()


def _serialize_message(message: Message) -> dict[str, object]:
    serialized: dict[str, object] = {
        "role": message.role.value,
        "content": message.content or None
        if message.role is MessageRole.ASSISTANT and message.tool_calls
        else message.content,
    }
    if message.role is MessageRole.TOOL:
        if message.tool_call_id is None:
            raise LLMProviderError("tool messages must include a tool_call_id")
        serialized["tool_call_id"] = message.tool_call_id
        if message.name:
            serialized["name"] = message.name
    elif message.name:
        serialized["name"] = message.name

    if message.role is MessageRole.ASSISTANT and message.tool_calls:
        serialized["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": call.arguments_json,
                },
            }
            for call in message.tool_calls
        ]
    return serialized


def _serialize_tool(tool: ToolDefinition) -> dict[str, object]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": dict(tool.parameters),
        },
    }
