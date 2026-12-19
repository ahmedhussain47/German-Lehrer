"""Typed request and response models for the Mini App API."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    LearningMode,
    ReviewRating,
)


class AgentAction(str, Enum):
    EXERCISE = "exercise"
    CONVERSATION = "conversation"
    TECHNICAL_FAILURE = "technical_failure"


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InitDataRequest(APIModel):
    init_data: str = Field(min_length=1, max_length=8192)


class LocalPasswordRequest(APIModel):
    password: str = Field(min_length=14, max_length=128)


class LocalPasswordResetRequest(APIModel):
    old_password: str = Field(min_length=14, max_length=128)
    new_password: str = Field(min_length=14, max_length=128)


class LocalAuthStatusResponse(APIModel):
    setup_required: bool


class SessionResponse(APIModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    expires_at: str


class CategoryRequest(APIModel):
    category: Category | None = None
    force_agent: bool = False
    mode: LearningMode = LearningMode.GRADED_RECALL


class ChatRequest(APIModel):
    message: str = Field(min_length=1, max_length=10000)


class ChatResponse(APIModel):
    action: AgentAction
    message: str
    run_status: str


class ChatHistoryMessage(APIModel):
    role: Literal["user", "assistant"]
    content: str


class ChatHistoryResponse(APIModel):
    messages: list[ChatHistoryMessage]


class ExerciseCard(APIModel):
    id: str
    category: Category
    exercise_type: ExerciseType
    cefr_level: CEFRLevel
    topic: str
    question: str
    multiple_choice_options: list[str]
    tags: list[str]
    sentence_builder_tokens: list[str] = Field(default_factory=list)


class RevealedExercise(ExerciseCard):
    correct_answer: str
    accepted_answers: list[str]
    english_translation: str | None
    german_example_sentence: str
    english_example_translation: str
    explanation: str
    article: str | None = None
    plural: str | None = None
    grammatical_details: list[str] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)
    collocations: list[str] = Field(default_factory=list)
    pronunciation: str | None = None


class ActivityResponse(APIModel):
    action: AgentAction
    message: str
    activity_id: str | None = None
    presentation_id: str | None = None
    revision: int | None = None
    state: str | None = None
    mode: LearningMode | None = None
    exercise: ExerciseCard | None = None
    revealed_exercise: RevealedExercise | None = None
    evaluation: "EvaluationResponse | None" = None
    run_status: str | None = None


class RevisionRequest(APIModel):
    revision: int = Field(ge=0)


class AnswerRequest(RevisionRequest):
    answer: str = Field(max_length=10000)


class RatingRequest(RevisionRequest):
    rating: ReviewRating


class EvaluationResponse(APIModel):
    action: AgentAction
    message: str
    event_id: str
    learner_answer: str
    correction: str
    score: float = Field(ge=0, le=1)
    revision: int
    state: str
    follow_up: ExerciseCard | None = None


class LearnerProfileResponse(APIModel):
    user_id: str
    goals: list[str]
    preferences: dict[str, object]
    observations: list[dict[str, object]]
    proficiency_estimates: list[dict[str, object]]
    weaknesses: list[dict[str, object]]


class ProgressResponse(APIModel):
    period_days: int
    exercise_count: int
    today_exercise_count: int = 0
    average_score: float
    successful_count: int
    due_review_count: int
    topics: list[dict[str, object]]


class DailyGoalRequest(APIModel):
    daily_goal_exercises: int | None = Field(default=None, ge=1, le=50)


class DailyGoalResponse(APIModel):
    daily_goal_exercises: int | None = Field(default=None, ge=1, le=50)


ActivityResponse.model_rebuild()
