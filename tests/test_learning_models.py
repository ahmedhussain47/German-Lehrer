from dataclasses import FrozenInstanceError

import pytest

from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    Flashcard,
    LearningSettings,
    ReviewRating,
)


def make_card(
    *,
    exercise_type: ExerciseType = ExerciseType.GERMAN_TO_ENGLISH,
    multiple_choice_options: tuple[str, ...] = (),
    accepted_answers: tuple[str, ...] = (),
    sentence_builder_tokens: tuple[str, ...] = (),
) -> Flashcard:
    return Flashcard(
        category=Category.VOCABULARY,
        exercise_type=exercise_type,
        cefr_level=CEFRLevel.B2,
        topic="Sustainability",
        question="Translate: nachhaltig",
        correct_answer="sustainable",
        german_example_sentence="Das ist nachhaltig.",
        english_example_translation="That is sustainable.",
        explanation="Nachhaltig means sustainable.",
        content_source="Test fixture",
        multiple_choice_options=multiple_choice_options,
        accepted_answers=accepted_answers,
        sentence_builder_tokens=sentence_builder_tokens,
    )


def test_flashcards_get_distinct_persistent_ids_and_are_immutable() -> None:
    first = make_card()
    second = make_card()

    assert first.id != second.id
    with pytest.raises(FrozenInstanceError):
        first.topic = "Changed"


def test_multiple_choice_requires_the_correct_answer_as_an_option() -> None:
    with pytest.raises(ValueError, match="include the correct answer"):
        make_card(
            exercise_type=ExerciseType.MULTIPLE_CHOICE,
            multiple_choice_options=("wrong", "also wrong"),
        )


def test_non_multiple_choice_rejects_options() -> None:
    with pytest.raises(ValueError, match="only valid for multiple-choice"):
        make_card(multiple_choice_options=("sustainable", "durable"))


def test_duplicate_accepted_answers_are_rejected_case_insensitively() -> None:
    with pytest.raises(ValueError, match="accepted_answers must be unique"):
        make_card(accepted_answers=("SUSTAINABLE",))


def test_review_ratings_cover_the_four_fsrs_responses() -> None:
    assert {rating.value for rating in ReviewRating} == {
        "again",
        "hard",
        "good",
        "easy",
    }


def test_learning_settings_accept_configurable_category_shares() -> None:
    settings = LearningSettings(
        daily_new_card_limit=12,
        category_distribution={
            Category.VOCABULARY: 0.75,
            Category.GRAMMAR: 0.25,
        },
    )
    assert settings.daily_new_card_limit == 12
    assert settings.category_distribution[Category.VOCABULARY] == 0.75
    with pytest.raises(TypeError):
        settings.category_distribution[Category.VOCABULARY] = 0.5


def test_sentence_builder_requires_a_word_bank_and_preserves_flashcard_details() -> (
    None
):
    card = make_card(
        exercise_type=ExerciseType.SENTENCE_BUILDER,
        sentence_builder_tokens=("Das", "Auto", "ist", "umweltfreundlich", "."),
    )
    detailed = Flashcard(
        category=card.category,
        exercise_type=card.exercise_type,
        cefr_level=card.cefr_level,
        topic=card.topic,
        question=card.question,
        correct_answer=card.correct_answer,
        german_example_sentence=card.german_example_sentence,
        english_example_translation=card.english_example_translation,
        explanation=card.explanation,
        content_source=card.content_source,
        article="das",
        plural="die Autos",
        grammatical_details=("Neuter noun",),
        synonyms=("Kraftfahrzeug",),
        collocations=("umweltfreundliches Auto",),
        pronunciation="Auto",
        sentence_builder_tokens=card.sentence_builder_tokens,
    )

    assert detailed.article == "das"
    assert detailed.grammatical_details == ("Neuter noun",)
    assert detailed.sentence_builder_tokens == card.sentence_builder_tokens


def test_sentence_builder_rejects_missing_tokens() -> None:
    with pytest.raises(ValueError, match="at least two word tokens"):
        make_card(exercise_type=ExerciseType.SENTENCE_BUILDER)


@pytest.mark.parametrize(
    ("limit", "distribution", "message"),
    [
        (-1, {Category.VOCABULARY: 1.0}, "non-negative integer"),
        (5, {Category.VOCABULARY: 0.5}, "sum to 1.0"),
    ],
)
def test_learning_settings_reject_invalid_values(
    limit: int,
    distribution: dict[Category, float],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        LearningSettings(limit, distribution)
