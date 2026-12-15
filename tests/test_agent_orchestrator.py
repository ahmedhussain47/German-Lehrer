import asyncio
import logging
from dataclasses import dataclass

import pytest

from deutsch_lehrer.agent.orchestrator import (
    RunStatus,
    TriggerType,
    TutorOrchestrator,
    TutorRequest,
)
from deutsch_lehrer.agent.policy import ExecutionPolicy
from deutsch_lehrer.llm.models import (
    LLMResponse,
    Message,
    MessageRole,
    TokenUsage,
    ToolCall,
)
from deutsch_lehrer.llm.provider import (
    LLMProviderError,
    LLMProviderTimeout,
    MockLLMProvider,
)
from deutsch_lehrer.memory.interface import MemorySnapshot, ModelUsageRecord
from deutsch_lehrer.tools.registry import ToolRegistry


@dataclass(frozen=True)
class LookupArguments:
    topic: str


class FakeMemory:
    def __init__(self, snapshot: MemorySnapshot | None = None) -> None:
        self.snapshot = snapshot or MemorySnapshot()
        self.saved: list[Message] = []
        self.usage: list[ModelUsageRecord] = []
        self.loaded_user: str | None = None

    async def load_context(
        self,
        user_id: str,
        *,
        max_messages: int,
        query: str | None = None,
    ) -> MemorySnapshot:
        self.loaded_user = user_id
        assert max_messages > 0
        return self.snapshot

    async def append_messages(
        self, user_id: str, messages: tuple[Message, ...]
    ) -> None:
        assert user_id == self.loaded_user
        self.saved.extend(messages)

    async def record_model_usage(
        self, user_id: str, *, model: str, usage: TokenUsage, latency_ms: int
    ) -> None:
        self.usage.append(ModelUsageRecord(model, usage, latency_ms))


def register_lookup(registry: ToolRegistry, handler=None) -> list[str]:
    called: list[str] = []

    async def lookup(arguments: LookupArguments) -> object:
        called.append(arguments.topic)
        if handler is not None:
            return await handler(arguments)
        return {"topic": arguments.topic, "found": True}

    registry.register(
        name="retrieve_learning_context",
        description="Retrieve learning context for one topic.",
        argument_type=LookupArguments,
        parameters={
            "type": "object",
            "properties": {"topic": {"type": "string"}},
            "required": ["topic"],
            "additionalProperties": False,
        },
        handler=lookup,
    )
    return called


def tool_response(call: ToolCall) -> LLMResponse:
    return LLMResponse(None, (call,), TokenUsage(prompt_tokens=3, completion_tokens=1))


def final_response(content: str = "Lass uns heute Konnektoren üben.") -> LLMResponse:
    return LLMResponse(content, (), TokenUsage(prompt_tokens=4, completion_tokens=5))


@pytest.mark.asyncio
async def test_multi_step_tool_call_uses_memory_and_scheduled_trigger() -> None:
    call = ToolCall("call-1", "retrieve_learning_context", '{"topic":"Konnektoren"}')
    provider = MockLLMProvider([tool_response(call), final_response()])
    memory = FakeMemory(
        MemorySnapshot(
            recent_messages=(
                Message(MessageRole.ASSISTANT, "Wir haben Nebensätze geübt."),
            ),
            learner_context="Zuletzt gab es Fehler bei obwohl und trotzdem.",
        )
    )
    registry = ToolRegistry()
    called = register_lookup(registry)
    tutor = TutorOrchestrator(provider, registry, memory)

    result = await tutor.run(
        TutorRequest(user_id="learner-1", trigger=TriggerType.SCHEDULED)
    )

    assert result.status is RunStatus.COMPLETED
    assert result.steps == 2
    assert result.tool_calls == 1
    assert called == ["Konnektoren"]
    assert "Geplanter Lernzeitpunkt" in provider.requests[0].messages[-1].content
    assert "Lernstand" in provider.requests[0].messages[1].content
    assert provider.requests[1].messages[-1].role is MessageRole.TOOL
    assert '"found":true' in provider.requests[1].messages[-1].content
    assert memory.saved[-1].content == result.answer


@pytest.mark.asyncio
async def test_tool_failure_is_reported_to_model_and_agent_recovers() -> None:
    async def fail(_: LookupArguments) -> object:
        raise RuntimeError("private implementation detail")

    call = ToolCall("call-fail", "retrieve_learning_context", '{"topic":"Grammatik"}')
    provider = MockLLMProvider(
        [tool_response(call), final_response("Wir üben einen Beispielsatz.")]
    )
    memory = FakeMemory()
    registry = ToolRegistry()
    register_lookup(registry, fail)
    tutor = TutorOrchestrator(provider, registry, memory)

    result = await tutor.run(
        TutorRequest(
            "learner-1", TriggerType.LEARNER_MESSAGE, "Hilf mir mit Grammatik."
        )
    )

    assert result.status is RunStatus.COMPLETED
    assert result.answer == "Wir üben einen Beispielsatz."
    tool_message = provider.requests[1].messages[-1]
    assert tool_message.role is MessageRole.TOOL
    assert '"error":"execution_failed"' in tool_message.content
    assert "private implementation detail" not in tool_message.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_response",
    [
        LLMResponse(None, (), TokenUsage()),
        LLMResponse(None, (ToolCall("", "lookup", "{}"),), TokenUsage()),
    ],
)
async def test_malformed_provider_responses_fail_gracefully(
    bad_response: LLMResponse,
) -> None:
    provider = MockLLMProvider([bad_response])
    memory = FakeMemory()
    tutor = TutorOrchestrator(provider, ToolRegistry(), memory)

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Hallo")
    )

    assert result.status is RunStatus.FAILED
    assert result.error == "malformed_response"
    assert "zuverlässig verarbeiten" in result.answer


@pytest.mark.asyncio
async def test_provider_failure_returns_friendly_error_and_saves_user_message() -> None:
    provider = MockLLMProvider([LLMProviderError("provider unavailable")])
    memory = FakeMemory()
    tutor = TutorOrchestrator(provider, ToolRegistry(), memory)

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Guten Tag")
    )

    assert result.status is RunStatus.FAILED
    assert result.error == "provider_error"
    assert memory.saved[0].content == "Guten Tag"


@pytest.mark.asyncio
async def test_provider_timeout_is_not_reported_as_an_execution_limit() -> None:
    provider = MockLLMProvider([LLMProviderTimeout("gateway timeout")])
    memory = FakeMemory()
    tutor = TutorOrchestrator(provider, ToolRegistry(), memory)

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Hallo")
    )

    assert result.status is RunStatus.FAILED
    assert result.error == "provider_timeout"
    assert "Tutor-Dienst" in result.answer
    assert "Lernentscheidung" not in result.answer


@pytest.mark.asyncio
async def test_token_budget_caps_each_request_and_stops_after_usage_exceeds_budget() -> (
    None
):
    call = ToolCall("call-token", "retrieve_learning_context", '{"topic":"Grammatik"}')
    provider = MockLLMProvider(
        [
            LLMResponse(
                None, (call,), TokenUsage(prompt_tokens=3, completion_tokens=1)
            ),
            LLMResponse("Eine weitere Übung.", (), TokenUsage(prompt_tokens=2)),
        ]
    )
    memory = FakeMemory()
    registry = ToolRegistry()
    register_lookup(registry)
    tutor = TutorOrchestrator(
        provider,
        registry,
        memory,
        ExecutionPolicy(max_total_tokens=5, max_output_tokens=20),
    )

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Weiter bitte.")
    )

    assert result.status is RunStatus.LIMIT_REACHED
    assert result.error == "token_limit"
    assert [request.max_output_tokens for request in provider.requests] == [5, 1]
    assert result.usage.total_tokens == 6
    assert "interne Ausführungsgrenze" in result.answer
    assert "keine Lernentscheidung" in result.answer


@pytest.mark.asyncio
async def test_over_budget_tool_response_is_not_persisted_without_its_result() -> None:
    completed_call = ToolCall(
        "call-completed", "retrieve_learning_context", '{"topic":"Umwelt"}'
    )
    over_budget_call = ToolCall(
        "call-over-budget", "retrieve_learning_context", '{"topic":"Wortschatz"}'
    )
    provider = MockLLMProvider(
        [
            LLMResponse(
                None,
                (completed_call,),
                TokenUsage(prompt_tokens=2, completion_tokens=1),
            ),
            LLMResponse(
                None,
                (over_budget_call,),
                TokenUsage(prompt_tokens=2, completion_tokens=1),
            ),
        ]
    )
    memory = FakeMemory()
    registry = ToolRegistry()
    register_lookup(registry)
    tutor = TutorOrchestrator(
        provider, registry, memory, ExecutionPolicy(max_total_tokens=5)
    )

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Hilf mir.")
    )

    assert result.status is RunStatus.LIMIT_REACHED
    assert result.error == "token_limit"
    saved_calls = [call.id for message in memory.saved for call in message.tool_calls]
    saved_results = [
        message.tool_call_id
        for message in memory.saved
        if message.role is MessageRole.TOOL
    ]
    assert saved_calls == ["call-completed"]
    assert saved_results == ["call-completed"]
    assert memory.saved[-1].content == result.answer


@pytest.mark.asyncio
async def test_orphaned_tool_history_is_omitted_from_provider_context() -> None:
    dangling = ToolCall("call-dangling", "retrieve_learning_context", '{"topic":"Alt"}')
    valid = ToolCall("call-valid", "retrieve_learning_context", '{"topic":"Neu"}')
    mismatched = ToolCall(
        "call-mismatched", "retrieve_learning_context", '{"topic":"Falsch"}'
    )
    memory = FakeMemory(
        MemorySnapshot(
            recent_messages=(
                Message(MessageRole.USER, "Frühere Frage"),
                Message(MessageRole.ASSISTANT, "", tool_calls=(dangling,)),
                Message(MessageRole.USER, "Frühere Antwort"),
                Message(MessageRole.ASSISTANT, "", tool_calls=(valid,)),
                Message(
                    MessageRole.TOOL,
                    '{"ok":true}',
                    name=valid.name,
                    tool_call_id=valid.id,
                ),
                Message(MessageRole.ASSISTANT, "", tool_calls=(mismatched,)),
                Message(
                    MessageRole.TOOL,
                    "{}",
                    name="retrieve_learning_context",
                    tool_call_id="wrong-call-id",
                ),
            )
        )
    )
    provider = MockLLMProvider([final_response()])
    tutor = TutorOrchestrator(provider, ToolRegistry(), memory)

    await tutor.run(TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Weiter."))

    context_messages = provider.requests[0].messages
    sent_call_ids = {
        call.id for message in context_messages for call in message.tool_calls
    }
    sent_tool_ids = {
        message.tool_call_id
        for message in context_messages
        if message.role is MessageRole.TOOL
    }
    assert sent_call_ids == {"call-valid"}
    assert sent_tool_ids == {"call-valid"}
    assert any(message.content == "Frühere Frage" for message in context_messages)
    assert any(message.content == "Frühere Antwort" for message in context_messages)


@pytest.mark.asyncio
async def test_agent_emits_structured_lifecycle_and_tool_events(
    caplog: pytest.LogCaptureFixture,
) -> None:
    call = ToolCall("call-logged", "retrieve_learning_context", '{"topic":"B2"}')
    provider = MockLLMProvider([tool_response(call), final_response()])
    registry = ToolRegistry()
    register_lookup(registry)
    tutor = TutorOrchestrator(provider, registry, FakeMemory())

    with caplog.at_level(logging.INFO, logger="deutsch_lehrer.agent.orchestrator"):
        result = await tutor.run(
            TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Was üben wir?")
        )

    assert result.status is RunStatus.COMPLETED
    events = {getattr(record, "event_name", None) for record in caplog.records}
    assert {
        "tutor_run_started",
        "tutor_provider_request_started",
        "tutor_provider_request_completed",
        "tutor_tool_call_started",
        "tutor_tool_call_completed",
        "tutor_run_terminated",
    } <= events
    termination = next(
        record
        for record in caplog.records
        if getattr(record, "event_name", None) == "tutor_run_terminated"
    )
    assert termination.status == "completed"
    assert termination.termination_reason == "completed"
    assert termination.total_tokens == result.usage.total_tokens
    assert all("Was üben wir?" not in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_default_budget_allows_observed_multistep_turn() -> None:
    call = ToolCall("call-observed", "retrieve_learning_context", '{"topic":"Umwelt"}')
    provider = MockLLMProvider(
        [
            LLMResponse(
                None,
                (call,),
                TokenUsage(prompt_tokens=3396, completion_tokens=502),
            ),
            LLMResponse(
                "Die richtige Antwort ist environmentally friendly.",
                (),
                TokenUsage(prompt_tokens=3634, completion_tokens=288),
            ),
        ]
    )
    memory = FakeMemory()
    registry = ToolRegistry()
    register_lookup(registry)
    tutor = TutorOrchestrator(provider, registry, memory)

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Environment unfriendly")
    )

    assert result.status is RunStatus.COMPLETED
    assert result.usage.total_tokens == 7820
    assert result.answer == "Die richtige Antwort ist environmentally friendly."


@pytest.mark.asyncio
async def test_default_output_budget_allows_reasoning_and_tool_call_response() -> None:
    call = ToolCall("call-reasoning", "retrieve_learning_context", '{"topic":"B2"}')
    provider = MockLLMProvider(
        [
            LLMResponse(
                None,
                (call,),
                TokenUsage(
                    prompt_tokens=3000,
                    completion_tokens=1200,
                    reasoning_tokens=1000,
                ),
            ),
            final_response(),
        ]
    )
    registry = ToolRegistry()
    register_lookup(registry)
    tutor = TutorOrchestrator(provider, registry, FakeMemory())

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Wähle ein Thema.")
    )

    assert result.status is RunStatus.COMPLETED
    assert provider.requests[0].max_output_tokens >= 1200


@pytest.mark.asyncio
async def test_output_length_finish_reason_is_logged_as_a_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = MockLLMProvider(
        [
            LLMResponse(
                None,
                (),
                TokenUsage(
                    prompt_tokens=300,
                    completion_tokens=1000,
                    reasoning_tokens=1000,
                ),
                finish_reason="length",
            )
        ]
    )
    tutor = TutorOrchestrator(provider, ToolRegistry(), FakeMemory())

    with caplog.at_level(logging.WARNING, logger="deutsch_lehrer.agent.orchestrator"):
        result = await tutor.run(
            TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Lerne mit mir.")
        )

    assert result.status is RunStatus.LIMIT_REACHED
    assert result.error == "output_token_limit"
    event = next(
        record
        for record in caplog.records
        if getattr(record, "event_name", None) == "tutor_provider_output_limit_reached"
    )
    assert event.finish_reason == "length"
    assert event.completion_tokens == 1000


@pytest.mark.asyncio
async def test_tool_limit_prevents_execution_and_reports_limit() -> None:
    call = ToolCall("call-1", "retrieve_learning_context", '{"topic":"Wortschatz"}')
    provider = MockLLMProvider([tool_response(call)])
    memory = FakeMemory()
    registry = ToolRegistry()
    called = register_lookup(registry)
    tutor = TutorOrchestrator(
        provider, registry, memory, ExecutionPolicy(max_tool_calls=0)
    )

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Was soll ich lernen?")
    )

    assert result.status is RunStatus.LIMIT_REACHED
    assert result.error == "tool_call_limit"
    assert called == []
    assert provider.requests[0].tools == ()


@pytest.mark.asyncio
async def test_step_limit_does_not_execute_unreturnable_tool_call() -> None:
    call = ToolCall("call-step", "retrieve_learning_context", '{"topic":"Grammatik"}')
    provider = MockLLMProvider([tool_response(call)])
    memory = FakeMemory()
    registry = ToolRegistry()
    called = register_lookup(registry)
    tutor = TutorOrchestrator(provider, registry, memory, ExecutionPolicy(max_steps=1))

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Übe mit mir.")
    )

    assert result.status is RunStatus.LIMIT_REACHED
    assert result.error == "step_limit"
    assert called == []


@pytest.mark.asyncio
async def test_execution_timeout_returns_limit_status() -> None:
    class SlowProvider:
        async def complete(self, messages, tools, *, max_output_tokens):
            await asyncio.sleep(0.1)
            return final_response()

    tutor = TutorOrchestrator(
        SlowProvider(),
        ToolRegistry(),
        FakeMemory(),
        ExecutionPolicy(max_execution_seconds=0.01),
    )

    result = await tutor.run(
        TutorRequest("learner-1", TriggerType.LEARNER_MESSAGE, "Hallo")
    )

    assert result.status is RunStatus.LIMIT_REACHED
    assert result.error == "execution_time_limit"
    assert "interne Ausführungsgrenze" in result.answer
