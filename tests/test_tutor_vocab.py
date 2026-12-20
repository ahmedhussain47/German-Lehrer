"""Duplicate detection, generation parsing, German-Vocab-App import and safe migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from deutsch_lehrer.storage.db import Database
from deutsch_lehrer.storage.repo import DuplicateVocabulary, Repo, UserSettings
from deutsch_lehrer.vocab.generator import VocabularyGenerator, parse_batch, store_batch
from deutsch_lehrer.vocab.importer import import_german_vocab_app
from deutsch_lehrer.vocab.models import VocabularyItem, meaning_key, normalize_lemma
from tests.conftest import FakeOpenAI, add_word, make_item, no_sleep, status_error

# ---- normalisation & duplicates ------------------------------------------------------


def test_normalize_lemma():
    assert normalize_lemma("die Entscheidung") == "entscheidung"
    assert normalize_lemma("Entscheidung (die, -en)") == "entscheidung"
    assert normalize_lemma("sich beziehen auf") == "beziehen auf"
    assert meaning_key("to take into account") == meaning_key("take into account / consider")


def test_duplicates_by_lemma_usage_and_meaning(repo):
    add_word(repo, "berücksichtigen", meaning="to take into account")
    with pytest.raises(DuplicateVocabulary):  # same lemma, same usage
        add_word(repo, "Berücksichtigen", meaning="to consider")
    with pytest.raises(DuplicateVocabulary):  # same lemma, same meaning, other category
        add_word(repo, "berücksichtigen", category="expression", meaning="to take into account")
    # Same spelling, different meaning and usage (e.g. noun vs verb) is a different item.
    add_word(repo, "Umfahren", category="noun", article="das", meaning="driving around")


def test_beginner_and_invalid_items_are_rejected():
    for bad in (
        make_item("gehen"),
        make_item("Haus", category="noun", article="das"),
        make_item("Lösung", category="noun"),  # no article
        make_item("bewältigen", example="ohne Satzzeichen"),
    ):
        with pytest.raises(ValueError):
            VocabularyItem.model_validate(bad)


def test_store_batch_records_model_topic_and_rejects_duplicates(repo):
    add_word(repo, "bewältigen")
    raw = parse_batch({"items": [make_item("bewältigen"), make_item("erörtern"),
                                 make_item("x", example="kurz")]})
    outcome = store_batch(repo, raw, topic="Bildung", level="B2", model="m/one:free")
    assert len(outcome.added) == 1
    reasons = dict(outcome.rejected)
    assert reasons["bewältigen"] == "duplicate"
    stored = repo.vocab(outcome.added[0])
    assert stored.llm_model == "m/one:free" and stored.topic == "Bildung"
    assert stored.status == "reserve"


@pytest.mark.asyncio
async def test_generator_refill_tops_up_reserve_and_survives_outage(app_settings, repo, budget):
    from deutsch_lehrer.llm.openrouter import OpenRouterClient

    batch = {"items": [make_item(w) for w in ("erörtern", "bewältigen", "beanspruchen")]}
    fake = FakeOpenAI([batch])
    llm = OpenRouterClient(app_settings, budget, client=fake, sleep=no_sleep)
    repo.update_setting("daily_target", 1)  # reserve target = 2
    gen = VocabularyGenerator(repo, llm, batch_size=6)
    added = await gen.refill(max_batches=3)
    assert added == 3 and repo.reserve_count() == 3
    assert len(fake.calls) == 1  # target reached, no second batch
    assert "Do NOT use any of these already-taught lemmas" in fake.calls[0]["messages"][-1]["content"]
    # Outage: every model fails -> refill returns quietly, reserve untouched.
    repo.update_setting("daily_target", 10)
    fake.completions.responses = [status_error(503)] * 10
    assert await gen.refill(max_batches=1) == 0
    assert repo.reserve_count() == 3


# ---- German-Vocab-App import ----------------------------------------------------------


def _make_gva_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE vocabulary (id INTEGER PRIMARY KEY AUTOINCREMENT, vocabulary_id TEXT, "
        "german TEXT, lemma TEXT, meaning TEXT, category TEXT, cefr_level TEXT, "
        "german_example TEXT, english_translation TEXT, grammatical_info TEXT, article TEXT, "
        "plural TEXT, prepositions TEXT, cases TEXT, generation_timestamp TIMESTAMP, "
        "scheduled_delivery_timestamp TIMESTAMP, actual_delivery_timestamp TIMESTAMP, "
        "telegram_message_id INTEGER, delivery_status TEXT, llm_model TEXT, last_error TEXT, "
        "created_at TIMESTAMP, updated_at TIMESTAMP)"
    )
    rows = [
        ("u1", "dennoch", "dennoch", "nevertheless", "connector", "Er war müde, dennoch kam er.",
         "He was tired, yet he came.", None, "delivered", "2026-12-19T17:35:44+00:00"),
        ("u2", "Ausgleich", "ausgleich", "balance", "noun", "Sport ist ein guter Ausgleich.",
         "Sport is a good balance.", "der", "pending", None),
        ("u3", "Einschränkung", "einschränkung", "restriction", "noun",
         "Es gibt keine Einschränkung.", "There is no restriction.", "die", "pending", None),
        ("u4", "kaputt", "kaputt", "broken", "adjective", "kaputt", "broken!", None, "pending",
         None),  # invalid (not a sentence) and unsent -> skipped
        ("u5", "Stau", "stau", "traffic jam", "noun", "Wir standen im Stau.",
         "We were stuck in traffic.", "der", "failed", None),  # failed -> never imported
    ]
    for uid, german, lemma, meaning, cat, ex, tr, art, status, ts in rows:
        conn.execute(
            "INSERT INTO vocabulary(vocabulary_id, german, lemma, meaning, category, cefr_level, "
            "german_example, english_translation, article, delivery_status, "
            "actual_delivery_timestamp, llm_model, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, german, lemma, meaning, cat, "B2", ex, tr, art, status, ts, "m:free",
             "2026-12-19T10:00:00+00:00"),
        )
    conn.commit()
    conn.close()


def test_import_is_idempotent_and_never_repeats_words(repo, tmp_path):
    gva = tmp_path / "vocabulary.db"
    _make_gva_db(gva)
    add_word(repo, "Ausgleich", category="noun", article="der", meaning="balance",
             delivered=False)  # already known here -> duplicate
    first = import_german_vocab_app(repo, gva)
    assert first.delivered_imported == 1
    assert first.queued_imported == 1  # Einschränkung
    assert first.duplicates == 1 and len(first.invalid) == 1
    dennoch = repo.vocab_by_lemma("dennoch")
    assert dennoch.status == "delivered"  # history: never sent again
    assert repo.next_reserve(UserSettings()).lemma in {"ausgleich", "einschränkung"}

    second = import_german_vocab_app(repo, gva)
    assert second.imported == 0 and second.already_imported == 4
    assert repo.db.scalar("SELECT COUNT(*) FROM vocab_items WHERE lemma='dennoch'") == 1

    # German-Vocab-App keeps sending until its workflow is disabled: re-importing marks the
    # words it sent meanwhile (imported or duplicate) as seen, so they are never repeated.
    conn = sqlite3.connect(gva)
    conn.execute("UPDATE vocabulary SET delivery_status='delivered', "
                 "actual_delivery_timestamp='2026-12-20T09:00:00+00:00' WHERE vocabulary_id IN "
                 "('u2', 'u3')")
    conn.commit()
    conn.close()
    third = import_german_vocab_app(repo, gva)
    assert third.newly_delivered == 2 and third.imported == 0
    assert repo.vocab_by_lemma("einschränkung").status == "delivered"
    assert repo.vocab_by_lemma("ausgleich").status == "delivered"
    assert import_german_vocab_app(repo, gva).newly_delivered == 0


# ---- migrations ---------------------------------------------------------------------------


def test_migration_keeps_legacy_data_and_backs_up_first(tmp_path):
    path = tmp_path / "learner_memory.sqlite3"
    legacy = sqlite3.connect(path)
    legacy.execute("CREATE TABLE learner_profiles (user_id TEXT PRIMARY KEY, created_at TEXT)")
    legacy.execute("INSERT INTO learner_profiles VALUES ('42', 'then')")
    legacy.execute("PRAGMA user_version = 7")
    legacy.commit()
    legacy.close()

    db = Database(path, tmp_path / "backups")
    assert db.migrate() == [1, 2]
    assert db.scalar("SELECT user_id FROM learner_profiles") == "42"
    assert db.scalar("PRAGMA user_version") == 7  # legacy schema version untouched
    backups = list((tmp_path / "backups").glob("*.sqlite3"))
    assert len(backups) == 1
    check = sqlite3.connect(backups[0])
    assert check.execute("SELECT COUNT(*) FROM learner_profiles").fetchone()[0] == 1
    check.close()
    assert db.migrate() == []  # idempotent, no second backup
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1
    db.close()


def test_settings_persist_and_validate(db):
    repo = Repo(db, UserSettings())
    repo.update_setting("daily_target", 30)
    repo.update_setting("timezone", "Asia/Karachi")
    assert Repo(db, UserSettings()).settings().daily_target == 30
    with pytest.raises(ValueError):
        repo.update_setting("timezone", "Mars/Olympus")
    with pytest.raises(ValueError):
        repo.update_setting("start_time", "18:00")  # after end time
    assert repo.settings().timezone == "Asia/Karachi"


def test_word_list_import_adds_seen_words_stars_and_is_idempotent(repo, tmp_path):
    import json

    from deutsch_lehrer.vocab.importer import import_word_list

    reserve_id = add_word(repo, "die Nachhaltigkeit", delivered=False)
    entries = [
        {**make_item("gewährleisten", category="verb", meaning="to ensure"), "saved": True},
        {**make_item("die Nachhaltigkeit")},  # already in the reserve
        {"german": "Haus", "category": "noun", "meaning": "house", "example": "x",
         "translation": "y"},  # invalid
    ]
    path = tmp_path / "words.json"
    path.write_text(json.dumps(entries), encoding="utf-8")

    first = import_word_list(repo, path)
    assert (first.added, first.existing, first.saved, len(first.invalid)) == (1, 1, 1, 1)
    assert repo.vocab(reserve_id).status == "delivered"
    assert [v.german for v in repo.saved_words()] == ["gewährleisten"]

    second = import_word_list(repo, path)
    assert (second.added, second.existing, second.saved) == (0, 2, 0)
    assert len(repo.saved_words()) == 1

    # Never-practised words come first in flashcards and practice.
    cards = {v.german for v, _p in repo.practice_candidates(limit=10)}
    assert {"gewährleisten", "die Nachhaltigkeit"} <= cards
