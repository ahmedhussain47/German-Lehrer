import json
from pathlib import Path
from uuid import uuid4

import pytest
from fsrs import Scheduler

from deutsch_lehrer.agent.orchestrator import (
    RunStatus,
    TriggerType,
    TutorOrchestrator,
    TutorRequest,
)
from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    Flashcard,
)
from deutsch_lehrer.llm.models import LLMResponse, TokenUsage, ToolCall
from deutsch_lehrer.llm.provider import MockLLMProvider
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory
from deutsch_lehrer.tools.domain import register_learning_tools
from deutsch_lehrer.tools.registry import ToolRegistry

TOOL_NAMES = {
    "get_learner_profile",
    "get_learning_history",
    "get_recurring_mistakes",
    "get_due_reviews",
    "save_exercise",
    "record_evaluation",
    "update_learning_progress",
    "schedule_review",
    "get_learning_statistics",
}


@pytest.fixture
def memory(tmp_path: Path) -> SQLiteMemory:
    return SQLiteMemory(
        tmp_path / "memory.sqlite3",
        fsrs_scheduler=Scheduler(enable_fuzzing=False),
    )


def register(memory: SQLiteMemory, user_id: str = "learner-a") -> ToolRegistry:
    registry = ToolRegistry()
    register_learning_tools(registry, memory, user_id)
    return registry


async def execute(
    registry: ToolRegistry, name: str, arguments: dict[str, object] | None = None
) -> dict[str, object]:
    result = await registry.execute(
        ToolCall(
            id="test-call",
            name=name,
            arguments_json=json.dumps(arguments or {}, ensure_ascii=False),
        )
    )
    return json.loads(result.content)


def exercise_arguments(**overrides: object) -> dict[str, object]:
    arguments: dict[str, object] = {
        "category": Category.GRAMMAR.value,
        "exercise_type": ExerciseType.FILL_IN_THE_BLANK.value,
        "cefr_level": CEFRLevel.B2.value,
        "topic": "Subordinate clauses",
        "question": "Ergänze: Ich bleibe zu Hause, ___ es regnet.",
        "correct_answer": "obwohl",
        "accepted_answers": [],
        "german_example_sentence": "Obwohl es regnet, gehe ich spazieren.",
        "english_example_translation": "Although it is raining, I am going for a walk.",
        "explanation": "Obwohl introduces a subordinate clause with the finite verb at the end.",
        "multiple_choice_options": [],
        "tags": ["connectors", "word order"],
    }
    arguments.update(overrides)
    return arguments


async def save(registry: ToolRegistry, **overrides: object) -> dict[str, object]:
    result = await execute(registry, "save_exercise", exercise_arguments(**overrides))
    assert result["ok"] is True
    return result["result"]  # type: ignore[return-value]


async def record(
    registry: ToolRegistry,
    exercise_id: str,
    *,
    attempt_id: str | None = None,
    score: float = 0.9,
    mistakes: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    result = await execute(
        registry,
        "record_evaluation",
        {
            "exercise_id": exercise_id,
            "attempt_id": attempt_id or str(uuid4()),
            "learner_answer": "obwohl",
            "correction": "Richtig: obwohl. Im Nebensatz steht das finite Verb am Ende.",
            "assessment": "Correct answer.",
            "score": score,
            "mistakes": mistakes or [],
        },
    )
    return result


@pytest.mark.asyncio
async def test_registers_all_nine_typed_tools(memory: SQLiteMemory) -> None:
    registry = register(memory)

    assert {definition.name for definition in registry.definitions} == TOOL_NAMES
    assert all(
        definition.parameters["additionalProperties"] is False
        for definition in registry.definitions
    )


@pytest.mark.asyncio
async def test_save_prevents_duplicates_and_withholds_answer(
    memory: SQLiteMemory,
) -> None:
    registry = register(memory)
    first = await save(registry)
    duplicate = await save(registry)
    due = await execute(registry, "get_due_reviews")

    assert first["created"] is True
    assert duplicate["created"] is False
    assert duplicate["exercise_id"] == first["exercise_id"]
    assert "correct_answer" not in str(first)
    assert "obwohl" not in str(due)
    assert len(due["result"]) == 1  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_profile_history_and_mistake_tools_are_learner_scoped(
    memory: SQLiteMemory,
) -> None:
    learner_a = register(memory, "learner-a")
    learner_b = register(memory, "learner-b")
    saved = await save(learner_a)
    await record(
        learner_a,
        str(saved["exercise_id"]),
        mistakes=[
            {
                "key": "subordinate_verb_position",
                "description": "Finite verb placed before the end of the subordinate clause.",
            }
        ],
    )
    await memory.add_goal("learner-a", "Pass Goethe B2")
    profile = await execute(learner_a, "get_learner_profile")
    history = await execute(
        learner_a,
        "get_learning_history",
        {"query": "subordinate clauses", "limit": 5},
    )
    mistakes = await execute(learner_a, "get_recurring_mistakes")
    other_history = await execute(learner_b, "get_learning_history")

    assert profile["result"]["goals"] == ["Pass Goethe B2"]  # type: ignore[index]
    assert history["ok"] is True
    assert len(history["result"]) == 1  # type: ignore[arg-type]
    assert mistakes["result"][0]["frequency"] == 1  # type: ignore[index]
    assert mistakes["result"][0]["key"] == "subordinate_verb_position"  # type: ignore[index]
    assert other_history["result"] == []


@pytest.mark.asyncio
async def test_evaluation_is_validated_and_idempotent(memory: SQLiteMemory) -> None:
    registry = register(memory)
    saved = await save(registry)
    exercise_id = str(saved["exercise_id"])
    attempt_id = str(uuid4())

    missing = await record(register(memory, "other-learner"), exercise_id)
    first = await record(registry, exercise_id, attempt_id=attempt_id)
    duplicate = await execute(
        registry,
        "record_evaluation",
        {
            "exercise_id": exercise_id,
            "attempt_id": attempt_id,
            "learner_answer": "different duplicate",
            "correction": "different correction",
            "assessment": "incorrect",
            "score": 0.0,
            "mistakes": [],
        },
    )
    history = await memory.search_learning_history("learner-a")

    assert missing["ok"] is False
    assert first["result"]["recorded"] is True  # type: ignore[index]
    assert duplicate["result"]["recorded"] is False  # type: ignore[index]
    assert len(history) == 1
    assert history[0]["learner_answer"] == "obwohl"


@pytest.mark.asyncio
async def test_progress_requires_matching_recorded_evidence_and_derives_level(
    memory: SQLiteMemory,
) -> None:
    registry = register(memory)
    saved = await save(registry)
    exercise_id = str(saved["exercise_id"])
    events = [await record(registry, exercise_id, score=0.9) for _ in range(3)]
    history = await memory.search_learning_history("learner-a", limit=10)
    event_ids = [str(item["event_id"]) for item in history]

    insufficient = await execute(
        registry,
        "update_learning_progress",
        {"skill": "Subordinate clauses", "evidence_event_ids": event_ids[:2]},
    )
    estimate = await execute(
        registry,
        "update_learning_progress",
        {"skill": "Subordinate clauses", "evidence_event_ids": event_ids},
    )
    unsupported = await execute(
        registry,
        "update_learning_progress",
        {"skill": "Vocabulary", "evidence_event_ids": event_ids},
    )
    profile = await memory.get_profile("learner-a")

    assert all(item["ok"] for item in events)
    assert insufficient["ok"] is False
    assert estimate["ok"] is True
    assert estimate["result"]["cefr_level"] == "B2"  # type: ignore[index]
    assert estimate["result"]["evidence_count"] == 3  # type: ignore[index]
    assert 0 < estimate["result"]["confidence"] <= 1  # type: ignore[index]
    assert unsupported["ok"] is False
    assert profile["proficiency_estimates"][0]["cefr_level"] == "B2"  # type: ignore[index]


@pytest.mark.asyncio
async def test_fsrs_schedule_uses_learner_rating_and_is_idempotent(
    memory: SQLiteMemory,
) -> None:
    registry = register(memory)
    saved = await save(registry)
    exercise_id = str(saved["exercise_id"])
    await record(registry, exercise_id, score=0.96)

    scheduled = await execute(
        registry,
        "schedule_review",
        {"exercise_id": exercise_id, "rating": "hard"},
    )
    repeated = await execute(
        registry,
        "schedule_review",
        {"exercise_id": exercise_id, "rating": "easy"},
    )
    due = await execute(registry, "get_due_reviews")
    stats = await execute(registry, "get_learning_statistics", {"days": 30})

    assert scheduled["ok"] is True
    assert scheduled["result"]["scheduled"] is True  # type: ignore[index]
    assert scheduled["result"]["rating"] == "hard"  # type: ignore[index]
    assert repeated["result"]["scheduled"] is False  # type: ignore[index]
    assert due["result"] == []
    assert stats["result"]["exercise_count"] == 1  # type: ignore[index]
    assert stats["result"]["average_score"] == pytest.approx(0.96)  # type: ignore[index]


@pytest.mark.asyncio
async def test_invalid_exercise_and_proficiency_claims_do_not_change_state(
    memory: SQLiteMemory,
) -> None:
    registry = register(memory)
    invalid = await execute(
        registry,
        "save_exercise",
        exercise_arguments(category="not-a-category"),
    )
    invalid_progress = await execute(
        registry,
        "update_learning_progress",
        {"skill": "Subordinate clauses", "evidence_event_ids": ["fabricated"]},
    )

    assert invalid["ok"] is False
    assert invalid_progress["ok"] is False
    assert await memory.get_profile("learner-a") == {
        "goals": [],
        "preferences": {},
        "observations": [],
        "proficiency_estimates": [],
        "weaknesses": [],
    }


@pytest.mark.asyncio
async def test_invalid_generated_exercise_reports_actionable_tool_error(
    memory: SQLiteMemory,
) -> None:
    registry = register(memory)
    duplicate_answer = await execute(
        registry,
        "save_exercise",
        exercise_arguments(accepted_answers=["obwohl"]),
    )
    wrong_optional_type = await execute(
        registry,
        "save_exercise",
        exercise_arguments(multiple_choice_options="None"),
    )

    assert duplicate_answer["ok"] is False
    assert duplicate_answer["error"] == "invalid_arguments"
    assert "must be unique" in duplicate_answer["message"]
    assert wrong_optional_type["ok"] is False
    assert wrong_optional_type["error"] == "invalid_arguments"
    assert "wrong type" in wrong_optional_type["message"]
    assert await memory.get_due_reviews("learner-a") == ()


@pytest.mark.asyncio
async def test_invalid_evaluation_score_does_not_create_learning_evidence(
    memory: SQLiteMemory,
) -> None:
    registry = register(memory)
    saved = await save(registry)
    result = await execute(
        registry,
        "record_evaluation",
        {
            "exercise_id": str(saved["exercise_id"]),
            "attempt_id": str(uuid4()),
            "learner_answer": "obwohl",
            "correction": "Correct.",
            "assessment": "Correct.",
            "score": 1.2,
            "mistakes": [],
        },
    )

    assert result["ok"] is False
    assert await memory.search_learning_history("learner-a") == ()


@pytest.mark.asyncio
async def test_mocked_agent_can_save_and_present_a_contextual_exercise(
    memory: SQLiteMemory,
) -> None:
    arguments = exercise_arguments()
    provider = MockLLMProvider(
        [
            LLMResponse(
                content=None,
                tool_calls=(
                    ToolCall(
                        id="save-1",
                        name="save_exercise",
                        arguments_json=json.dumps(arguments, ensure_ascii=False),
                    ),
                ),
                usage=TokenUsage(20, 10),
            ),
            LLMResponse(
                content="Ergänze: Ich bleibe zu Hause, ___ es regnet.",
                tool_calls=(),
                usage=TokenUsage(25, 12),
            ),
        ]
    )
    tools = register(memory)
    tutor = TutorOrchestrator(provider, tools, memory)

    result = await tutor.run(
        TutorRequest(
            user_id="learner-a",
            trigger=TriggerType.LEARNER_MESSAGE,
            learner_message="Gib mir eine Übung zu obwohl.",
        )
    )

    assert result.status is RunStatus.COMPLETED
    assert "___" in result.answer
    assert result.tool_calls == 1
    assert {tool.name for tool in provider.requests[0].tools} == TOOL_NAMES
    exercises = await memory.get_due_reviews("learner-a")
    assert len(exercises) == 1
    assert exercises[0]["question"] == arguments["question"]
    assert "correct_answer" not in exercises[0]


def test_exercise_model_is_validated_before_persistence() -> None:
    with pytest.raises(ValueError, match="include the correct answer"):
        Flashcard(
            category=Category.GRAMMAR,
            exercise_type=ExerciseType.MULTIPLE_CHOICE,
            cefr_level=CEFRLevel.B2,
            topic="Grammar",
            question="Choose",
            correct_answer="obwohl",
            multiple_choice_options=("weil", "dass"),
            german_example_sentence="Obwohl es regnet, gehe ich.",
            english_example_translation="Although it is raining, I am going.",
            explanation="Word order.",
            content_source="test",
        )
