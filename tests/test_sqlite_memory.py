import asyncio
import hashlib
import sqlite3
from pathlib import Path

import pytest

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
    LearningMode,
)
from deutsch_lehrer.llm.models import (
    LLMResponse,
    Message,
    MessageRole,
    TokenUsage,
    ToolCall,
)
from deutsch_lehrer.llm.provider import MockLLMProvider
from deutsch_lehrer.memory.sqlite_memory import (
    _MIGRATIONS,
    CURRENT_SCHEMA_VERSION,
    ActiveMiniAppActivityError,
    EvaluationAttemptConflict,
    InitDataReplayError,
    Mistake,
    SQLiteMemory,
)
from deutsch_lehrer.tools.registry import ToolRegistry


async def record_event(
    memory: SQLiteMemory,
    user_id: str,
    event_id: str,
    *,
    topic: str = "Subordinate clauses",
    score: float = 0.75,
    mistakes: tuple[Mistake, ...] = (),
) -> bool:
    return await memory.record_learning_event(
        user_id,
        event_id=event_id,
        topic=topic,
        exercise={
            "question": "Complete the sentence with obwohl.",
            "format": "fill_in_the_blank",
        },
        learner_answer="Ich bleibe zu Hause, obwohl es regnet.",
        correction="The answer is correct.",
        evaluation_result={"correct": True, "feedback": "Good word order."},
        score=score,
        mistakes=mistakes,
    )


@pytest.mark.asyncio
async def test_profile_history_conversation_and_usage_persist_across_restarts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "memory.sqlite3"
    memory = SQLiteMemory(path)
    assert await memory.add_goal("learner-a", "Pass Goethe B2")
    assert not await memory.add_goal("learner-a", "pass goethe b2")
    await memory.set_preference("learner-a", "explanation_language", "English")
    await memory.record_observation(
        "learner-a",
        kind="self_report",
        topic="Grammar",
        details={"statement": "I find subordinate clauses difficult."},
    )
    await memory.set_proficiency_estimate(
        "learner-a",
        skill="Subordinate clauses",
        cefr_level=CEFRLevel.B1,
        confidence=0.7,
        evidence_count=3,
        evidence_summary="Estimated from three recent exercises.",
    )
    await record_event(
        memory,
        "learner-a",
        "event-1",
        mistakes=(
            Mistake("verb_position", "Finite verb placed incorrectly", "obwohl"),
        ),
    )
    await memory.record_model_usage(
        "learner-a",
        model="nemotron-free",
        usage=TokenUsage(120, 80, 31),
        latency_ms=932,
    )
    conversation = (
        Message(MessageRole.USER, "Erkläre obwohl."),
        Message(
            MessageRole.ASSISTANT,
            "",
            tool_calls=(ToolCall("tool-1", "retrieve_lesson", '{"topic":"obwohl"}'),),
        ),
        Message(
            MessageRole.TOOL,
            '{"result":"Subordinate clause"}',
            name="retrieve_lesson",
            tool_call_id="tool-1",
        ),
        Message(MessageRole.ASSISTANT, "Obwohl es regnet, bleibe ich zu Hause."),
    )
    await memory.append_messages("learner-a", conversation)

    restarted = SQLiteMemory(path)
    snapshot = await restarted.load_context(
        "learner-a", max_messages=10, query="obwohl"
    )
    profile = await restarted.get_profile("learner-a")
    history = await restarted.search_learning_history("learner-a", query="obwohl")
    usage = await restarted.get_model_usage("learner-a")

    assert snapshot.recent_messages == conversation
    assert "Pass Goethe B2" in snapshot.learner_context
    assert "I find subordinate clauses difficult" in snapshot.learner_context
    assert '"cefr_level":"B1"' in snapshot.learner_context
    assert profile["observations"] and profile["proficiency_estimates"]
    assert profile["weaknesses"][0]["frequency"] == 1
    assert history[0]["learner_answer"] == "Ich bleibe zu Hause, obwohl es regnet."
    assert usage[0]["model"] == "nemotron-free"
    assert usage[0]["reasoning_tokens"] == 31

    with sqlite3.connect(path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == CURRENT_SCHEMA_VERSION


@pytest.mark.asyncio
async def test_context_retrieval_is_relevant_and_limits_recent_messages(
    tmp_path: Path,
) -> None:
    memory = SQLiteMemory(tmp_path / "memory.sqlite3")
    await record_event(
        memory,
        "learner-a",
        "connector-event",
        topic="Obwohl subordinate clauses",
    )
    await memory.record_learning_event(
        "learner-a",
        event_id="packaging-event",
        topic="Sustainable packaging",
        exercise={"question": "How can packaging waste be reduced?"},
        learner_answer="Use reusable containers.",
        correction="Correct.",
        evaluation_result={"correct": True},
        score=1.0,
    )
    messages = tuple(
        Message(MessageRole.USER, f"Question {index}") for index in range(5)
    )
    await memory.append_messages("learner-a", messages)

    snapshot = await memory.load_context("learner-a", max_messages=2, query="obwohl")
    relevant_history = await memory.search_learning_history("learner-a", query="obwohl")

    assert snapshot.recent_messages == messages[-2:]
    assert "Obwohl subordinate clauses" in snapshot.learner_context
    assert "Sustainable packaging" not in snapshot.learner_context
    assert [entry["event_id"] for entry in relevant_history] == ["connector-event"]


@pytest.mark.asyncio
async def test_learner_data_is_isolated_by_user_id(tmp_path: Path) -> None:
    memory = SQLiteMemory(tmp_path / "memory.sqlite3")
    await memory.add_goal("learner-a", "Prepare for Goethe B2")
    await memory.set_preference("learner-a", "language", "English")
    await memory.record_observation(
        "learner-a",
        kind="self_report",
        details={"note": "Needs more connector practice."},
    )
    await record_event(memory, "learner-a", "a-event", topic="Connectors")
    await record_event(memory, "learner-b", "b-event", topic="Vocabulary")
    await memory.append_messages(
        "learner-a", (Message(MessageRole.USER, "Private learner A message"),)
    )
    await memory.append_messages(
        "learner-b", (Message(MessageRole.USER, "Private learner B message"),)
    )

    context_a = await memory.load_context("learner-a", max_messages=5)
    context_b = await memory.load_context("learner-b", max_messages=5)
    profile_b = await memory.get_profile("learner-b")
    history_b = await memory.search_learning_history("learner-b")

    assert "Prepare for Goethe B2" in context_a.learner_context
    assert "Private learner A" in context_a.recent_messages[0].content
    assert "Private learner A" not in context_b.learner_context
    assert "Private learner B" in context_b.recent_messages[0].content
    assert profile_b["goals"] == []
    assert history_b[0]["event_id"] == "b-event"


@pytest.mark.asyncio
async def test_duplicate_learning_events_do_not_double_count_evidence(
    tmp_path: Path,
) -> None:
    memory = SQLiteMemory(tmp_path / "memory.sqlite3")
    mistake = Mistake("verb_position", "Finite verb is misplaced", "obwohl")

    assert await record_event(
        memory, "learner-a", "same-event", score=0.4, mistakes=(mistake,)
    )
    assert not await record_event(
        memory, "learner-a", "same-event", score=1.0, mistakes=(mistake,)
    )

    history = await memory.search_learning_history("learner-a")
    mastery = await memory.get_topic_mastery("learner-a")
    mistakes = await memory.get_mistakes("learner-a")
    assert len(history) == 1
    assert mastery[0]["evidence_count"] == 1
    assert mastery[0]["mastery_score"] == pytest.approx(0.4)
    assert mistakes[0]["frequency"] == 1


@pytest.mark.asyncio
async def test_learning_event_updates_mastery_and_mistake_frequency(
    tmp_path: Path,
) -> None:
    memory = SQLiteMemory(tmp_path / "memory.sqlite3")
    mistake = Mistake("verb_position", "Finite verb is misplaced", "obwohl")

    await record_event(memory, "learner-a", "event-1", score=0.4, mistakes=(mistake,))
    await record_event(memory, "learner-a", "event-2", score=0.8, mistakes=(mistake,))

    mastery = await memory.get_topic_mastery("learner-a")
    mistakes = await memory.get_mistakes("learner-a")
    assert mastery[0]["evidence_count"] == 2
    assert mastery[0]["mastery_score"] == pytest.approx(0.6)
    assert mistakes[0]["frequency"] == 2
    assert mistakes[0]["last_occurrence"]


@pytest.mark.asyncio
async def test_failed_mistake_write_rolls_back_whole_learning_transaction(
    tmp_path: Path,
) -> None:
    path = tmp_path / "memory.sqlite3"
    memory = SQLiteMemory(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TRIGGER reject_mistake
            BEFORE INSERT ON recurring_mistakes
            BEGIN
                SELECT RAISE(ABORT, 'forced test failure');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="forced test failure"):
        await record_event(
            memory,
            "learner-a",
            "rollback-event",
            mistakes=(Mistake("verb_position", "Misplaced finite verb"),),
        )

    assert await memory.search_learning_history("learner-a") == ()
    assert await memory.get_topic_mastery("learner-a") == ()
    assert await memory.get_mistakes("learner-a") == ()


@pytest.mark.asyncio
async def test_observations_and_inferred_proficiency_are_stored_separately(
    tmp_path: Path,
) -> None:
    memory = SQLiteMemory(tmp_path / "memory.sqlite3")
    await memory.record_observation(
        "learner-a",
        kind="self_report",
        topic="Connectors",
        details={"statement": "I am confident with connectors."},
    )

    profile = await memory.get_profile("learner-a")
    assert profile["observations"]
    assert profile["proficiency_estimates"] == []

    await memory.set_proficiency_estimate(
        "learner-a",
        skill="Connectors",
        cefr_level=CEFRLevel.B2,
        confidence=0.65,
        evidence_count=4,
        evidence_summary="Estimated from recorded answers.",
    )
    updated = await memory.get_profile("learner-a")

    assert updated["observations"] == profile["observations"]
    assert updated["proficiency_estimates"][0]["cefr_level"] == "B2"
    assert updated["proficiency_estimates"][0]["confidence"] == pytest.approx(0.65)


@pytest.mark.asyncio
async def test_orchestrator_persists_provider_usage_with_reasoning_tokens(
    tmp_path: Path,
) -> None:
    memory = SQLiteMemory(tmp_path / "memory.sqlite3")
    provider = MockLLMProvider(
        [
            LLMResponse(
                "Heute üben wir Nebensätze.",
                (),
                TokenUsage(prompt_tokens=21, completion_tokens=13, reasoning_tokens=5),
                model="nemotron-free",
            )
        ]
    )
    tutor = TutorOrchestrator(provider, ToolRegistry(), memory)

    result = await tutor.run(
        TutorRequest(
            "learner-a", TriggerType.LEARNER_MESSAGE, "Hilf mir mit Nebensätzen."
        )
    )

    usage = await memory.get_model_usage("learner-a")
    assert result.status is RunStatus.COMPLETED
    assert len(usage) == 1
    assert usage[0]["model"] == "nemotron-free"
    assert usage[0]["prompt_tokens"] == 21
    assert usage[0]["completion_tokens"] == 13
    assert usage[0]["reasoning_tokens"] == 5
    assert usage[0]["latency_ms"] >= 0


@pytest.mark.asyncio
async def test_existing_schema_is_migrated_without_losing_learning_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as connection:
        for statement in _MIGRATIONS[1]:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")
        connection.execute(
            """
            INSERT INTO learner_profiles (user_id, created_at, updated_at)
            VALUES ('learner-a', '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00')
            """
        )
        connection.execute(
            """
            INSERT INTO learning_history
                (user_id, event_id, topic, topic_key, exercise_json, learner_answer,
                 correction, evaluation_result_json, score, created_at)
            VALUES ('learner-a', 'existing-event', 'Connectors', 'connectors',
                    '{}', 'Antwort', 'Korrektur', '{}', 0.8,
                    '2026-01-01T00:00:00+00:00')
            """
        )

    memory = SQLiteMemory(path)
    history = await memory.search_learning_history("learner-a")
    with sqlite3.connect(path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]

    assert version == CURRENT_SCHEMA_VERSION
    assert [item["event_id"] for item in history] == ["existing-event"]


@pytest.mark.asyncio
async def test_telegram_session_and_notification_preference_survive_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "telegram.sqlite3"
    memory = SQLiteMemory(path)
    exercise = Flashcard(
        category=Category.GRAMMAR,
        exercise_type=ExerciseType.OPEN_ENDED,
        cefr_level=CEFRLevel.B2,
        topic="Nebensätze",
        question="Formuliere einen Satz mit obwohl.",
        correct_answer="Obwohl es regnet, gehe ich spazieren.",
        german_example_sentence="Obwohl es regnet, gehe ich spazieren.",
        english_example_translation="Although it is raining, I am going for a walk.",
        explanation="Obwohl introduces a subordinate clause.",
        content_source="test",
        grammatical_details=(
            "The finite verb goes to the end of the subordinate clause.",
        ),
        collocations=("obwohl es regnet",),
    )
    saved = await memory.save_exercise("learner-a", exercise)
    await memory.save_telegram_session(
        "learner-a",
        chat_id=1234,
        active_exercise_id=str(saved["exercise_id"]),
        active_message_id=5678,
        interaction_state="awaiting_answer",
    )
    await memory.set_pending_rating("learner-a", exercise.id, 5679)
    await memory.set_notifications_paused("learner-a", chat_id=1234, paused=True)

    restarted = SQLiteMemory(path)
    session = await restarted.get_telegram_session("learner-a")
    stored_exercise = await restarted.get_exercise("learner-a", exercise.id)
    assert stored_exercise is not None
    assert stored_exercise["grammatical_details"] == [
        "The finite verb goes to the end of the subordinate clause."
    ]
    assert stored_exercise["collocations"] == ["obwohl es regnet"]
    assert session["pending_rating_exercise_id"] == exercise.id
    assert session["rating_message_id"] == 5679
    assert await restarted.clear_pending_rating("learner-a", exercise.id, 5679)
    await restarted.save_telegram_session(
        "learner-a",
        chat_id=1234,
        active_exercise_id=None,
        active_message_id=None,
        interaction_state="idle",
    )
    cleared = await restarted.get_telegram_session("learner-a")

    assert session["active_exercise_id"] == exercise.id
    assert session["active_message_id"] == 5678
    assert session["interaction_state"] == "awaiting_answer"
    assert session["notifications_paused"] is True
    assert cleared["pending_rating_exercise_id"] is None
    assert cleared["active_exercise_id"] is None
    assert cleared["notifications_paused"] is True


@pytest.mark.asyncio
async def test_schema_v4_to_v5_migration_preserves_telegram_session(
    tmp_path: Path,
) -> None:
    path = tmp_path / "schema-v4.sqlite3"
    with sqlite3.connect(path) as connection:
        for version in range(1, 5):
            for statement in _MIGRATIONS[version]:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {version}")
        connection.execute(
            """
            INSERT INTO learner_profiles (user_id, created_at, updated_at)
            VALUES ('learner-a', '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00')
            """
        )
        connection.execute(
            """
            INSERT INTO telegram_sessions
                (user_id, chat_id, active_exercise_id, active_message_id,
                 interaction_state, updated_at, pending_rating_exercise_id,
                 rating_message_id)
            VALUES ('learner-a', 1234, NULL, NULL, 'idle',
                    '2026-01-01T00:00:00+00:00', 'old-exercise', 5678)
            """
        )

    memory = SQLiteMemory(path)
    session = await memory.get_telegram_session("learner-a")
    with sqlite3.connect(path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]

    assert version == CURRENT_SCHEMA_VERSION
    assert session["chat_id"] == 1234
    assert session["pending_rating_exercise_id"] == "old-exercise"
    assert session["rating_message_id"] == 5678
    assert session["learning_mode"] == "graded_recall"
    assert session["active_presentation_id"] is None


@pytest.mark.asyncio
async def test_schema_v5_to_v6_adds_local_auth_without_changing_learner_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "schema-v5.sqlite3"
    with sqlite3.connect(path) as connection:
        for version in range(1, 6):
            for statement in _MIGRATIONS[version]:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {version}")
        connection.execute(
            """
            INSERT INTO learner_profiles (user_id, created_at, updated_at)
            VALUES ('learner-a', '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00')
            """
        )
        connection.execute(
            """
            INSERT INTO learner_preferences (user_id, preference_key, value_json, updated_at)
            VALUES ('learner-a', 'daily_goal_exercises', '5',
                    '2026-01-01T00:00:00+00:00')
            """
        )

    memory = SQLiteMemory(path)
    profile = await memory.get_profile("learner-a")
    with sqlite3.connect(path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        profile_count = connection.execute(
            "SELECT count(*) FROM learner_profiles"
        ).fetchone()[0]
        credential_count = connection.execute(
            "SELECT count(*) FROM local_auth_credentials"
        ).fetchone()[0]

    assert version == CURRENT_SCHEMA_VERSION == 7
    assert integrity == "ok"
    assert profile_count == 1
    assert credential_count == 0
    # Check that local_auth_credentials table exists (created by migration 6/7)
    with sqlite3.connect(path) as connection:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='local_auth_credentials'"
        ).fetchall()]
    assert 'local_auth_credentials' in tables
    assert profile["preferences"]["daily_goal_exercises"] == 5


@pytest.mark.asyncio
async def test_local_auth_records_are_persistent_isolated_and_lock_failures(
    tmp_path: Path,
) -> None:
    path = tmp_path / "local-auth.sqlite3"
    memory = SQLiteMemory(path)
    salt = b"s" * 16
    password_hash = b"h" * 32

    assert await memory.create_local_auth_credentials(
        "learner-a", password_salt=salt, password_hash=password_hash
    )
    assert not await memory.create_local_auth_credentials(
        "learner-a", password_salt=b"n" * 16, password_hash=b"n" * 32
    )
    assert await memory.get_local_auth_credentials("learner-b") is None

    assert not await memory.record_local_auth_failure(
        "learner-a", maximum_attempts=2, lock_seconds=60
    )
    assert await memory.record_local_auth_failure(
        "learner-a", maximum_attempts=2, lock_seconds=60
    )
    assert await memory.record_local_auth_failure(
        "learner-a", maximum_attempts=2, lock_seconds=60
    )

    token_hash = hashlib.sha256(b"local-token").hexdigest()
    session = await memory.create_local_mini_app_session(
        "learner-a",
        token_hash=token_hash,
        session_expires_at="2099-01-01T00:00:00+00:00",
    )
    restarted = SQLiteMemory(path)
    credentials = await restarted.get_local_auth_credentials("learner-a")

    assert credentials is not None
    assert credentials["password_salt"] == salt
    assert credentials["password_hash"] == password_hash
    assert credentials["locked_until"] is not None
    assert (await restarted.get_mini_app_session(token_hash)) == {
        "session_id": session["session_id"],
        "user_id": "learner-a",
        "expires_at": "2099-01-01T00:00:00+00:00",
    }


@pytest.mark.asyncio
async def test_mini_app_activity_persists_and_is_isolated_by_learner(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mini-app.sqlite3"
    memory = SQLiteMemory(path)
    exercise = Flashcard(
        category=Category.VOCABULARY,
        exercise_type=ExerciseType.GERMAN_TO_ENGLISH,
        cefr_level=CEFRLevel.B2,
        topic="Umwelt",
        question="Translate umweltfreundlich.",
        correct_answer="environmentally friendly",
        german_example_sentence="Das Produkt ist umweltfreundlich.",
        english_example_translation="The product is environmentally friendly.",
        explanation="It describes something that protects the environment.",
        content_source="test",
    )
    saved = await memory.save_exercise("learner-a", exercise)
    results = await asyncio.gather(
        memory.start_mini_app_activity(
            "learner-a",
            str(saved["exercise_id"]),
            LearningMode.FLASHCARD_REVEAL,
        ),
        memory.start_mini_app_activity(
            "learner-a",
            str(saved["exercise_id"]),
            LearningMode.FLASHCARD_REVEAL,
        ),
        return_exceptions=True,
    )
    started = next(result for result in results if isinstance(result, dict))
    assert (
        sum(isinstance(result, ActiveMiniAppActivityError) for result in results) == 1
    )

    restarted = SQLiteMemory(path)
    activity_a = await restarted.get_mini_app_activity("learner-a")
    activity_b = await restarted.get_mini_app_activity("learner-b")

    assert activity_a is not None
    assert activity_a["session_id"] == started["session_id"]
    assert activity_a["state"] == "awaiting_reveal"
    assert activity_a["mode"] == LearningMode.FLASHCARD_REVEAL.value
    assert activity_b is None


@pytest.mark.asyncio
async def test_init_data_replay_consumption_is_atomic(tmp_path: Path) -> None:
    memory = SQLiteMemory(tmp_path / "replay.sqlite3")
    replay_hash = hashlib.sha256(b"signed init data").hexdigest()

    async def create_session(token_suffix: str) -> object:
        return await memory.create_mini_app_session(
            "learner-a",
            init_data_hash=replay_hash,
            auth_date=100,
            replay_expires_at=9999999999,
            token_hash=hashlib.sha256(token_suffix.encode()).hexdigest(),
            session_expires_at="2099-01-01T00:00:00+00:00",
        )

    results = await asyncio.gather(
        create_session("token-a"),
        create_session("token-b"),
        return_exceptions=True,
    )
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, InitDataReplayError) for result in results) == 1


@pytest.mark.asyncio
async def test_evaluation_attempt_reservation_is_atomic_and_binds_the_answer(
    tmp_path: Path,
) -> None:
    memory = SQLiteMemory(tmp_path / "evaluation-attempt.sqlite3")
    exercise = Flashcard(
        category=Category.VOCABULARY,
        exercise_type=ExerciseType.GERMAN_TO_ENGLISH,
        cefr_level=CEFRLevel.B2,
        topic="Umwelt",
        question="Translate umweltfreundlich.",
        correct_answer="environmentally friendly",
        german_example_sentence="Das Produkt ist umweltfreundlich.",
        english_example_translation="The product is environmentally friendly.",
        explanation="It describes something that protects the environment.",
        content_source="test",
    )
    saved = await memory.save_exercise("learner-a", exercise)
    arguments = {
        "presentation_id": "presentation-one",
        "event_id": "event-one",
        "exercise_id": str(saved["exercise_id"]),
        "learner_answer": "environment friendly",
    }

    results = await asyncio.gather(
        memory.begin_evaluation_attempt("learner-a", **arguments),
        memory.begin_evaluation_attempt("learner-a", **arguments),
    )
    assert sorted(result["status"] for result in results) == [
        "processing",
        "reserved",
    ]
    other_presentation = await memory.begin_evaluation_attempt(
        "learner-a",
        presentation_id="telegram-presentation",
        event_id="telegram-event",
        exercise_id=str(saved["exercise_id"]),
        learner_answer="environment friendly",
    )
    assert other_presentation["status"] == "processing"
    with pytest.raises(EvaluationAttemptConflict):
        await memory.begin_evaluation_attempt(
            "learner-a",
            **{**arguments, "learner_answer": "a different answer"},
        )
