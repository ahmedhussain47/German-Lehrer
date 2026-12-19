"""Shared learning workflows for Telegram and the Mini App API."""

import asyncio
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from deutsch_lehrer.agent.orchestrator import (
    RunStatus,
    TriggerType,
    TutorOrchestrator,
    TutorRequest,
    TutorRunResult,
)
from deutsch_lehrer.learning.models import Category, LearningMode, ReviewRating
from deutsch_lehrer.memory.sqlite_memory import (
    ActiveMiniAppActivityError,
    EvaluationAttemptConflict,
    SQLiteMemory,
)

_EVALUATION_LEASE_SECONDS = 120


@dataclass(frozen=True, slots=True)
class LessonDecision:
    action: str
    message: str
    exercise: dict[str, object] | None = None
    run_result: TutorRunResult | None = None


@dataclass(frozen=True, slots=True)
class EvaluationExecution:
    event: dict[str, object]
    run_result: TutorRunResult | None


class ActivityConflict(ValueError):
    """The learner activity is stale or incompatible with the requested action."""


class EvaluationInProgress(ActivityConflict):
    """Another request is evaluating this presentation."""


class EvaluationFailed(RuntimeError):
    """The agent did not persist a valid evaluation."""

    def __init__(self, run_result: TutorRunResult) -> None:
        self.run_result = run_result
        super().__init__(f"evaluation did not complete ({run_result.status.value})")


class LearningService:
    def __init__(self, memory: SQLiteMemory, tutor: TutorOrchestrator) -> None:
        self._memory = memory
        self._tutor = tutor

    async def select_lesson(
        self,
        user_id: str,
        *,
        category: Category | None = None,
        exclude_exercise_id: str | None = None,
        force_agent: bool = False,
    ) -> LessonDecision:
        if category is not None and not isinstance(category, Category):
            raise TypeError("category must be a Category or None")
        if not force_agent:
            exercise = await self._find_due(
                user_id, category=category, exclude_exercise_id=exclude_exercise_id
            )
            if exercise is not None:
                return LessonDecision("exercise", "", exercise)

        # Get vocabulary due for teaching (not just FSRS review)
        vocab_due = await self._memory.get_due_vocabulary(
            user_id, limit=5
        )

        # Get vocabulary by teaching stage for progressive introduction
        vocab_introduction = await self._memory.get_vocabulary_by_teaching_stage(
            user_id, "introduction", category
        )

        # Get vocabulary at recognition stage
        vocab_recognition = await self._memory.get_vocabulary_by_teaching_stage(
            user_id, "recognition", category
        )

        # Build context for the autonomous agent
        context_parts = []

        if vocab_introduction:
            vocab = vocab_introduction[0]
            context_parts.append(
                f"Stage A - Introduction: Present vocabulary '{vocab['german_word']}' "
                f"({vocab['lemma']}) with article '{vocab['article']}', "
                f"meaning, pronunciation, examples. Do not assess yet."
            )

        if vocab_recognition:
            vocab = vocab_recognition[0]
            context_parts.append(
                f"Stage B - Recognition: Vocabulary '{vocab['german_word']}' "
                f"({vocab['lemma']}) is ready for interactive recognition exercises "
                f"with selectable answers. Do not require typed translation yet."
            )

        if vocab_due:
            context_parts.append(
                f"Due for review: {len(vocab_due)} vocabulary items need FSRS review."
            )

        # Combine context with lesson planning
        if category is None:
            instruction_parts = [
                "Choose the next useful activity from the learner context, weaknesses, and due reviews.",
                "Prioritize introducing new vocabulary at Stage A before assessing recall.",
                "Progress through stages A→B→C→D based on demonstrated mastery, not just exposure count.",
                "For each new word: present meaning, examples, grammatical information first.",
                "Then recognition exercises with selectable answers before independent recall.",
                "Avoid repeating the same vocabulary unless pedagogically appropriate for reinforcement.",
                "Save any new exercise with save_exercise and present its question without the answer.",
                "If a natural conversation is more useful, answer conversationally.",
            ]
        else:
            instruction_parts = [
                f"Create one contextual B2 exercise in the {category.value} category.",
                "Introduce any new vocabulary at Stage A with meaning, examples, grammatical info.",
                "Progress through stages A→B→C→D based on demonstrated mastery.",
                "For each new word: present meaning, examples, grammatical information first.",
                "Then recognition exercises with selectable answers before independent recall.",
                "Avoid repeating the same vocabulary unless pedagogically appropriate for reinforcement.",
                "Save any new exercise with save_exercise and present only its question.",
                "If this learner has a relevant due review in that category, reinforce it instead.",
            ]

        context_text = " | ".join(context_parts) if context_parts else ""
        full_instruction = " ".join(instruction_parts)
        if context_text:
            full_instruction += f" Context: {context_text}"

        result = await self._tutor.run(
            TutorRequest(
                user_id=user_id,
                trigger=TriggerType.LEARNER_MESSAGE,
                learner_message=full_instruction,
            )
        )

        # Post-tutor: find a due exercise or new vocabulary to present
        exercise = await self._find_due(
            user_id, category=category, exclude_exercise_id=exclude_exercise_id
        )
        if exercise is not None:
            return LessonDecision("exercise", result.answer, exercise, result)
        if result.status is RunStatus.COMPLETED:
            return LessonDecision("conversation", result.answer, run_result=result)
        return LessonDecision(
            "technical_failure",
            "The learning request could not be completed. Please try again.",
            run_result=result,
        )

    async def chat(self, user_id: str, message: str) -> TutorRunResult:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must not be empty")
        return await self._tutor.run(
            TutorRequest(
                user_id=user_id,
                trigger=TriggerType.LEARNER_MESSAGE,
                learner_message=message,
            )
        )

    async def start_activity(
        self, user_id: str, exercise_id: str, mode: LearningMode
    ) -> dict[str, object]:
        if not isinstance(mode, LearningMode):
            raise TypeError("mode must be a LearningMode")
        previous = await self._memory.get_mini_app_activity(user_id)
        if previous is not None and previous["state"] in {
            "awaiting_answer",
            "awaiting_reveal",
            "evaluating",
        }:
            raise ActivityConflict(
                "finish the current activity before starting another"
            )
        try:
            return await self._memory.start_mini_app_activity(
                user_id, exercise_id, mode
            )
        except ActiveMiniAppActivityError as exc:
            raise ActivityConflict(
                "finish the current activity before starting another"
            ) from exc

    async def get_activity(self, user_id: str) -> dict[str, object] | None:
        return await self._memory.get_mini_app_activity(user_id)

    async def evaluate_saved_exercise(
        self,
        user_id: str,
        exercise_id: str,
        *,
        presentation_id: str,
        learner_answer: str,
    ) -> EvaluationExecution:
        if not isinstance(learner_answer, str) or len(learner_answer) > 10000:
            raise ValueError("answer must be text no longer than 10000 characters")
        event_id = _evaluation_event_id(user_id, presentation_id)
        try:
            reservation = await self._memory.begin_evaluation_attempt(
                user_id,
                presentation_id=presentation_id,
                event_id=event_id,
                exercise_id=exercise_id,
                learner_answer=learner_answer,
                lease_seconds=_EVALUATION_LEASE_SECONDS,
            )
        except EvaluationAttemptConflict as exc:
            raise ActivityConflict(
                "this presentation already has a different answer"
            ) from exc
        if reservation["status"] == "completed":
            event = await self._memory.get_learning_event(user_id, event_id)
            if event is None:
                raise RuntimeError("completed evaluation evidence is missing")
            return EvaluationExecution(event, None)
        if reservation["status"] != "reserved":
            raise EvaluationInProgress("this answer is already being evaluated")
        return await self._evaluate_reserved(
            user_id,
            exercise_id,
            presentation_id,
            event_id,
            learner_answer,
        )

    async def reveal_flashcard(
        self, user_id: str, session_id: str, expected_revision: int
    ) -> tuple[dict[str, object], dict[str, object]]:
        activity = await self._require_activity(user_id, session_id, expected_revision)
        if activity["mode"] != LearningMode.FLASHCARD_REVEAL.value:
            raise ActivityConflict("this activity does not allow answer reveal")
        if activity["state"] != "awaiting_reveal":
            raise ActivityConflict("this flashcard has already been revealed")
        exercise = await self._memory.get_exercise(
            user_id, str(activity["exercise_id"])
        )
        if exercise is None:
            raise ValueError("activity exercise is no longer available")
        updated = await self._memory.transition_mini_app_activity(
            user_id,
            session_id,
            expected_revision=expected_revision,
            state="revealed",
        )
        return updated, exercise

    async def submit_answer(
        self,
        user_id: str,
        session_id: str,
        *,
        expected_revision: int,
        learner_answer: str,
    ) -> tuple[dict[str, object], dict[str, object], dict[str, object] | None]:
        if not isinstance(learner_answer, str) or len(learner_answer) > 10000:
            raise ValueError("answer must be text no longer than 10000 characters")
        activity = await self._memory.get_mini_app_activity(user_id)
        if activity is None or activity["session_id"] != session_id:
            raise ActivityConflict("activity session is not current")
        if activity["mode"] != LearningMode.GRADED_RECALL.value:
            raise ActivityConflict("flashcard reveal activities are not graded")
        event_id = _evaluation_event_id(user_id, str(activity["presentation_id"]))
        if activity["state"] == "evaluated":
            cached = activity.get("evaluation_result")
            if (
                not isinstance(cached, dict)
                or cached.get("learner_answer") != learner_answer
            ):
                raise ActivityConflict("this activity already has a different answer")
            follow_up = cached.get("follow_up")
            return (
                activity,
                cached,
                follow_up if isinstance(follow_up, dict) else None,
            )
        if activity["state"] not in {"awaiting_answer", "evaluating"}:
            raise ActivityConflict("this activity is not accepting an answer")
        if (
            activity["state"] == "awaiting_answer"
            and activity["revision"] != expected_revision
        ):
            raise ActivityConflict("activity revision is stale")
        if activity["state"] == "evaluating" and expected_revision not in {
            activity["revision"],
            activity["revision"] - 1,
        }:
            raise ActivityConflict("activity revision is stale")

        exercise_id = str(activity["exercise_id"])
        presentation_id = str(activity["presentation_id"])
        existing_event = await self._memory.get_learning_event(user_id, event_id)
        if existing_event is not None:
            if existing_event["learner_answer"] != learner_answer:
                raise ActivityConflict(
                    "this presentation already has a different answer"
                )
            response = _evaluation_response(existing_event, None)
            follow_up = await self._find_due(
                user_id, category=None, exclude_exercise_id=exercise_id
            )
            if follow_up is not None:
                response["follow_up"] = follow_up
            if activity["state"] != "evaluated":
                updated, response, follow_up = await self._finish_evaluation(
                    user_id,
                    session_id,
                    int(activity["revision"]),
                    response,
                    exercise_id,
                )
                await self._memory.complete_evaluation_attempt(
                    user_id,
                    presentation_id,
                    event_id,
                    _evaluation_evidence(existing_event),
                )
            else:
                updated = activity
            return updated, response, follow_up

        try:
            reservation = await self._memory.begin_evaluation_attempt(
                user_id,
                presentation_id=presentation_id,
                event_id=event_id,
                exercise_id=exercise_id,
                learner_answer=learner_answer,
                lease_seconds=_EVALUATION_LEASE_SECONDS,
            )
        except EvaluationAttemptConflict as exc:
            raise ActivityConflict(
                "this presentation already has a different answer"
            ) from exc
        if reservation["status"] == "completed":
            event = await self._memory.get_learning_event(user_id, event_id)
            if event is None:
                raise RuntimeError("completed evaluation evidence is missing")
            response = _evaluation_response(event, None)
            follow_up = await self._find_due(
                user_id, category=None, exclude_exercise_id=exercise_id
            )
            if follow_up is not None:
                response["follow_up"] = follow_up
            latest = await self._memory.get_mini_app_activity(user_id)
            if latest is None:
                raise RuntimeError("completed activity disappeared")
            if latest["state"] != "evaluated":
                latest, response, follow_up = await self._finish_evaluation(
                    user_id,
                    session_id,
                    int(latest["revision"]),
                    response,
                    exercise_id,
                )
            return latest, response, follow_up
        if reservation["status"] != "reserved":
            raise EvaluationInProgress("this answer is already being evaluated")

        if activity["state"] == "awaiting_answer":
            try:
                activity = await self._memory.transition_mini_app_activity(
                    user_id,
                    session_id,
                    expected_revision=expected_revision,
                    state="evaluating",
                )
            except ValueError as exc:
                await self._memory.fail_evaluation_attempt(
                    user_id, presentation_id, event_id
                )
                raise ActivityConflict(
                    "activity changed before evaluation started"
                ) from exc

        try:
            execution = await self._evaluate_reserved(
                user_id,
                exercise_id,
                presentation_id,
                event_id,
                learner_answer,
            )
            response = _evaluation_response(execution.event, execution.run_result)
            follow_up = await self._find_due(
                user_id, category=None, exclude_exercise_id=exercise_id
            )
            if follow_up is not None:
                response["follow_up"] = follow_up
            updated, response, follow_up = await self._finish_evaluation(
                user_id,
                session_id,
                int(activity["revision"]),
                response,
                exercise_id,
            )
            return updated, response, follow_up
        except asyncio.CancelledError:
            await self._release_failed_evaluation(
                user_id, session_id, presentation_id, event_id, activity
            )
            raise
        except Exception:
            await self._release_failed_evaluation(
                user_id, session_id, presentation_id, event_id, activity
            )
            raise

    async def _evaluate_reserved(
        self,
        user_id: str,
        exercise_id: str,
        presentation_id: str,
        event_id: str,
        learner_answer: str,
    ) -> EvaluationExecution:
        exercise = await self._memory.get_exercise(user_id, exercise_id)
        if exercise is None:
            await self._memory.fail_evaluation_attempt(
                user_id, presentation_id, event_id
            )
            raise ValueError("activity exercise is no longer available")
        instruction = (
            "Evaluate the learner's submitted response for this saved exercise. "
            "Use the exercise as the source of truth. If incorrect, explain the "
            "correct answer and give a concise reason; if correct, confirm why. "
            "Call record_evaluation exactly once with the exact submitted answer "
            "and the supplied trusted attempt identifier. Then create one "
            "distinct context-aware follow-up exercise with save_exercise, "
            "without revealing its answer. Finish with concise useful feedback.\n\n"
            f"Topic: {exercise['topic']}\n"
            f"Question: {exercise['question']}\n"
            f"Correct answer: {exercise['correct_answer']}\n"
            f"Accepted answers: {exercise['accepted_answers']}\n"
            f"English translation: {exercise.get('english_translation') or exercise['correct_answer']}\n"
            f"Explanation: {exercise['explanation']}\n"
            f"German example: {exercise['german_example_sentence']}\n"
            f"Example translation: {exercise['english_example_translation']}\n"
            f"Learner answer:\n{learner_answer}"
        )
        try:
            run_result = await self._tutor.run(
                TutorRequest(
                    user_id=user_id,
                    trigger=TriggerType.LEARNER_MESSAGE,
                    learner_message=instruction,
                    tool_argument_overrides={
                        "record_evaluation": {
                            "exercise_id": exercise_id,
                            "attempt_id": event_id,
                            "learner_answer": learner_answer,
                        }
                    },
                )
            )
            event = await self._memory.get_learning_event(user_id, event_id)
            if event is None:
                await self._memory.fail_evaluation_attempt(
                    user_id, presentation_id, event_id
                )
                raise EvaluationFailed(run_result)
            await self._memory.complete_evaluation_attempt(
                user_id,
                presentation_id,
                event_id,
                _evaluation_evidence(event),
            )
            return EvaluationExecution(event, run_result)
        except asyncio.CancelledError:
            event = await self._memory.get_learning_event(user_id, event_id)
            if event is None:
                await self._memory.fail_evaluation_attempt(
                    user_id, presentation_id, event_id
                )
            raise
        except Exception:
            event = await self._memory.get_learning_event(user_id, event_id)
            if event is None:
                await self._memory.fail_evaluation_attempt(
                    user_id, presentation_id, event_id
                )
            raise

    async def record_rating(
        self,
        user_id: str,
        session_id: str,
        *,
        expected_revision: int,
        rating: ReviewRating,
    ) -> dict[str, object]:
        if not isinstance(rating, ReviewRating):
            raise TypeError("rating must be a ReviewRating")
        activity = await self._memory.get_mini_app_activity(user_id)
        if activity is None or activity["session_id"] != session_id:
            raise ActivityConflict("activity session is not current")
        previous_result = activity.get("evaluation_result")
        if activity["revision"] != expected_revision:
            if (
                isinstance(previous_result, dict)
                and previous_result.get("rating") == rating.value
            ):
                return activity
            raise ActivityConflict("activity revision is stale")
        if activity["state"] not in {"revealed", "evaluated"}:
            raise ActivityConflict("rate the card after reveal or evaluation")
        review_event_id = _review_event_id(user_id, str(activity["presentation_id"]))
        await self.record_review_rating(
            user_id,
            str(activity["exercise_id"]),
            presentation_id=str(activity["presentation_id"]),
            rating=rating,
        )
        updated_result = (
            dict(previous_result) if isinstance(previous_result, dict) else {}
        )
        updated_result.update(
            {"rating": rating.value, "review_event_id": review_event_id}
        )
        return await self._memory.transition_mini_app_activity(
            user_id,
            session_id,
            expected_revision=expected_revision,
            state=str(activity["state"]),
            evaluation_result=updated_result,
        )

    async def record_review_rating(
        self,
        user_id: str,
        exercise_id: str,
        *,
        presentation_id: str,
        rating: ReviewRating,
    ) -> dict[str, object]:
        if not isinstance(rating, ReviewRating):
            raise TypeError("rating must be a ReviewRating")
        return await self._memory.record_flashcard_review(
            user_id,
            exercise_id,
            _review_event_id(user_id, presentation_id),
            rating,
        )

    async def _require_activity(
        self, user_id: str, session_id: str, expected_revision: int
    ) -> dict[str, object]:
        activity = await self._memory.get_mini_app_activity(user_id)
        if activity is None or activity["session_id"] != session_id:
            raise ActivityConflict("activity session is not current")
        if activity["revision"] != expected_revision:
            raise ActivityConflict("activity revision is stale")
        return activity

    async def _release_failed_evaluation(
        self,
        user_id: str,
        session_id: str,
        presentation_id: str,
        event_id: str,
        evaluating: dict[str, object],
    ) -> None:
        event = await self._memory.get_learning_event(user_id, event_id)
        if event is None:
            await self._memory.fail_evaluation_attempt(
                user_id, presentation_id, event_id
            )
            current = await self._memory.get_mini_app_activity(user_id)
            if (
                current is not None
                and current["session_id"] == session_id
                and current["state"] == "evaluating"
                and current["revision"] == evaluating["revision"]
            ):
                await self._memory.transition_mini_app_activity(
                    user_id,
                    session_id,
                    expected_revision=int(evaluating["revision"]),
                    state="awaiting_answer",
                )

    async def _finish_evaluation(
        self,
        user_id: str,
        session_id: str,
        expected_revision: int,
        response: dict[str, object],
        exercise_id: str,
    ) -> tuple[dict[str, object], dict[str, object], dict[str, object] | None]:
        try:
            activity = await self._memory.transition_mini_app_activity(
                user_id,
                session_id,
                expected_revision=expected_revision,
                state="evaluated",
                evaluation_result=response,
            )
            return activity, response, _optional_mapping(response.get("follow_up"))
        except ValueError as exc:
            current = await self._memory.get_mini_app_activity(user_id)
            cached = current.get("evaluation_result") if current is not None else None
            if (
                current is not None
                and current["session_id"] == session_id
                and current["state"] == "evaluated"
                and isinstance(cached, dict)
                and cached.get("learner_answer") == response.get("learner_answer")
            ):
                follow_up = _optional_mapping(cached.get("follow_up"))
                return current, cached, follow_up
            raise ActivityConflict("activity changed during evaluation") from exc

    async def _find_due(
        self,
        user_id: str,
        *,
        category: Category | None,
        exclude_exercise_id: str | None,
    ) -> dict[str, object] | None:
        for exercise in await self._memory.get_due_reviews(user_id, limit=100):
            if exercise["id"] == exclude_exercise_id:
                continue
            if category is not None and exercise["category"] != category.value:
                continue
            return exercise
        return None


def _evaluation_event_id(user_id: str, presentation_id: str) -> str:
    return str(
        uuid5(
            NAMESPACE_URL,
            f"deutsch-lehrer:{user_id}:{presentation_id}:evaluation",
        )
    )


def _optional_mapping(value: object) -> dict[str, object] | None:
    return value if isinstance(value, dict) else None


def _review_event_id(user_id: str, presentation_id: str) -> str:
    return str(
        uuid5(
            NAMESPACE_URL,
            f"deutsch-lehrer:{user_id}:{presentation_id}:rating",
        )
    )


def _evaluation_evidence(event: dict[str, object]) -> dict[str, object]:
    stored_result = event.get("evaluation_result")
    assessment = (
        str(stored_result.get("assessment", ""))
        if isinstance(stored_result, dict)
        else ""
    )
    return {
        "event_id": str(event["event_id"]),
        "learner_answer": str(event["learner_answer"]),
        "correction": str(event["correction"]),
        "score": float(event["score"]),
        "assessment": assessment,
    }


def _evaluation_response(
    event: dict[str, object], run_result: TutorRunResult | None
) -> dict[str, object]:
    evidence = _evaluation_evidence(event)
    message = (
        run_result.answer
        if run_result is not None and run_result.status is RunStatus.COMPLETED
        else evidence["correction"]
    )
    return {"action": "exercise", **evidence, "message": message}
