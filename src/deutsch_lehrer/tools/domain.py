"""SQLite-backed learner tools exposed to the tutor model."""

from dataclasses import dataclass, field
from uuid import UUID

from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    Flashcard,
    ReviewRating,
)
from deutsch_lehrer.memory.sqlite_memory import Mistake, SQLiteMemory
from deutsch_lehrer.tools.registry import ToolRegistry, ToolValidationError


@dataclass(frozen=True, slots=True)
class EmptyArguments:
    pass


@dataclass(frozen=True, slots=True)
class HistoryArguments:
    query: str | None = None
    limit: int = 5


@dataclass(frozen=True, slots=True)
class MistakeArguments:
    topic: str | None = None
    limit: int = 10


@dataclass(frozen=True, slots=True)
class DueReviewArguments:
    limit: int = 5


@dataclass(frozen=True, slots=True)
class SaveExerciseArguments:
    category: str
    exercise_type: str
    cefr_level: str
    topic: str
    question: str
    correct_answer: str
    german_example_sentence: str
    english_example_translation: str
    explanation: str
    accepted_answers: list[str] = field(default_factory=list)
    english_translation: str | None = None
    multiple_choice_options: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class EvaluationArguments:
    exercise_id: str
    attempt_id: str
    learner_answer: str
    correction: str
    assessment: str
    score: float
    mistakes: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ProgressArguments:
    skill: str
    evidence_event_ids: list[str]


@dataclass(frozen=True, slots=True)
class ReviewScheduleArguments:
    exercise_id: str
    rating: str


@dataclass(frozen=True, slots=True)
class StatisticsArguments:
    days: int = 30


def register_learning_tools(
    registry: ToolRegistry, memory: SQLiteMemory, user_id: str
) -> None:
    """Register all learner-domain tools, scoped to one persistent learner."""
    if not user_id.strip():
        raise ValueError("user_id must not be empty")

    async def get_profile(_: EmptyArguments) -> object:
        return await memory.get_profile(user_id)

    async def get_history(arguments: HistoryArguments) -> object:
        return await memory.search_learning_history(
            user_id, query=arguments.query, limit=arguments.limit
        )

    async def get_mistakes(arguments: MistakeArguments) -> object:
        mistakes = await memory.get_mistakes(user_id)
        if arguments.topic is not None:
            topic = arguments.topic.casefold()
            mistakes = tuple(
                item for item in mistakes if topic in str(item["topic"]).casefold()
            )
        if not 1 <= arguments.limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        return mistakes[: arguments.limit]

    async def get_due_reviews(arguments: DueReviewArguments) -> object:
        return await memory.get_due_reviews(user_id, limit=arguments.limit)

    async def save_exercise(arguments: SaveExerciseArguments) -> object:
        try:
            exercise = Flashcard(
                category=Category(arguments.category),
                exercise_type=ExerciseType(arguments.exercise_type),
                cefr_level=CEFRLevel(arguments.cefr_level),
                topic=arguments.topic,
                question=arguments.question,
                correct_answer=arguments.correct_answer,
                accepted_answers=tuple(arguments.accepted_answers),
                english_translation=arguments.english_translation,
                german_example_sentence=arguments.german_example_sentence,
                english_example_translation=arguments.english_example_translation,
                explanation=arguments.explanation,
                multiple_choice_options=tuple(arguments.multiple_choice_options),
                tags=tuple(arguments.tags),
                content_source="AI-generated tutor exercise",
            )
        except (TypeError, ValueError) as exc:
            raise ToolValidationError(f"invalid exercise content: {exc}") from exc
        saved = await memory.save_exercise(user_id, exercise)
        stored = await memory.get_exercise(user_id, str(saved["exercise_id"]))
        if stored is None:
            raise RuntimeError("saved exercise could not be retrieved")
        return {
            "exercise_id": saved["exercise_id"],
            "created": saved["created"],
            "topic": stored["topic"],
            "question": stored["question"],
            "exercise_type": stored["exercise_type"],
            "cefr_level": stored["cefr_level"],
        }

    async def record_evaluation(arguments: EvaluationArguments) -> object:
        try:
            UUID(arguments.attempt_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("attempt_id must be a UUID idempotency key") from exc
        if not arguments.assessment.strip():
            raise ValueError("assessment must not be empty")
        if not arguments.correction.strip():
            raise ValueError("correction must not be empty")
        exercise = await memory.get_exercise(user_id, arguments.exercise_id)
        if exercise is None:
            raise ValueError("exercise was not found for this learner")
        mistakes = tuple(
            _parse_mistake(item, str(exercise["topic"])) for item in arguments.mistakes
        )
        recorded = await memory.record_learning_event(
            user_id,
            event_id=arguments.attempt_id,
            exercise_id=arguments.exercise_id,
            topic=str(exercise["topic"]),
            exercise=exercise,
            learner_answer=arguments.learner_answer,
            correction=arguments.correction,
            evaluation_result={
                "assessment": arguments.assessment,
                "score": arguments.score,
                "mistakes": [
                    {"key": item.key, "description": item.description}
                    for item in mistakes
                ],
            },
            score=arguments.score,
            mistakes=mistakes,
        )
        return {"recorded": recorded, "attempt_id": arguments.attempt_id}

    async def update_progress(arguments: ProgressArguments) -> object:
        return await memory.update_learning_progress(
            user_id,
            skill=arguments.skill,
            evidence_event_ids=arguments.evidence_event_ids,
        )

    async def schedule_review(arguments: ReviewScheduleArguments) -> object:
        try:
            rating = ReviewRating(arguments.rating)
        except ValueError as exc:
            raise ValueError("rating must be again, hard, good, or easy") from exc
        return await memory.schedule_review(user_id, arguments.exercise_id, rating)

    async def get_statistics(arguments: StatisticsArguments) -> object:
        return await memory.get_learning_statistics(user_id, days=arguments.days)

    registry.register(
        "get_learner_profile",
        "Retrieve this learner's goals, preferences, observations, and evidence-based proficiency estimates.",
        EmptyArguments,
        _schema({}),
        get_profile,
    )
    registry.register(
        "get_learning_history",
        "Retrieve a bounded set of relevant completed exercises, learner answers, corrections, and evaluation evidence. Use it to avoid repeating the same exercise.",
        HistoryArguments,
        _schema(
            {
                "query": {"type": ["string", "null"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            }
        ),
        get_history,
    )
    registry.register(
        "get_recurring_mistakes",
        "Retrieve repeated learner errors, their frequency, and last occurrence; use these weaknesses to adapt a lesson.",
        MistakeArguments,
        _schema(
            {
                "topic": {"type": ["string", "null"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            }
        ),
        get_mistakes,
    )
    registry.register(
        "get_due_reviews",
        "Retrieve due exercise prompts, prioritizing review before new material. Correct answers and explanations are withheld until the learner has attempted the exercise.",
        DueReviewArguments,
        _schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
        get_due_reviews,
    )
    registry.register(
        "save_exercise",
        "Persist a new contextual German B2 exercise. Reuse is prevented for the same topic, prompt, answer, category, and format. accepted_answers must not repeat correct_answer. Optional fields must use their declared JSON types; for non-multiple-choice tasks omit multiple_choice_options or pass []. Never pass the string 'None'. The result omits the answer.",
        SaveExerciseArguments,
        _schema(
            {
                "category": {
                    "type": "string",
                    "enum": [category.value for category in Category],
                },
                "exercise_type": {
                    "type": "string",
                    "enum": [exercise_type.value for exercise_type in ExerciseType],
                },
                "cefr_level": {
                    "type": "string",
                    "enum": [level.value for level in CEFRLevel],
                },
                "topic": {"type": "string", "minLength": 1},
                "question": {"type": "string", "minLength": 1},
                "correct_answer": {"type": "string", "minLength": 1},
                "german_example_sentence": {"type": "string", "minLength": 1},
                "english_example_translation": {"type": "string", "minLength": 1},
                "explanation": {"type": "string", "minLength": 1},
                "accepted_answers": {"type": "array", "items": {"type": "string"}},
                "english_translation": {"type": ["string", "null"]},
                "multiple_choice_options": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            required=(
                "category",
                "exercise_type",
                "cefr_level",
                "topic",
                "question",
                "correct_answer",
                "german_example_sentence",
                "english_example_translation",
                "explanation",
            ),
        ),
        save_exercise,
    )
    registry.register(
        "record_evaluation",
        "Persist a learner's attempted answer, correction, score from 0 to 1, and specific mistakes for a saved exercise. attempt_id must be a fresh UUID used as an idempotency key.",
        EvaluationArguments,
        _schema(
            {
                "exercise_id": {"type": "string", "minLength": 1},
                "attempt_id": {"type": "string", "format": "uuid"},
                "learner_answer": {"type": "string"},
                "correction": {"type": "string"},
                "assessment": {"type": "string", "minLength": 1},
                "score": {"type": "number", "minimum": 0, "maximum": 1},
                "mistakes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string", "minLength": 1},
                            "description": {"type": "string", "minLength": 1},
                            "topic": {"type": "string"},
                        },
                        "required": ["key", "description"],
                        "additionalProperties": False,
                    },
                },
            },
            required=(
                "exercise_id",
                "attempt_id",
                "learner_answer",
                "correction",
                "assessment",
                "score",
            ),
        ),
        record_evaluation,
    )
    registry.register(
        "update_learning_progress",
        "Update a skill's proficiency estimate only from recorded evaluations for that exact topic. Supply evidence event IDs; at least three distinct valid evaluations are required. The estimate and confidence are derived from recorded exercise levels and scores, not caller claims.",
        ProgressArguments,
        _schema(
            {
                "skill": {"type": "string", "minLength": 1},
                "evidence_event_ids": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "minItems": 1,
                    "maxItems": 20,
                    "uniqueItems": True,
                },
            },
            required=("skill", "evidence_event_ids"),
        ),
        update_progress,
    )
    registry.register(
        "schedule_review",
        "Schedule an evaluated exercise using FSRS and the learner's explicit Again, Hard, Good, or Easy rating. Do not invent a rating. Repeating the same scheduling call is idempotent.",
        ReviewScheduleArguments,
        _schema(
            {
                "exercise_id": {"type": "string", "minLength": 1},
                "rating": {
                    "type": "string",
                    "enum": [rating.value for rating in ReviewRating],
                },
            },
            required=("exercise_id", "rating"),
        ),
        schedule_review,
    )
    registry.register(
        "get_learning_statistics",
        "Retrieve performance statistics and due-review counts for a bounded recent period.",
        StatisticsArguments,
        _schema({"days": {"type": "integer", "minimum": 1, "maximum": 365}}),
        get_statistics,
    )


def _parse_mistake(value: dict[str, str], default_topic: str) -> Mistake:
    if set(value) - {"key", "description", "topic"}:
        raise ValueError("mistakes may contain only key, description, and topic")
    key = value.get("key")
    description = value.get("description")
    topic = value.get("topic", default_topic)
    if not key or not key.strip() or not description or not description.strip():
        raise ValueError("each mistake requires a non-empty key and description")
    if not topic.strip():
        raise ValueError("mistake topic must not be empty")
    return Mistake(key, description, topic)


def _schema(
    properties: dict[str, object], *, required: tuple[str, ...] = ()
) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }
