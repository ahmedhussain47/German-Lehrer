"""Idempotent import of German-Vocab-App's vocabulary (delivered history + unsent queue)."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from deutsch_lehrer.storage.db import iso, parse_iso, utcnow
from deutsch_lehrer.storage.repo import DuplicateVocabulary, Repo
from deutsch_lehrer.vocab.models import VocabularyItem, normalize_lemma

logger = logging.getLogger(__name__)
SOURCE = "german-vocab-app"


@dataclass
class ImportReport:
    delivered_imported: int = 0
    queued_imported: int = 0
    already_imported: int = 0
    newly_delivered: int = 0  # queued here, but German-Vocab-App has sent them since
    duplicates: int = 0
    invalid: list[tuple[str, str]] = field(default_factory=list)

    @property
    def imported(self) -> int:
        return self.delivered_imported + self.queued_imported

    @property
    def skipped(self) -> int:
        return self.already_imported + self.duplicates + len(self.invalid)


def import_german_vocab_app(repo: Repo, source_db: Path) -> ImportReport:
    if not Path(source_db).is_file():
        msg = f"German-Vocab-App database not found: {source_db}"
        raise FileNotFoundError(msg)
    report = ImportReport()
    src = sqlite3.connect(f"file:{Path(source_db).as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        rows = src.execute(
            "SELECT * FROM vocabulary WHERE delivery_status != 'failed' ORDER BY id"
        ).fetchall()
    finally:
        src.close()

    for row in rows:
        source_uid = row["vocabulary_id"] or f"id-{row['id']}"
        delivered = row["delivery_status"] in ("delivered", "uncertain", "sending")
        done = repo.db.one(
            "SELECT vocab_id FROM import_log WHERE source=? AND source_uid=?", (SOURCE, source_uid)
        )
        if done:
            report.already_imported += 1
            if delivered and _mark_seen(repo, done[0], row):
                report.newly_delivered += 1
            continue
        outcome: str
        vocab_id: int | None = None
        try:
            item = VocabularyItem.model_validate(
                {
                    "german": row["german"],
                    "lemma": row["lemma"] or normalize_lemma(row["german"]),
                    "meaning": row["meaning"],
                    "category": row["category"],
                    "cefr_level": row["cefr_level"] or "B2",
                    "example": row["german_example"],
                    "translation": row["english_translation"],
                    "grammar": row["grammatical_info"] or "",
                    "article": row["article"],
                    "plural": row["plural"],
                    "prepositions": row["prepositions"],
                    "cases": row["cases"],
                }
            )
        except ValidationError as exc:
            if not delivered:
                report.invalid.append((row["german"], exc.errors()[0]["msg"]))
                _log(repo, source_uid, None, "invalid")
                continue
            # Already sent to the learner: keep it so it is never repeated, unvalidated.
            item = VocabularyItem.model_construct(
                german=row["german"], lemma=row["lemma"] or normalize_lemma(row["german"]),
                meaning=row["meaning"], category=row["category"], cefr_level="B2", topic="",
                example=row["german_example"], translation=row["english_translation"],
                grammar=row["grammatical_info"] or "", article=row["article"],
                plural=row["plural"], prepositions=row["prepositions"], cases=row["cases"],
                collocation=None,
            )
        try:
            when = parse_iso(row["actual_delivery_timestamp"]) if delivered else None
            vocab_id = repo.add_vocab(
                item,
                source=SOURCE,
                llm_model=row["llm_model"],
                status="delivered" if delivered else "reserve",
                created_at=parse_iso(row["created_at"]) or utcnow(),
                delivered_at=when or (utcnow() if delivered else None),
            )
            if delivered:
                repo.record_exposure(vocab_id, "imported_delivery")
                report.delivered_imported += 1
                outcome = "imported_delivered"
            else:
                report.queued_imported += 1
                outcome = "imported_queue"
        except DuplicateVocabulary:
            report.duplicates += 1
            outcome = "duplicate"
            existing = repo.find_duplicate(item.lemma, str(item.category), item.meaning)
            vocab_id = existing.id if existing else None  # remembered for later re-imports
            if delivered and _mark_seen(repo, vocab_id, row):
                report.newly_delivered += 1
        _log(repo, source_uid, vocab_id, outcome)
    logger.info(
        "German-Vocab-App import: %d imported (%d delivered, %d queued), %d skipped",
        report.imported, report.delivered_imported, report.queued_imported, report.skipped,
    )
    return report


def _mark_seen(repo: Repo, vocab_id: int | None, row: sqlite3.Row) -> bool:
    """The learner already got this word from German-Vocab-App: never send it again."""
    if vocab_id is None:
        return False
    vocab = repo.vocab(vocab_id)
    if vocab is None or vocab.status != "reserve":
        return False
    repo.mark_delivered(vocab_id, parse_iso(row["actual_delivery_timestamp"]) or utcnow())
    return True


def _log(repo: Repo, source_uid: str, vocab_id: int | None, outcome: str) -> None:
    with repo.db.tx() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO import_log(source, source_uid, vocab_id, outcome, imported_at) "
            "VALUES (?,?,?,?,?)",
            (SOURCE, source_uid, vocab_id, outcome, iso(utcnow())),
        )


# ---- personal word lists ------------------------------------------------------------------
WORDLIST_SOURCE = "word-list"


@dataclass
class WordListReport:
    added: int = 0
    existing: int = 0
    saved: int = 0
    invalid: list[tuple[str, str]] = field(default_factory=list)


def import_word_list(repo: Repo, path: Path) -> WordListReport:
    """Import words the learner already met elsewhere (JSON list of vocabulary items).

    Each word becomes 'delivered' (seen, never sent again as a new word), so it shows up
    in flashcards, lessons and practice at stage A. A word that already exists is not
    duplicated; a reserve copy is marked as seen. ``"saved": true`` stars the word.
    Running the import again changes nothing.
    """
    import json

    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        msg = "word list must be a JSON array of objects"
        raise TypeError(msg)
    report = WordListReport()
    for entry in entries:
        data = dict(entry)
        star = bool(data.pop("saved", False))
        try:
            item = VocabularyItem.model_validate(data)
        except ValidationError as exc:
            report.invalid.append((str(entry.get("german")), exc.errors()[0]["msg"]))
            continue
        existing = repo.find_duplicate(item.lemma, str(item.category), item.meaning)
        if existing:
            report.existing += 1
            vocab_id = existing.id
            if existing.status == "reserve":
                repo.mark_delivered(vocab_id, utcnow())
                repo.record_exposure(vocab_id, "word_list")
        else:
            vocab_id = repo.add_vocab(item, source=WORDLIST_SOURCE, status="delivered",
                                      delivered_at=utcnow())
            repo.record_exposure(vocab_id, "word_list")
            report.added += 1
        if star and not any(v.id == vocab_id for v in repo.saved_words()):
            repo.toggle_saved(vocab_id)
            report.saved += 1
    logger.info("Word list import: %d added, %d already known, %d starred, %d invalid",
                report.added, report.existing, report.saved, len(report.invalid))
    return report
