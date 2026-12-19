from collections.abc import Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from openai import APIError, APITimeoutError, AsyncOpenAI

from deutsch_lehrer.agent.orchestrator import (
    RunStatus,
    TriggerType,
    TutorOrchestrator,
    TutorRequest,
)
from deutsch_lehrer.config import ConfigurationError, LLMSettings
from deutsch_lehrer.llm.models import Message, MessageRole, ToolDefinition
from deutsch_lehrer.llm.openai_compatible import OpenAICompatibleProvider
from deutsch_lehrer.llm.provider import LLMProviderError, LLMProviderTimeout
from deutsch_lehrer.memory.in_memory import InMemoryMemory
from deutsch_lehrer.tools.registry import ToolRegistry


def completion(
    *,
    content: str | None,
    tool_calls: Sequence[tuple[str, str, str]] = (),
    prompt_tokens: int = 5,
    completion_tokens: int = 3,
    reasoning_tokens: int = 0,
    finish_reason: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=content,
                    tool_calls=[
                        SimpleNamespace(
                            id=call_id,
                            function=SimpleNamespace(name=name, arguments=arguments),
                        )
                        for call_id, name, arguments in tool_calls
                    ],
                ),
                finish_reason=finish_reason,
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            completion_tokens_details=SimpleNamespace(
                reasoning_tokens=reasoning_tokens
            ),
        ),
        model="routed-model",
    )


def make_client(*responses: object) -> SimpleNamespace:
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(side_effect=list(responses)))
        ),
        close=AsyncMock(),
    )


def settings() -> LLMSettings:
    return LLMSettings(
        base_url="https://gateway.example/v1",
        api_key="test-gateway-token",
        model="german-tutor-model",
        timeout_seconds=12,
    )


@pytest.mark.asyncio
async def test_chat_completions_maps_native_tools_and_token_usage() -> None:
    client = make_client(
        completion(
            content=None,
            tool_calls=(("call-1", "retrieve", '{"topic":"Grammatik"}'),),
            reasoning_tokens=2,
            finish_reason="tool_calls",
        )
    )
    provider = OpenAICompatibleProvider(settings(), client=cast(AsyncOpenAI, client))
    tool = ToolDefinition(
        "retrieve",
        "Retrieve learning content.",
        {"type": "object", "properties": {"topic": {"type": "string"}}},
    )

    response = await provider.complete(
        (Message(role=MessageRole.USER, content="Was soll ich üben?"),),
        (tool,),
        max_output_tokens=77,
    )

    assert response.content is None
    assert response.tool_calls[0].name == "retrieve"
    assert response.tool_calls[0].arguments_json == '{"topic":"Grammatik"}'
    assert response.usage.prompt_tokens == 5
    assert response.usage.completion_tokens == 3
    assert response.usage.reasoning_tokens == 2
    assert response.model == "routed-model"
    assert response.finish_reason == "tool_calls"
    kwargs = client.chat.completions.create.await_args.kwargs
    assert kwargs["model"] == "german-tutor-model"
    assert kwargs["max_tokens"] == 77
    assert kwargs["tool_choice"] == "auto"
    assert kwargs["tools"][0]["function"]["name"] == "retrieve"


@pytest.mark.asyncio
async def test_orchestrator_runs_multi_step_conversation_through_gateway_adapter() -> (
    None
):
    client = make_client(
        completion(
            content=None,
            tool_calls=(("call-1", "retrieve", '{"topic":"Konnektoren"}'),),
        ),
        completion(content="Heute üben wir obwohl und trotzdem."),
    )
    provider = OpenAICompatibleProvider(settings(), client=cast(AsyncOpenAI, client))

    @dataclass(frozen=True)
    class RetrieveArguments:
        topic: str

    async def retrieve(arguments: RetrieveArguments) -> object:
        return {"topic": arguments.topic, "items": ["obwohl", "trotzdem"]}

    registry = ToolRegistry()
    registry.register(
        name="retrieve",
        description="Retrieve learning material by topic.",
        argument_type=RetrieveArguments,
        parameters={
            "type": "object",
            "properties": {"topic": {"type": "string"}},
            "required": ["topic"],
        },
        handler=retrieve,
    )
    tutor = TutorOrchestrator(provider, registry, InMemoryMemory())

    result = await tutor.run(
        TutorRequest(
            user_id="cli-user",
            trigger=TriggerType.LEARNER_MESSAGE,
            learner_message="Was soll ich wiederholen?",
        )
    )

    assert result.status is RunStatus.COMPLETED
    assert result.answer == "Heute üben wir obwohl und trotzdem."
    assert result.steps == 2
    assert result.tool_calls == 1
    assert result.usage.prompt_tokens == 10
    assert result.usage.completion_tokens == 6
    assert client.chat.completions.create.await_count == 2
    second_messages = client.chat.completions.create.await_args_list[1].kwargs[
        "messages"
    ]
    assert second_messages[-1]["role"] == "tool"
    assert '"obwohl"' in second_messages[-1]["content"]


@pytest.mark.asyncio
async def test_sdk_timeout_is_mapped_to_provider_timeout() -> None:
    client = make_client(
        APITimeoutError(request=cast(Any, SimpleNamespace(headers={})))
    )
    provider = OpenAICompatibleProvider(settings(), client=cast(AsyncOpenAI, client))

    with pytest.raises(LLMProviderTimeout, match="timed out"):
        await provider.complete((), (), max_output_tokens=20)


@pytest.mark.asyncio
async def test_sdk_api_errors_are_wrapped_without_exposing_provider_details() -> None:
    client = make_client(
        APIError(
            "sensitive gateway response",
            request=cast(Any, SimpleNamespace(headers={})),
            body=None,
        )
    )
    provider = OpenAICompatibleProvider(settings(), client=cast(AsyncOpenAI, client))

    with pytest.raises(LLMProviderError, match="LLM gateway Chat Completions"):
        await provider.complete((), (), max_output_tokens=20)


@pytest.mark.asyncio
async def test_gateway_timeout_is_reported_as_a_provider_failure() -> None:
    client = make_client(
        APITimeoutError(request=cast(Any, SimpleNamespace(headers={})))
    )
    provider = OpenAICompatibleProvider(settings(), client=cast(AsyncOpenAI, client))
    tutor = TutorOrchestrator(provider, ToolRegistry(), InMemoryMemory())

    result = await tutor.run(
        TutorRequest(
            user_id="cli-user",
            trigger=TriggerType.LEARNER_MESSAGE,
            learner_message="Hallo",
        )
    )

    assert result.status is RunStatus.FAILED
    assert result.error == "provider_timeout"
    assert "Tutor-Dienst" in result.answer


def test_llm_settings_load_gateway_values_without_openai_credentials() -> None:
    config = LLMSettings.from_env(
        {
            "LLM_API_KEY": "gateway-token",
            "LLM_MODEL": "local-model",
        }
    )

    assert config.base_url == "https://openrouter.ai/api/v1"
    assert config.api_key == "gateway-token"
    assert config.model == "local-model"


def test_llm_settings_require_gateway_key_and_model() -> None:
    with pytest.raises(ConfigurationError, match="LLM_API_KEY"):
        LLMSettings.from_env({"LLM_MODEL": "local-model"})
    with pytest.raises(ConfigurationError, match="LLM_MODEL"):
        LLMSettings.from_env({"LLM_API_KEY": "gateway-token"})


@pytest.mark.asyncio
async def test_sdk_client_uses_configured_gateway_and_disables_hidden_retries() -> None:
    client = SimpleNamespace(close=AsyncMock())
    with patch(
        "deutsch_lehrer.llm.openai_compatible.AsyncOpenAI",
        return_value=client,
    ) as sdk_constructor:
        provider = OpenAICompatibleProvider(settings())

    sdk_constructor.assert_called_once_with(
        api_key="test-gateway-token",
        base_url="https://gateway.example/v1",
        timeout=12,
        max_retries=0,
    )
    await provider.aclose()
    client.close.assert_awaited_once()
