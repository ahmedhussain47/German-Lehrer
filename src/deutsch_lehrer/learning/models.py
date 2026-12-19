"""Domain models for learning content and review responses."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from math import isclose, isfinite
from types import MappingProxyType
from uuid import uuid4


class Category(str, Enum):
    VOCABULARY = "vocabulary"
    EXPRESSIONS_COLLOCATIONS = "expressions_collocations"
    GRAMMAR = "grammar"
    VERBS_WITH_PREPOSITIONS = "verbs_with_prepositions"
    CONNECTORS = "connectors"
    B2_EXAM_TOPICS = "b2_exam_topics"


class ExerciseType(str, Enum):
    GERMAN_TO_ENGLISH = "german_to_english"
    ENGLISH_TO_GERMAN = "english_to_german"
    FILL_IN_THE_BLANK = "fill_in_the_blank"
    MULTIPLE_CHOICE = "multiple_choice"
    OPEN_ENDED = "open_ended"
    SENTENCE_BUILDER = "sentence_builder"


class CEFRLevel(str, Enum):
    A1 = "A1"
    A2 = "A2"
    B1 = "B1"
    B2 = "B2"
    C1 = "C1"
    C2 = "C2"


class ReviewRating(str, Enum):
    AGAIN = "again"
    HARD = "hard"
    GOOD = "good"
    EASY = "easy"


class LearningMode(str, Enum):
    GRADED_RECALL = "graded_recall"
    FLASHCARD_REVEAL = "flashcard_reveal"


@dataclass(frozen=True, slots=True)
class LearningSettings:
    daily_new_card_limit: int
    category_distribution: Mapping[Category, float]

    def __post_init__(self) -> None:
        if (
            isinstance(self.daily_new_card_limit, bool)
            or not isinstance(self.daily_new_card_limit, int)
            or self.daily_new_card_limit < 0
        ):
            raise ValueError("daily_new_card_limit must be a non-negative integer")

        if not self.category_distribution:
            raise ValueError("category_distribution must not be empty")

        distribution = dict(self.category_distribution)
        if any(not isinstance(category, Category) for category in distribution):
            raise TypeError("category_distribution keys must be Category values")
        if any(
            isinstance(share, bool)
            or not isinstance(share, (int, float))
            or not isfinite(share)
            or share < 0
            for share in distribution.values()
        ):
            raise ValueError("category shares must be finite, non-negative numbers")
        if not isclose(sum(distribution.values()), 1.0):
            raise ValueError("category shares must sum to 1.0")

        object.__setattr__(
            self, "category_distribution", MappingProxyType(distribution)
        )


@dataclass(frozen=True, slots=True)
class Flashcard:
    category: Category
    exercise_type: ExerciseType
    cefr_level: CEFRLevel
    topic: str
    question: str
    correct_answer: str
    german_example_sentence: str
    english_example_translation: str
    explanation: str
    content_source: str
    accepted_answers: tuple[str, ...] = ()
    english_translation: str | None = None
    multiple_choice_options: tuple[str, ...] = ()
    sentence_builder_tokens: tuple[str, ...] = ()
    article: str | None = None
    plural: str | None = None
    grammatical_details: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    collocations: tuple[str, ...] = ()
    pronunciation: str | None = None
    tags: tuple[str, ...] = ()
    id: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self) -> None:
        for name in (
            "id",
            "topic",
            "question",
            "correct_answer",
            "german_example_sentence",
            "english_example_translation",
            "explanation",
            "content_source",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")

        if self.english_translation is not None and (
            not isinstance(self.english_translation, str)
            or not self.english_translation.strip()
        ):
            raise ValueError("english_translation must be non-empty when provided")

        for name, enum_type in (
            ("category", Category),
            ("exercise_type", ExerciseType),
            ("cefr_level", CEFRLevel),
        ):
            if not isinstance(getattr(self, name), enum_type):
                raise TypeError(f"{name} must be a {enum_type.__name__}")

        for name in ("accepted_answers", "multiple_choice_options", "tags", "grammatical_details", "synonyms", "collocations", "sentence_builder_tokens"):
            values = getattr(self, name)
            if not isinstance(values, (tuple, list)):
                raise TypeError(f"{name} must be a sequence of strings")
            if any(not isinstance(item, str) or not item.strip() for item in values):
                raise ValueError(f"{name} must contain only non-empty strings")
            object.__setattr__(self, name, tuple(values))

        if self.exercise_type is ExerciseType.MULTIPLE_CHOICE:
            options = {_normalize(option) for option in self.multiple_choice_options}
            if len(options) < 2:
                raise ValueError("multiple-choice questions need at least two options")
            if _normalize(self.correct_answer) not in options:
                raise ValueError(
                    "multiple-choice options must include the correct answer"
                )
        elif self.multiple_choice_options:
            raise ValueError(
                "multiple_choice_options are only valid for multiple-choice questions"
            )

        if self.exercise_type is ExerciseType.SENTENCE_BUILDER:
            if len(self.sentence_builder_tokens) < 2:
                raise ValueError("sentence builders need at least two word tokens")
        elif self.sentence_builder_tokens:
            raise ValueError(
                "sentence_builder_tokens are only valid for sentence builders"
            )

        answers = [self.correct_answer, *self.accepted_answers]
        normalized_answers = [_normalize(answer) for answer in answers]
        if len(normalized_answers) != len(set(normalized_answers)):
            raise ValueError(
                "accepted_answers must be unique and differ from the answer"
            )


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()
