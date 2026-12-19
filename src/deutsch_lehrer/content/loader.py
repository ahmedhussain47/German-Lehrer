"""Load and validate UTF-8 JSON flashcard content."""

import json
import unicodedata
from pathlib import Path
from typing import Any

from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    Flashcard,
)


class ContentValidationError(ValueError):
    """Raised when a content file is malformed or contains invalid cards."""


_REQUIRED_FIELDS = {
    "id",
    "category",
    "exercise_type",
    "cefr_level",
    "topic",
    "question",
    "correct_answer",
    "german_example_sentence",
    "english_example_translation",
    "explanation",
    "content_source",
}
_OPTIONAL_FIELDS = {
    "accepted_answers",
    "english_translation",
    "multiple_choice_options",
    "tags",
    "article",
    "plural",
    "grammatical_details",
    "synonyms",
    "collocations",
    "pronunciation",
}


def load_flashcards(path: str | Path) -> list[Flashcard]:
    """Read a JSON array of flashcards and reject duplicate IDs or questions."""
    content_path = Path(path)
    try:
        data = json.loads(content_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ContentValidationError(
            f"{content_path}: invalid JSON at line {exc.lineno}, column {exc.colno}"
        ) from exc

    if not isinstance(data, list):
        raise ContentValidationError(
            f"{content_path}: expected a JSON array of flashcards"
        )

    cards = [
        _parse_flashcard(item, index, content_path) for index, item in enumerate(data)
    ]
    _validate_unique(cards, content_path)
    return cards


def _parse_flashcard(item: Any, index: int, path: Path) -> Flashcard:
    location = f"{path}: flashcards[{index}]"
    if not isinstance(item, dict):
        raise ContentValidationError(f"{location}: expected an object")

    missing = _REQUIRED_FIELDS - item.keys()
    extra = item.keys() - _REQUIRED_FIELDS - _OPTIONAL_FIELDS
    if missing:
        raise ContentValidationError(
            f"{location}: missing required fields: {', '.join(sorted(missing))}"
        )
    if extra:
        raise ContentValidationError(
            f"{location}: unknown fields: {', '.join(sorted(extra))}"
        )

    try:
        return Flashcard(
            id=_required_string(item, "id", location),
            category=Category(_required_string(item, "category", location)),
            exercise_type=ExerciseType(
                _required_string(item, "exercise_type", location)
            ),
            cefr_level=CEFRLevel(_required_string(item, "cefr_level", location)),
            topic=_required_string(item, "topic", location),
            question=_required_string(item, "question", location),
            correct_answer=_required_string(item, "correct_answer", location),
            accepted_answers=_string_tuple(item, "accepted_answers", location),
            english_translation=_optional_string(item, "english_translation", location),
            german_example_sentence=_required_string(
                item, "german_example_sentence", location
            ),
            english_example_translation=_required_string(
                item, "english_example_translation", location
            ),
            explanation=_required_string(item, "explanation", location),
            multiple_choice_options=_string_tuple(
                item, "multiple_choice_options", location
            ),
            tags=_string_tuple(item, "tags", location),
            content_source=_required_string(item, "content_source", location),
            article=_optional_string(item, "article", location),
            plural=_optional_string(item, "plural", location),
            grammatical_details=_string_tuple(
                item, "grammatical_details", location
            ),
            synonyms=_string_tuple(item, "synonyms", location),
            collocations=_string_tuple(item, "collocations", location),
            pronunciation=_optional_string(item, "pronunciation", location),
        )
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ContentValidationError):
            raise
        raise ContentValidationError(f"{location}: {exc}") from exc


def _required_string(item: dict[str, Any], name: str, location: str) -> str:
    value = item[name]
    if not isinstance(value, str) or not value.strip():
        raise ContentValidationError(f"{location}: {name} must be a non-empty string")
    return value


def _optional_string(item: dict[str, Any], name: str, location: str) -> str | None:
    value = item.get(name)
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ContentValidationError(
            f"{location}: {name} must be a non-empty string or null"
        )
    return value


def _string_tuple(item: dict[str, Any], name: str, location: str) -> tuple[str, ...]:
    value = item.get(name, [])
    if not isinstance(value, list) or any(
        not isinstance(entry, str) or not entry.strip() for entry in value
    ):
        raise ContentValidationError(f"{location}: {name} must be an array of strings")
    return tuple(value)


def _validate_unique(cards: list[Flashcard], path: Path) -> None:
    ids: set[str] = set()
    questions: set[str] = set()
    for index, card in enumerate(cards):
        normalized_id = card.id.casefold()
        if normalized_id in ids:
            raise ContentValidationError(
                f"{path}: flashcards[{index}] duplicates ID {card.id!r}"
            )
        ids.add(normalized_id)

        normalized_question = unicodedata.normalize(
            "NFC", " ".join(card.question.split())
        ).casefold()
        if normalized_question in questions:
            raise ContentValidationError(
                f"{path}: flashcards[{index}] duplicates question {card.question!r}"
            )
        questions.add(normalized_question)
