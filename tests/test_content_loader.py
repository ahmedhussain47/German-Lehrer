import json
from pathlib import Path

import pytest

from deutsch_lehrer.content.loader import ContentValidationError, load_flashcards
from deutsch_lehrer.learning.models import Category, ExerciseType

SAMPLE_PATH = (
    Path(__file__).parents[1]
    / "src"
    / "deutsch_lehrer"
    / "content"
    / "sample_flashcards.json"
)


def test_sample_content_loads_utf8_and_covers_all_categories_and_exercises() -> None:
    cards = load_flashcards(SAMPLE_PATH)

    assert len(cards) == 12
    assert {card.category for card in cards} == set(Category)
    assert set(ExerciseType) - {ExerciseType.SENTENCE_BUILDER} <= {
        card.exercise_type for card in cards
    }
    assert any("ä" in card.question or "ü" in card.question for card in cards)
    assert len({card.id for card in cards}) == len(cards)


def test_loader_accepts_extended_details_and_legacy_content(
    tmp_path: Path,
) -> None:
    data = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    data[0].update(
        {
            "article": "das",
            "plural": "die Beispiele",
            "grammatical_details": ["Neuter noun"],
            "synonyms": ["Muster"],
            "collocations": ["ein gutes Beispiel"],
            "pronunciation": "Bey-shpeel",
        }
    )
    path = tmp_path / "extended-content.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    cards = load_flashcards(path)

    assert cards[0].article == "das"
    assert cards[0].plural == "die Beispiele"
    assert cards[0].synonyms == ("Muster",)
    assert cards[1].article is None


def test_loader_rejects_duplicate_ids(tmp_path: Path) -> None:
    data = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    data[1]["id"] = data[0]["id"]
    path = tmp_path / "duplicate-id.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ContentValidationError, match="duplicates ID"):
        load_flashcards(path)


def test_loader_rejects_duplicate_questions_even_with_different_ids(
    tmp_path: Path,
) -> None:
    data = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    data[1]["question"] = f"  {data[0]['question']}  "
    path = tmp_path / "duplicate-question.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ContentValidationError, match="duplicates question"):
        load_flashcards(path)


def test_loader_rejects_invalid_enum_values(tmp_path: Path) -> None:
    data = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    data[0]["category"] = "idioms"
    path = tmp_path / "invalid-category.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ContentValidationError, match="idioms"):
        load_flashcards(path)


def test_loader_rejects_malformed_content_and_reports_card_index(
    tmp_path: Path,
) -> None:
    data = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    data[0]["unknown"] = "not part of the schema"
    path = tmp_path / "unexpected-field.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ContentValidationError, match=r"flashcards\[0\].*unknown"):
        load_flashcards(path)


def test_loader_reports_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(ContentValidationError, match="invalid JSON"):
        load_flashcards(path)
