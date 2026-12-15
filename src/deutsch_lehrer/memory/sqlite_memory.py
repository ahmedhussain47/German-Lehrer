"""SQLite-backed learner profile, conversation, history, and usage memory."""

import asyncio
import hashlib
import json
import math
import re
import sqlite3
import statistics
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fsrs import Card, Rating, Scheduler, State

from deutsch_lehrer.learning.models import CEFRLevel, Flashcard, ReviewRating
from deutsch_lehrer.llm.models import Message, MessageRole, TokenUsage, ToolCall
from deutsch_lehrer.memory.interface import MemorySnapshot

DEFAULT_DATABASE_PATH = Path("data") / "learner_memory.sqlite3"
CURRENT_SCHEMA_VERSION = 4
_QUERY_STOP_WORDS = {
    "aber",
    "auch",
    "auf",
    "aus",
    "das",
    "dem",
    "den",
    "der",
    "die",
    "ein",
    "eine",
    "einer",
    "eines",
    "für",
    "hat",
    "ich",
    "ist",
    "mit",
    "und",
    "was",
    "wie",
    "you",
    "the",
    "and",
    "for",
    "with",
    "what",
    "that",
}

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """
        CREATE TABLE learner_profiles (
            user_id TEXT PRIMARY KEY NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE conversation_messages (
            message_id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('system', 'developer', 'user', 'assistant', 'tool')),
            content TEXT NOT NULL,
            name TEXT,
            tool_call_id TEXT,
            tool_calls_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_messages_user_id ON conversation_messages(user_id, message_id)",
        """
        CREATE TABLE learner_goals (
            goal_id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            goal TEXT NOT NULL,
            goal_key TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL,
            UNIQUE (user_id, goal_key)
        )
        """,
        """
        CREATE TABLE learner_preferences (
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            preference_key TEXT NOT NULL,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, preference_key)
        )
        """,
        """
        CREATE TABLE learner_observations (
            observation_id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            topic TEXT NOT NULL DEFAULT '',
            details_json TEXT NOT NULL,
            observed_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_observations_user_time ON learner_observations(user_id, observed_at DESC)",
        """
        CREATE TABLE proficiency_estimates (
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            skill_key TEXT NOT NULL,
            skill TEXT NOT NULL,
            cefr_level TEXT NOT NULL CHECK (cefr_level IN ('A1', 'A2', 'B1', 'B2', 'C1', 'C2')),
            confidence REAL NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
            evidence_count INTEGER NOT NULL CHECK (evidence_count >= 0),
            evidence_summary TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, skill_key)
        )
        """,
        """
        CREATE TABLE learning_history (
            event_pk INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            event_id TEXT NOT NULL,
            topic TEXT NOT NULL,
            topic_key TEXT NOT NULL,
            exercise_json TEXT NOT NULL,
            learner_answer TEXT NOT NULL,
            correction TEXT NOT NULL,
            evaluation_result_json TEXT NOT NULL,
            score REAL NOT NULL CHECK (score >= 0 AND score <= 1),
            created_at TEXT NOT NULL,
            UNIQUE (user_id, event_id)
        )
        """,
        "CREATE INDEX idx_history_user_topic_time ON learning_history(user_id, topic_key, created_at DESC)",
        """
        CREATE TABLE recurring_mistakes (
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            mistake_key TEXT NOT NULL,
            topic_key TEXT NOT NULL DEFAULT '',
            topic TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL,
            frequency INTEGER NOT NULL CHECK (frequency > 0),
            first_occurrence TEXT NOT NULL,
            last_occurrence TEXT NOT NULL,
            PRIMARY KEY (user_id, mistake_key, topic_key)
        )
        """,
        "CREATE INDEX idx_mistakes_user_frequency ON recurring_mistakes(user_id, frequency DESC, last_occurrence DESC)",
        """
        CREATE TABLE topic_mastery (
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            topic_key TEXT NOT NULL,
            topic TEXT NOT NULL,
            mastery_score REAL NOT NULL CHECK (mastery_score >= 0 AND mastery_score <= 1),
            evidence_count INTEGER NOT NULL CHECK (evidence_count > 0),
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, topic_key)
        )
        """,
        """
        CREATE TABLE model_usage (
            usage_id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            model TEXT NOT NULL,
            prompt_tokens INTEGER NOT NULL CHECK (prompt_tokens >= 0),
            completion_tokens INTEGER NOT NULL CHECK (completion_tokens >= 0),
            reasoning_tokens INTEGER NOT NULL CHECK (reasoning_tokens >= 0),
            latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX idx_model_usage_user_time ON model_usage(user_id, usage_id)",
    ),
    2: (
        """
        CREATE TABLE learning_exercises (
            exercise_pk INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            exercise_id TEXT NOT NULL,
            content_json TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (user_id, exercise_id),
            UNIQUE (user_id, content_hash)
        )
        """,
        "CREATE INDEX idx_exercises_user_created ON learning_exercises(user_id, created_at DESC)",
        """
        CREATE TABLE review_states (
            user_id TEXT NOT NULL,
            exercise_pk INTEGER NOT NULL REFERENCES learning_exercises(exercise_pk) ON DELETE CASCADE,
            state INTEGER NOT NULL CHECK (state IN (1, 2, 3)),
            step INTEGER,
            stability REAL,
            difficulty REAL,
            due TEXT NOT NULL,
            last_review TEXT,
            reviewed_event_id TEXT,
            PRIMARY KEY (user_id, exercise_pk),
            FOREIGN KEY (user_id) REFERENCES learner_profiles(user_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_reviews_due ON review_states(user_id, due)",
        "ALTER TABLE learning_history ADD COLUMN exercise_id TEXT",
        "CREATE INDEX idx_history_exercise ON learning_history(user_id, exercise_id, created_at DESC)",
        """
        CREATE TABLE proficiency_evidence (
            user_id TEXT NOT NULL,
            skill_key TEXT NOT NULL,
            event_id TEXT NOT NULL,
            PRIMARY KEY (user_id, skill_key, event_id),
            FOREIGN KEY (user_id, event_id)
                REFERENCES learning_history(user_id, event_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_proficiency_evidence ON proficiency_evidence(user_id, skill_key)",
    ),
    3: (
        """
        CREATE TABLE telegram_sessions (
            user_id TEXT PRIMARY KEY NOT NULL
                REFERENCES learner_profiles(user_id) ON DELETE CASCADE,
            chat_id INTEGER NOT NULL,
            active_exercise_id TEXT,
            active_message_id INTEGER,
            interaction_state TEXT NOT NULL DEFAULT 'idle'
                CHECK (interaction_state IN (
                    'idle', 'awaiting_answer', 'awaiting_rating',
                    'answer_shown', 'skipped', 'rated'
                )),
            notifications_paused INTEGER NOT NULL DEFAULT 0
                CHECK (notifications_paused IN (0, 1)),
            updated_at TEXT NOT NULL
        )
        """,
    ),
    4: (
        "ALTER TABLE telegram_sessions ADD COLUMN pending_rating_exercise_id TEXT",
        "ALTER TABLE telegram_sessions ADD COLUMN rating_message_id INTEGER",
    ),
}


@dataclass(frozen=True, slots=True)
class Mistake:
    key: str
    description: str
    topic: str = ""


class SQLiteMemory:
    """Persist tutor memory in SQLite; each operation uses its own connection."""

    def __init__(
        self,
        database_path: str | Path = DEFAULT_DATABASE_PATH,
        *,
        fsrs_scheduler: Scheduler | None = None,
    ) -> None:
        if str(database_path) == ":memory:":
            raise ValueError("SQLiteMemory requires a file-backed database")
        self.database_path = Path(database_path)
        self._fsrs_scheduler = fsrs_scheduler or Scheduler()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    async def load_context(
        self,
        user_id: str,
        *,
        max_messages: int,
        query: str | None = None,
    ) -> MemorySnapshot:
        _require_text(user_id, "user_id")
        if (
            isinstance(max_messages, bool)
            or not isinstance(max_messages, int)
            or max_messages < 0
        ):
            raise ValueError("max_messages must be a non-negative integer")
        if query is not None and not isinstance(query, str):
            raise TypeError("query must be a string or None")
        return await asyncio.to_thread(self._load_context, user_id, max_messages, query)

    async def append_messages(self, user_id: str, messages: Sequence[Message]) -> None:
        _require_text(user_id, "user_id")
        prepared = [_serialize_message(message) for message in messages]
        await asyncio.to_thread(self._append_messages, user_id, prepared)

    async def record_model_usage(
        self,
        user_id: str,
        *,
        model: str,
        usage: TokenUsage,
        latency_ms: int,
    ) -> None:
        _require_text(user_id, "user_id")
        _require_text(model, "model")
        if not isinstance(usage, TokenUsage):
            raise TypeError("usage must be a TokenUsage")
        if (
            isinstance(latency_ms, bool)
            or not isinstance(latency_ms, int)
            or latency_ms < 0
        ):
            raise ValueError("latency_ms must be a non-negative integer")
        await asyncio.to_thread(
            self._record_model_usage, user_id, model, usage, latency_ms
        )

    async def add_goal(self, user_id: str, goal: str) -> bool:
        _require_text(user_id, "user_id")
        _require_text(goal, "goal")
        return await asyncio.to_thread(self._add_goal, user_id, goal.strip())

    async def set_preference(self, user_id: str, key: str, value: object) -> None:
        _require_text(user_id, "user_id")
        _require_text(key, "key")
        value_json = _encode_json(value)
        await asyncio.to_thread(self._set_preference, user_id, key.strip(), value_json)

    async def record_observation(
        self,
        user_id: str,
        *,
        kind: str,
        details: Mapping[str, object],
        topic: str = "",
    ) -> None:
        _require_text(user_id, "user_id")
        _require_text(kind, "kind")
        if not isinstance(topic, str):
            raise TypeError("topic must be a string")
        _require_mapping(details, "details")
        details_json = _encode_json(details)
        await asyncio.to_thread(
            self._record_observation, user_id, kind.strip(), topic.strip(), details_json
        )

    async def set_proficiency_estimate(
        self,
        user_id: str,
        *,
        skill: str,
        cefr_level: CEFRLevel,
        confidence: float,
        evidence_count: int,
        evidence_summary: str,
    ) -> None:
        _require_text(user_id, "user_id")
        _require_text(skill, "skill")
        _require_text(evidence_summary, "evidence_summary", allow_empty=True)
        if not isinstance(cefr_level, CEFRLevel):
            raise TypeError("cefr_level must be a CEFRLevel")
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence)
            or not 0 <= confidence <= 1
        ):
            raise ValueError("confidence must be between 0 and 1")
        if (
            isinstance(evidence_count, bool)
            or not isinstance(evidence_count, int)
            or evidence_count < 0
        ):
            raise ValueError("evidence_count must be a non-negative integer")
        await asyncio.to_thread(
            self._set_proficiency_estimate,
            user_id,
            skill.strip(),
            cefr_level.value,
            float(confidence),
            evidence_count,
            evidence_summary,
        )

    async def record_learning_event(
        self,
        user_id: str,
        *,
        event_id: str,
        topic: str,
        exercise: Mapping[str, object],
        learner_answer: str,
        correction: str,
        evaluation_result: Mapping[str, object],
        score: float,
        mistakes: Sequence[Mistake] = (),
        exercise_id: str | None = None,
    ) -> bool:
        _require_text(user_id, "user_id")
        _require_text(event_id, "event_id")
        _require_text(topic, "topic")
        if exercise_id is not None:
            _require_text(exercise_id, "exercise_id")
        _require_text(learner_answer, "learner_answer", allow_empty=True)
        _require_text(correction, "correction", allow_empty=True)
        _require_mapping(exercise, "exercise")
        _require_mapping(evaluation_result, "evaluation_result")
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
            or not 0 <= score <= 1
        ):
            raise ValueError("score must be between 0 and 1")

        unique_mistakes: dict[tuple[str, str], Mistake] = {}
        for mistake in mistakes:
            if not isinstance(mistake, Mistake):
                raise TypeError("mistakes must contain Mistake instances")
            _require_text(mistake.key, "mistake.key")
            _require_text(mistake.description, "mistake.description")
            if not isinstance(mistake.topic, str):
                raise TypeError("mistake.topic must be a string")
            key = mistake.key.strip().casefold()
            topic_key = mistake.topic.strip().casefold()
            unique_mistakes[(key, topic_key)] = Mistake(
                key, mistake.description.strip(), mistake.topic.strip()
            )

        exercise_json = _encode_json(exercise)
        evaluation_json = _encode_json(evaluation_result)
        return await asyncio.to_thread(
            self._record_learning_event,
            user_id,
            event_id.strip(),
            topic.strip(),
            exercise_json,
            learner_answer,
            correction,
            evaluation_json,
            float(score),
            tuple(unique_mistakes.values()),
            exercise_id.strip() if exercise_id else None,
        )

    async def search_learning_history(
        self, user_id: str, *, query: str | None = None, limit: int = 5
    ) -> tuple[dict[str, object], ...]:
        _require_text(user_id, "user_id")
        _validate_limit(limit)
        if query is not None and not isinstance(query, str):
            raise TypeError("query must be a string or None")
        return await asyncio.to_thread(
            self._search_learning_history, user_id, query, limit
        )

    async def get_profile(self, user_id: str) -> dict[str, object]:
        _require_text(user_id, "user_id")
        return await asyncio.to_thread(self._get_profile, user_id)

    async def get_mistakes(self, user_id: str) -> tuple[dict[str, object], ...]:
        _require_text(user_id, "user_id")
        return await asyncio.to_thread(self._get_mistakes, user_id)

    async def get_topic_mastery(self, user_id: str) -> tuple[dict[str, object], ...]:
        _require_text(user_id, "user_id")
        return await asyncio.to_thread(self._get_topic_mastery, user_id)

    async def get_model_usage(self, user_id: str) -> tuple[dict[str, object], ...]:
        _require_text(user_id, "user_id")
        return await asyncio.to_thread(self._get_model_usage, user_id)

    async def save_exercise(
        self, user_id: str, exercise: Flashcard
    ) -> dict[str, object]:
        _require_text(user_id, "user_id")
        if not isinstance(exercise, Flashcard):
            raise TypeError("exercise must be a Flashcard")
        content_json = _encode_json(_flashcard_payload(exercise))
        content_hash = _exercise_fingerprint(exercise)
        return await asyncio.to_thread(
            self._save_exercise,
            user_id,
            exercise.id,
            content_json,
            content_hash,
        )

    async def get_exercise(
        self, user_id: str, exercise_id: str
    ) -> dict[str, object] | None:
        _require_text(user_id, "user_id")
        _require_text(exercise_id, "exercise_id")
        return await asyncio.to_thread(self._get_exercise, user_id, exercise_id.strip())

    async def get_latest_evaluation(
        self, user_id: str, exercise_id: str
    ) -> dict[str, object] | None:
        _require_text(user_id, "user_id")
        _require_text(exercise_id, "exercise_id")
        return await asyncio.to_thread(
            self._get_latest_evaluation, user_id, exercise_id.strip()
        )

    async def get_telegram_session(self, user_id: str) -> dict[str, object]:
        _require_text(user_id, "user_id")
        return await asyncio.to_thread(self._get_telegram_session, user_id)

    async def set_pending_rating(
        self, user_id: str, exercise_id: str, message_id: int
    ) -> None:
        _require_text(user_id, "user_id")
        _require_text(exercise_id, "exercise_id")
        _validate_identifier(message_id, "message_id")
        await asyncio.to_thread(
            self._set_pending_rating, user_id, exercise_id.strip(), message_id
        )

    async def clear_pending_rating(
        self, user_id: str, exercise_id: str, message_id: int
    ) -> bool:
        _require_text(user_id, "user_id")
        _require_text(exercise_id, "exercise_id")
        _validate_identifier(message_id, "message_id")
        return await asyncio.to_thread(
            self._clear_pending_rating, user_id, exercise_id.strip(), message_id
        )

    async def discard_pending_rating(self, user_id: str) -> None:
        _require_text(user_id, "user_id")
        await asyncio.to_thread(self._discard_pending_rating, user_id)

    async def save_telegram_session(
        self,
        user_id: str,
        *,
        chat_id: int,
        active_exercise_id: str | None,
        active_message_id: int | None,
        interaction_state: str,
    ) -> None:
        _require_text(user_id, "user_id")
        _validate_identifier(chat_id, "chat_id")
        if active_exercise_id is not None:
            _require_text(active_exercise_id, "active_exercise_id")
        if active_message_id is not None:
            _validate_identifier(active_message_id, "active_message_id")
        allowed_states = {
            "idle",
            "awaiting_answer",
            "awaiting_rating",
            "answer_shown",
            "skipped",
            "rated",
        }
        if (
            not isinstance(interaction_state, str)
            or interaction_state not in allowed_states
        ):
            raise ValueError("interaction_state is not supported")
        if interaction_state == "idle":
            if active_exercise_id is not None or active_message_id is not None:
                raise ValueError("idle sessions must not retain an active exercise")
        elif active_exercise_id is None or active_message_id is None:
            raise ValueError("active sessions require an exercise and message ID")
        await asyncio.to_thread(
            self._save_telegram_session,
            user_id,
            chat_id,
            active_exercise_id,
            active_message_id,
            interaction_state,
        )

    async def set_notifications_paused(
        self, user_id: str, *, chat_id: int, paused: bool
    ) -> None:
        _require_text(user_id, "user_id")
        _validate_identifier(chat_id, "chat_id")
        if not isinstance(paused, bool):
            raise TypeError("paused must be a boolean")
        await asyncio.to_thread(
            self._set_notifications_paused, user_id, chat_id, paused
        )

    async def get_due_reviews(
        self, user_id: str, *, limit: int = 5
    ) -> tuple[dict[str, object], ...]:
        _require_text(user_id, "user_id")
        _validate_limit(limit)
        return await asyncio.to_thread(self._get_due_reviews, user_id, limit, _now())

    async def schedule_review(
        self, user_id: str, exercise_id: str, rating: ReviewRating
    ) -> dict[str, object]:
        _require_text(user_id, "user_id")
        _require_text(exercise_id, "exercise_id")
        if not isinstance(rating, ReviewRating):
            raise TypeError("rating must be a ReviewRating")
        return await asyncio.to_thread(
            self._schedule_review,
            user_id,
            exercise_id.strip(),
            rating,
            self._fsrs_scheduler,
            datetime.now(UTC),
        )

    async def get_learning_statistics(
        self, user_id: str, *, days: int = 30
    ) -> dict[str, object]:
        _require_text(user_id, "user_id")
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 365:
            raise ValueError("days must be an integer between 1 and 365")
        return await asyncio.to_thread(
            self._get_learning_statistics, user_id, days, datetime.now(UTC)
        )

    async def update_learning_progress(
        self,
        user_id: str,
        *,
        skill: str,
        evidence_event_ids: Sequence[str],
    ) -> dict[str, object]:
        _require_text(user_id, "user_id")
        _require_text(skill, "skill")
        if (
            not isinstance(evidence_event_ids, Sequence)
            or isinstance(evidence_event_ids, (str, bytes))
            or not 1 <= len(evidence_event_ids) <= 20
        ):
            raise ValueError("evidence_event_ids must contain between 1 and 20 IDs")
        if any(
            not isinstance(event_id, str) or not event_id.strip()
            for event_id in evidence_event_ids
        ):
            raise ValueError("evidence_event_ids must contain non-empty strings")
        normalized_ids = tuple(event_id.strip() for event_id in evidence_event_ids)
        if len(set(normalized_ids)) != len(normalized_ids):
            raise ValueError("evidence_event_ids must be unique")
        return await asyncio.to_thread(
            self._update_learning_progress,
            user_id,
            skill.strip(),
            normalized_ids,
        )

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > CURRENT_SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema version {version} is newer than supported "
                    f"version {CURRENT_SCHEMA_VERSION}"
                )
            while version < CURRENT_SCHEMA_VERSION:
                target_version = version + 1
                migration = _MIGRATIONS.get(target_version)
                if migration is None:
                    raise RuntimeError(
                        f"No migration exists for schema {target_version}"
                    )
                with _transaction(connection):
                    current_version = int(
                        connection.execute("PRAGMA user_version").fetchone()[0]
                    )
                    if current_version >= target_version:
                        version = current_version
                        continue
                    for statement in migration:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version = {target_version}")
                version = target_version

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
        finally:
            connection.close()

    def _load_context(
        self, user_id: str, max_messages: int, query: str | None
    ) -> MemorySnapshot:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT role, content, name, tool_call_id, tool_calls_json
                FROM conversation_messages
                WHERE user_id = ?
                ORDER BY message_id DESC
                LIMIT ?
                """,
                (user_id, max_messages),
            ).fetchall()
            messages = tuple(_deserialize_message(row) for row in reversed(rows))
            learner_context = self._build_learner_context(connection, user_id, query)
            return MemorySnapshot(messages, learner_context)

    def _append_messages(
        self,
        user_id: str,
        messages: Sequence[tuple[str, str, str | None, str | None, str]],
    ) -> None:
        if not messages:
            return
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            connection.executemany(
                """
                INSERT INTO conversation_messages
                    (user_id, role, content, name, tool_call_id, tool_calls_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [(user_id, *message, timestamp) for message in messages],
            )

    def _record_model_usage(
        self, user_id: str, model: str, usage: TokenUsage, latency_ms: int
    ) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            connection.execute(
                """
                INSERT INTO model_usage
                    (user_id, model, prompt_tokens, completion_tokens,
                     reasoning_tokens, latency_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    model,
                    usage.prompt_tokens,
                    usage.completion_tokens,
                    usage.reasoning_tokens,
                    latency_ms,
                    timestamp,
                ),
            )

    def _add_goal(self, user_id: str, goal: str) -> bool:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            cursor = connection.execute(
                """
                INSERT INTO learner_goals (user_id, goal, goal_key, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, goal_key) DO NOTHING
                """,
                (user_id, goal, goal.casefold(), timestamp),
            )
            return cursor.rowcount == 1

    def _set_preference(self, user_id: str, key: str, value_json: str) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            connection.execute(
                """
                INSERT INTO learner_preferences (user_id, preference_key, value_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, preference_key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (user_id, key, value_json, timestamp),
            )

    def _record_observation(
        self, user_id: str, kind: str, topic: str, details_json: str
    ) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            connection.execute(
                """
                INSERT INTO learner_observations
                    (user_id, kind, topic, details_json, observed_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, kind, topic, details_json, timestamp),
            )

    def _set_proficiency_estimate(
        self,
        user_id: str,
        skill: str,
        cefr_level: str,
        confidence: float,
        evidence_count: int,
        evidence_summary: str,
    ) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            connection.execute(
                """
                INSERT INTO proficiency_estimates
                    (user_id, skill_key, skill, cefr_level, confidence,
                     evidence_count, evidence_summary, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, skill_key) DO UPDATE SET
                    skill = excluded.skill,
                    cefr_level = excluded.cefr_level,
                    confidence = excluded.confidence,
                    evidence_count = excluded.evidence_count,
                    evidence_summary = excluded.evidence_summary,
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    skill.casefold(),
                    skill,
                    cefr_level,
                    confidence,
                    evidence_count,
                    evidence_summary,
                    timestamp,
                ),
            )

    def _record_learning_event(
        self,
        user_id: str,
        event_id: str,
        topic: str,
        exercise_json: str,
        learner_answer: str,
        correction: str,
        evaluation_json: str,
        score: float,
        mistakes: Sequence[Mistake],
        exercise_id: str | None,
    ) -> bool:
        timestamp = _now()
        topic_key = topic.casefold()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            cursor = connection.execute(
                """
                INSERT INTO learning_history
                    (user_id, event_id, topic, topic_key, exercise_json,
                     learner_answer, correction, evaluation_result_json, score,
                     exercise_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, event_id) DO NOTHING
                """,
                (
                    user_id,
                    event_id,
                    topic,
                    topic_key,
                    exercise_json,
                    learner_answer,
                    correction,
                    evaluation_json,
                    score,
                    exercise_id,
                    timestamp,
                ),
            )
            if cursor.rowcount == 0:
                return False

            mastery = connection.execute(
                """
                SELECT mastery_score, evidence_count
                FROM topic_mastery
                WHERE user_id = ? AND topic_key = ?
                """,
                (user_id, topic_key),
            ).fetchone()
            if mastery is None:
                connection.execute(
                    """
                    INSERT INTO topic_mastery
                        (user_id, topic_key, topic, mastery_score, evidence_count, updated_at)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (user_id, topic_key, topic, score, timestamp),
                )
            else:
                count = int(mastery["evidence_count"])
                average = (float(mastery["mastery_score"]) * count + score) / (
                    count + 1
                )
                connection.execute(
                    """
                    UPDATE topic_mastery
                    SET mastery_score = ?, evidence_count = ?, updated_at = ?
                    WHERE user_id = ? AND topic_key = ?
                    """,
                    (average, count + 1, timestamp, user_id, topic_key),
                )

            for mistake in mistakes:
                connection.execute(
                    """
                    INSERT INTO recurring_mistakes
                        (user_id, mistake_key, topic_key, topic, description,
                         frequency, first_occurrence, last_occurrence)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                    ON CONFLICT(user_id, mistake_key, topic_key) DO UPDATE SET
                        topic = excluded.topic,
                        description = excluded.description,
                        frequency = recurring_mistakes.frequency + 1,
                        last_occurrence = excluded.last_occurrence
                    """,
                    (
                        user_id,
                        mistake.key,
                        mistake.topic.casefold(),
                        mistake.topic,
                        mistake.description,
                        timestamp,
                        timestamp,
                    ),
                )
            return True

    def _search_learning_history(
        self, user_id: str, query: str | None, limit: int
    ) -> tuple[dict[str, object], ...]:
        with self._connection() as connection:
            return tuple(
                _history_dict(row)
                for row in _history_rows(connection, user_id, query, limit)
            )

    def _get_profile(self, user_id: str) -> dict[str, object]:
        with self._connection() as connection:
            return _profile_data(connection, user_id)

    def _get_mistakes(self, user_id: str) -> tuple[dict[str, object], ...]:
        with self._connection() as connection:
            return tuple(
                dict(row)
                for row in connection.execute(
                    """
                    SELECT mistake_key AS key, topic, description, frequency,
                           first_occurrence, last_occurrence
                    FROM recurring_mistakes
                    WHERE user_id = ?
                    ORDER BY frequency DESC, last_occurrence DESC
                    LIMIT 100
                    """,
                    (user_id,),
                ).fetchall()
            )

    def _get_topic_mastery(self, user_id: str) -> tuple[dict[str, object], ...]:
        with self._connection() as connection:
            return tuple(
                dict(row)
                for row in connection.execute(
                    """
                    SELECT topic, mastery_score, evidence_count, updated_at
                    FROM topic_mastery
                    WHERE user_id = ?
                    ORDER BY updated_at DESC
                    LIMIT 100
                    """,
                    (user_id,),
                ).fetchall()
            )

    def _get_model_usage(self, user_id: str) -> tuple[dict[str, object], ...]:
        with self._connection() as connection:
            return tuple(
                dict(row)
                for row in connection.execute(
                    """
                    SELECT model, prompt_tokens, completion_tokens, reasoning_tokens,
                           latency_ms, created_at
                    FROM model_usage
                    WHERE user_id = ?
                    ORDER BY usage_id DESC
                    LIMIT 100
                    """,
                    (user_id,),
                ).fetchall()
            )

    def _save_exercise(
        self, user_id: str, exercise_id: str, content_json: str, content_hash: str
    ) -> dict[str, object]:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            inserted = connection.execute(
                """
                INSERT INTO learning_exercises
                    (user_id, exercise_id, content_json, content_hash, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, content_hash) DO NOTHING
                """,
                (user_id, exercise_id, content_json, content_hash, timestamp),
            )
            row = connection.execute(
                """
                SELECT exercise_pk, exercise_id, created_at
                FROM learning_exercises
                WHERE user_id = ? AND content_hash = ?
                """,
                (user_id, content_hash),
            ).fetchone()
            if row is None:
                raise RuntimeError("saved exercise could not be retrieved")
            if inserted.rowcount == 1:
                connection.execute(
                    """
                    INSERT INTO review_states
                        (user_id, exercise_pk, state, step, due)
                    VALUES (?, ?, ?, 0, ?)
                    """,
                    (
                        user_id,
                        row["exercise_pk"],
                        State.Learning.value,
                        timestamp,
                    ),
                )
            return {
                "exercise_id": row["exercise_id"],
                "created": inserted.rowcount == 1,
                "created_at": row["created_at"],
            }

    def _get_exercise(self, user_id: str, exercise_id: str) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT content_json, created_at FROM learning_exercises
                WHERE user_id = ? AND exercise_id = ?
                """,
                (user_id, exercise_id),
            ).fetchone()
            if row is None:
                return None
            exercise = json.loads(row["content_json"])
            exercise["created_at"] = row["created_at"]
            return exercise

    def _get_latest_evaluation(
        self, user_id: str, exercise_id: str
    ) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT event_id, score, correction, learner_answer,
                       evaluation_result_json, created_at
                FROM learning_history
                WHERE user_id = ? AND exercise_id = ?
                ORDER BY created_at DESC, event_pk DESC LIMIT 1
                """,
                (user_id, exercise_id),
            ).fetchone()
            return dict(row) if row is not None else None

    def _get_telegram_session(self, user_id: str) -> dict[str, object]:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT chat_id, active_exercise_id, active_message_id,
                       interaction_state, notifications_paused,
                       pending_rating_exercise_id, rating_message_id, updated_at
                FROM telegram_sessions WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            if row is None:
                return {
                    "chat_id": None,
                    "active_exercise_id": None,
                    "active_message_id": None,
                    "interaction_state": "idle",
                    "notifications_paused": False,
                    "pending_rating_exercise_id": None,
                    "rating_message_id": None,
                    "updated_at": None,
                }
            result = dict(row)
            result["notifications_paused"] = bool(result["notifications_paused"])
            return result

    def _set_pending_rating(
        self, user_id: str, exercise_id: str, message_id: int
    ) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            exists = connection.execute(
                """
                SELECT 1 FROM learning_exercises
                WHERE user_id = ? AND exercise_id = ?
                """,
                (user_id, exercise_id),
            ).fetchone()
            if exists is None:
                raise ValueError("pending rating exercise does not belong to learner")
            cursor = connection.execute(
                """
                UPDATE telegram_sessions
                SET pending_rating_exercise_id = ?, rating_message_id = ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (exercise_id, message_id, timestamp, user_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Telegram session does not exist")

    def _clear_pending_rating(
        self, user_id: str, exercise_id: str, message_id: int
    ) -> bool:
        with self._connection() as connection, _transaction(connection):
            cursor = connection.execute(
                """
                UPDATE telegram_sessions
                SET pending_rating_exercise_id = NULL, rating_message_id = NULL,
                    updated_at = ?
                WHERE user_id = ? AND pending_rating_exercise_id = ?
                  AND rating_message_id = ?
                """,
                (_now(), user_id, exercise_id, message_id),
            )
            return cursor.rowcount == 1

    def _discard_pending_rating(self, user_id: str) -> None:
        with self._connection() as connection, _transaction(connection):
            connection.execute(
                """
                UPDATE telegram_sessions
                SET pending_rating_exercise_id = NULL, rating_message_id = NULL,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (_now(), user_id),
            )

    def _save_telegram_session(
        self,
        user_id: str,
        chat_id: int,
        active_exercise_id: str | None,
        active_message_id: int | None,
        interaction_state: str,
    ) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            if active_exercise_id is not None:
                exists = connection.execute(
                    """
                    SELECT 1 FROM learning_exercises
                    WHERE user_id = ? AND exercise_id = ?
                    """,
                    (user_id, active_exercise_id),
                ).fetchone()
                if exists is None:
                    raise ValueError("active exercise does not belong to this learner")
            connection.execute(
                """
                INSERT INTO telegram_sessions
                    (user_id, chat_id, active_exercise_id, active_message_id,
                     interaction_state, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    active_exercise_id = excluded.active_exercise_id,
                    active_message_id = excluded.active_message_id,
                    interaction_state = excluded.interaction_state,
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    chat_id,
                    active_exercise_id,
                    active_message_id,
                    interaction_state,
                    timestamp,
                ),
            )

    def _set_notifications_paused(
        self, user_id: str, chat_id: int, paused: bool
    ) -> None:
        timestamp = _now()
        with self._connection() as connection, _transaction(connection):
            _ensure_profile(connection, user_id, timestamp)
            connection.execute(
                """
                INSERT INTO telegram_sessions
                    (user_id, chat_id, notifications_paused, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    notifications_paused = excluded.notifications_paused,
                    updated_at = excluded.updated_at
                """,
                (user_id, chat_id, int(paused), timestamp),
            )

    def _get_due_reviews(
        self, user_id: str, limit: int, now: str
    ) -> tuple[dict[str, object], ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT e.exercise_id, e.content_json, r.due, r.state
                FROM review_states AS r
                JOIN learning_exercises AS e
                  ON e.exercise_pk = r.exercise_pk AND e.user_id = r.user_id
                WHERE r.user_id = ? AND r.due <= ?
                ORDER BY r.due, e.created_at
                LIMIT ?
                """,
                (user_id, now, limit),
            ).fetchall()
            return tuple(
                _review_prompt(
                    json.loads(row["content_json"]),
                    due=row["due"],
                    state=State(row["state"]).name,
                )
                for row in rows
            )

    def _schedule_review(
        self,
        user_id: str,
        exercise_id: str,
        rating: ReviewRating,
        scheduler: Scheduler,
        reviewed_at: datetime,
    ) -> dict[str, object]:
        with self._connection() as connection, _transaction(connection):
            evidence = connection.execute(
                """
                SELECT event_id, score FROM learning_history
                WHERE user_id = ? AND exercise_id = ?
                ORDER BY created_at DESC, event_pk DESC LIMIT 1
                """,
                (user_id, exercise_id),
            ).fetchone()
            if evidence is None:
                raise ValueError("record an evaluation before scheduling a review")

            row = connection.execute(
                """
                SELECT e.exercise_pk, r.state, r.step, r.stability, r.difficulty,
                       r.due, r.last_review, r.reviewed_event_id
                FROM learning_exercises AS e
                JOIN review_states AS r
                  ON r.exercise_pk = e.exercise_pk AND r.user_id = e.user_id
                WHERE e.user_id = ? AND e.exercise_id = ?
                """,
                (user_id, exercise_id),
            ).fetchone()
            if row is None:
                raise ValueError("exercise was not found for this learner")
            if row["reviewed_event_id"] == evidence["event_id"]:
                return {
                    "exercise_id": exercise_id,
                    "scheduled": False,
                    "reason": "evaluation_already_scheduled",
                    "due": row["due"],
                }

            card = Card(
                card_id=row["exercise_pk"],
                state=State(row["state"]),
                step=row["step"],
                stability=row["stability"],
                difficulty=row["difficulty"],
                due=_parse_datetime(row["due"]),
                last_review=(
                    _parse_datetime(row["last_review"])
                    if row["last_review"] is not None
                    else None
                ),
            )
            updated, _ = scheduler.review_card(
                card, _fsrs_rating(rating), review_datetime=reviewed_at
            )
            due = updated.due.astimezone(UTC).isoformat(timespec="microseconds")
            connection.execute(
                """
                UPDATE review_states
                SET state = ?, step = ?, stability = ?, difficulty = ?, due = ?,
                    last_review = ?, reviewed_event_id = ?
                WHERE user_id = ? AND exercise_pk = ?
                """,
                (
                    updated.state.value,
                    updated.step,
                    updated.stability,
                    updated.difficulty,
                    due,
                    updated.last_review.astimezone(UTC).isoformat(
                        timespec="microseconds"
                    ),
                    evidence["event_id"],
                    user_id,
                    row["exercise_pk"],
                ),
            )
            return {
                "exercise_id": exercise_id,
                "scheduled": True,
                "rating": rating.value,
                "due": due,
                "state": updated.state.name,
            }

    def _get_learning_statistics(
        self, user_id: str, days: int, now: datetime
    ) -> dict[str, object]:
        since = (now - timedelta(days=days)).isoformat(timespec="microseconds")
        now_text = now.isoformat(timespec="microseconds")
        with self._connection() as connection:
            summary = connection.execute(
                """
                SELECT COUNT(*) AS exercise_count, AVG(score) AS average_score,
                       SUM(CASE WHEN score >= 0.8 THEN 1 ELSE 0 END) AS successful
                FROM learning_history
                WHERE user_id = ? AND created_at >= ?
                """,
                (user_id, since),
            ).fetchone()
            topics = connection.execute(
                """
                SELECT topic, COUNT(*) AS exercise_count, AVG(score) AS average_score
                FROM learning_history
                WHERE user_id = ? AND created_at >= ?
                GROUP BY topic_key ORDER BY exercise_count DESC, topic LIMIT 10
                """,
                (user_id, since),
            ).fetchall()
            due_count = connection.execute(
                """
                SELECT COUNT(*) FROM review_states
                WHERE user_id = ? AND due <= ?
                """,
                (user_id, now_text),
            ).fetchone()[0]
            return {
                "period_days": days,
                "exercise_count": summary["exercise_count"],
                "average_score": summary["average_score"] or 0.0,
                "successful_count": summary["successful"] or 0,
                "due_review_count": due_count,
                "topics": [dict(row) for row in topics],
            }

    def _update_learning_progress(
        self, user_id: str, skill: str, event_ids: Sequence[str]
    ) -> dict[str, object]:
        skill_key = skill.casefold()
        placeholders = ",".join("?" for _ in event_ids)
        with self._connection() as connection, _transaction(connection):
            supplied = connection.execute(
                f"""
                SELECT event_id, topic_key, exercise_json, score
                FROM learning_history
                WHERE user_id = ? AND event_id IN ({placeholders})
                """,
                (user_id, *event_ids),
            ).fetchall()
            if len(supplied) != len(event_ids):
                raise ValueError("every evidence event must exist for this learner")
            for row in supplied:
                if row["topic_key"] != skill_key:
                    raise ValueError(
                        "evidence events must match the requested skill topic"
                    )

            connection.executemany(
                """
                INSERT INTO proficiency_evidence (user_id, skill_key, event_id)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, skill_key, event_id) DO NOTHING
                """,
                [(user_id, skill_key, event_id) for event_id in event_ids],
            )
            evidence = connection.execute(
                """
                SELECT h.event_id, h.exercise_json, h.score
                FROM proficiency_evidence AS p
                JOIN learning_history AS h
                  ON h.user_id = p.user_id AND h.event_id = p.event_id
                WHERE p.user_id = ? AND p.skill_key = ?
                ORDER BY h.created_at, h.event_pk
                """,
                (user_id, skill_key),
            ).fetchall()
            if len(evidence) < 3:
                raise ValueError(
                    "at least three distinct recorded evaluations are required"
                )

            cefr_order = tuple(CEFRLevel)
            levels: list[int] = []
            scores: list[float] = []
            for row in evidence:
                exercise = json.loads(row["exercise_json"])
                try:
                    base_level = cefr_order.index(CEFRLevel(exercise["cefr_level"]))
                except (KeyError, ValueError) as exc:
                    raise ValueError(
                        "all evidence exercises must include a valid CEFR level"
                    ) from exc
                score = float(row["score"])
                adjustment = 0 if score >= 0.85 else 1 if score >= 0.65 else 2
                levels.append(max(0, base_level - adjustment))
                scores.append(score)

            estimate_index = int(statistics.median(levels))
            average_score = statistics.fmean(scores)
            confidence = min(
                0.95, (0.5 + 0.05 * min(len(evidence), 8)) * (0.5 + average_score / 2)
            )
            cefr_level = cefr_order[estimate_index]
            evidence_summary = (
                f"Derived from {len(evidence)} recorded evaluations for {skill}; "
                f"average score {average_score:.2f}."
            )
            timestamp = _now()
            _ensure_profile(connection, user_id, timestamp)
            connection.execute(
                """
                INSERT INTO proficiency_estimates
                    (user_id, skill_key, skill, cefr_level, confidence,
                     evidence_count, evidence_summary, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, skill_key) DO UPDATE SET
                    skill = excluded.skill,
                    cefr_level = excluded.cefr_level,
                    confidence = excluded.confidence,
                    evidence_count = excluded.evidence_count,
                    evidence_summary = excluded.evidence_summary,
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    skill_key,
                    skill,
                    cefr_level.value,
                    confidence,
                    len(evidence),
                    evidence_summary,
                    timestamp,
                ),
            )
            return {
                "skill": skill,
                "cefr_level": cefr_level.value,
                "confidence": confidence,
                "evidence_count": len(evidence),
                "average_score": average_score,
                "evidence_summary": evidence_summary,
            }

    def _build_learner_context(
        self, connection: sqlite3.Connection, user_id: str, query: str | None
    ) -> str:
        profile = _profile_data(connection, user_id)
        history = tuple(
            _history_dict(row) for row in _history_rows(connection, user_id, query, 5)
        )
        mistakes = _relevant_mistakes(connection, user_id, query, 5)
        mastery = _relevant_mastery(connection, user_id, query, 5)
        context = {
            "goals": profile["goals"],
            "preferences": profile["preferences"],
            "learner_observations": profile["observations"],
            "inferred_proficiency_estimates": profile["proficiency_estimates"],
            "recurring_weaknesses": mistakes,
            "topic_mastery_from_recorded_evidence": mastery,
            "relevant_learning_history": history,
        }
        if not any(context.values()):
            return ""
        return json.dumps(context, ensure_ascii=False, separators=(",", ":"))


@contextmanager
def _transaction(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()


def _ensure_profile(
    connection: sqlite3.Connection, user_id: str, timestamp: str
) -> None:
    connection.execute(
        """
        INSERT INTO learner_profiles (user_id, created_at, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET updated_at = excluded.updated_at
        """,
        (user_id, timestamp, timestamp),
    )


def _history_rows(
    connection: sqlite3.Connection, user_id: str, query: str | None, limit: int
) -> list[sqlite3.Row]:
    tokens = _query_terms(query)
    columns = (
        "topic",
        "exercise_json",
        "learner_answer",
        "correction",
        "evaluation_result_json",
    )
    where, params = _relevance_clause(columns, tokens)
    sql = """
        SELECT event_id, topic, exercise_json, learner_answer, correction,
               evaluation_result_json, score, created_at
        FROM learning_history
        WHERE user_id = ?
    """
    if where:
        sql += f" AND {where}"
    sql += " ORDER BY created_at DESC, event_pk DESC LIMIT ?"
    return connection.execute(sql, (user_id, *params, limit)).fetchall()


def _profile_data(connection: sqlite3.Connection, user_id: str) -> dict[str, object]:
    goals = [
        row["goal"]
        for row in connection.execute(
            """
            SELECT goal FROM learner_goals
            WHERE user_id = ? AND active = 1
            ORDER BY goal_id DESC LIMIT 10
            """,
            (user_id,),
        ).fetchall()
    ]
    preferences = {
        row["preference_key"]: json.loads(row["value_json"])
        for row in connection.execute(
            """
            SELECT preference_key, value_json FROM learner_preferences
            WHERE user_id = ? ORDER BY preference_key LIMIT 10
            """,
            (user_id,),
        ).fetchall()
    }
    observations = [
        {
            "kind": row["kind"],
            "topic": row["topic"],
            "details": json.loads(row["details_json"]),
            "observed_at": row["observed_at"],
        }
        for row in connection.execute(
            """
            SELECT kind, topic, details_json, observed_at
            FROM learner_observations
            WHERE user_id = ?
            ORDER BY observed_at DESC, observation_id DESC LIMIT 5
            """,
            (user_id,),
        ).fetchall()
    ]
    estimates = [
        dict(row)
        for row in connection.execute(
            """
            SELECT skill, cefr_level, confidence, evidence_count,
                   evidence_summary, updated_at
            FROM proficiency_estimates
            WHERE user_id = ?
            ORDER BY updated_at DESC LIMIT 10
            """,
            (user_id,),
        ).fetchall()
    ]
    weaknesses = _relevant_mistakes(connection, user_id, None, 10)
    return {
        "goals": goals,
        "preferences": preferences,
        "observations": observations,
        "proficiency_estimates": estimates,
        "weaknesses": weaknesses,
    }


def _relevant_mistakes(
    connection: sqlite3.Connection,
    user_id: str,
    query: str | None,
    limit: int,
) -> list[dict[str, object]]:
    where, params = _relevance_clause(("topic", "description"), _query_terms(query))
    sql = """
        SELECT mistake_key AS key, topic, description, frequency,
               first_occurrence, last_occurrence
        FROM recurring_mistakes WHERE user_id = ?
    """
    if where:
        sql += f" AND {where}"
    sql += " ORDER BY frequency DESC, last_occurrence DESC LIMIT ?"
    rows = connection.execute(sql, (user_id, *params, limit)).fetchall()
    return [dict(row) for row in rows]


def _relevant_mastery(
    connection: sqlite3.Connection,
    user_id: str,
    query: str | None,
    limit: int,
) -> list[dict[str, object]]:
    where, params = _relevance_clause(("topic",), _query_terms(query))
    sql = """
        SELECT topic, mastery_score, evidence_count, updated_at
        FROM topic_mastery WHERE user_id = ?
    """
    if where:
        sql += f" AND {where}"
    sql += " ORDER BY updated_at DESC LIMIT ?"
    rows = connection.execute(sql, (user_id, *params, limit)).fetchall()
    return [dict(row) for row in rows]


def _relevance_clause(
    columns: Sequence[str], tokens: Sequence[str]
) -> tuple[str, tuple[str, ...]]:
    if not tokens:
        return "", ()
    clauses = [f"{column} LIKE ?" for _ in tokens for column in columns]
    params = tuple(f"%{token}%" for token in tokens for _ in columns)
    return "(" + " OR ".join(clauses) + ")", params


def _query_terms(query: str | None) -> tuple[str, ...]:
    if not query:
        return ()
    normalized = unicodedata.normalize("NFC", query.casefold())
    return tuple(
        token
        for token in dict.fromkeys(re.findall(r"[^\W_]{3,}", normalized))
        if token not in _QUERY_STOP_WORDS
    )[:6]


def _history_dict(row: sqlite3.Row) -> dict[str, object]:
    return {
        "event_id": row["event_id"],
        "topic": row["topic"],
        "exercise": json.loads(row["exercise_json"]),
        "learner_answer": row["learner_answer"],
        "correction": row["correction"],
        "evaluation_result": json.loads(row["evaluation_result_json"]),
        "score": row["score"],
        "created_at": row["created_at"],
    }


def _flashcard_payload(exercise: Flashcard) -> dict[str, object]:
    return {
        "id": exercise.id,
        "category": exercise.category.value,
        "exercise_type": exercise.exercise_type.value,
        "cefr_level": exercise.cefr_level.value,
        "topic": exercise.topic,
        "question": exercise.question,
        "correct_answer": exercise.correct_answer,
        "accepted_answers": list(exercise.accepted_answers),
        "english_translation": exercise.english_translation,
        "german_example_sentence": exercise.german_example_sentence,
        "english_example_translation": exercise.english_example_translation,
        "explanation": exercise.explanation,
        "multiple_choice_options": list(exercise.multiple_choice_options),
        "tags": list(exercise.tags),
        "content_source": exercise.content_source,
    }


def _exercise_fingerprint(exercise: Flashcard) -> str:
    identity = {
        "category": exercise.category.value,
        "exercise_type": exercise.exercise_type.value,
        "topic": _normalize_content(exercise.topic),
        "question": _normalize_content(exercise.question),
        "correct_answer": _normalize_content(exercise.correct_answer),
    }
    return hashlib.sha256(_encode_json(identity).encode("utf-8")).hexdigest()


def _normalize_content(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _review_prompt(
    exercise: Mapping[str, object], *, due: str, state: str
) -> dict[str, object]:
    prompt = {
        key: exercise[key]
        for key in (
            "id",
            "category",
            "exercise_type",
            "cefr_level",
            "topic",
            "question",
            "multiple_choice_options",
            "tags",
        )
        if key in exercise
    }
    prompt.update({"due": due, "state": state})
    return prompt


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("stored review datetime must include a timezone")
    return parsed.astimezone(UTC)


def _fsrs_rating(rating: ReviewRating) -> Rating:
    return {
        ReviewRating.AGAIN: Rating.Again,
        ReviewRating.HARD: Rating.Hard,
        ReviewRating.GOOD: Rating.Good,
        ReviewRating.EASY: Rating.Easy,
    }[rating]


def _serialize_message(
    message: Message,
) -> tuple[str, str, str | None, str | None, str]:
    if not isinstance(message, Message):
        raise TypeError("messages must contain Message instances")
    if not isinstance(message.role, MessageRole):
        raise TypeError("message role must be a MessageRole")
    if not isinstance(message.content, str):
        raise TypeError("message content must be a string")
    if any(not isinstance(call, ToolCall) for call in message.tool_calls):
        raise TypeError("message tool_calls must contain ToolCall instances")
    tool_calls = [
        {"id": call.id, "name": call.name, "arguments_json": call.arguments_json}
        for call in message.tool_calls
    ]
    return (
        message.role.value,
        message.content,
        message.name,
        message.tool_call_id,
        _encode_json(tool_calls),
    )


def _deserialize_message(row: sqlite3.Row) -> Message:
    calls = json.loads(row["tool_calls_json"])
    return Message(
        role=MessageRole(row["role"]),
        content=row["content"],
        name=row["name"],
        tool_call_id=row["tool_call_id"],
        tool_calls=tuple(ToolCall(**call) for call in calls),
    )


def _encode_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _require_text(value: object, name: str, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f"{name} must be {'a string' if allow_empty else 'non-empty'}")


def _require_mapping(value: object, name: str) -> None:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")


def _validate_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")


def _validate_identifier(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")
