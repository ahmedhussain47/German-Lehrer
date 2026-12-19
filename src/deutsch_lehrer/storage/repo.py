"""All tutor persistence. The LLM never reaches this module except through typed tools."""

from __future__ import annotations

import json
import random
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

from deutsch_lehrer.storage.db import Database, iso, parse_iso, utcnow
from deutsch_lehrer.vocab.models import VocabularyItem, category_group, meaning_key

TOPICS = (
    "Technologie und künstliche Intelligenz",
    "Arbeit und Vorstellungsgespräche",
    "Wirtschaft und Kommunikation am Arbeitsplatz",
    "Gesundheit und Gesellschaft",
    "Umwelt und Nachhaltigkeit",
    "Bildung",
    "Politik und Wirtschaft",
    "Wohnen und Alltag",
)
TOPIC_SHORT = {
    TOPICS[0]: "🤖 Technik & KI",
    TOPICS[1]: "💼 Beruf & Bewerbung",
    TOPICS[2]: "🏢 Business",
    TOPICS[3]: "🩺 Gesundheit",
    TOPICS[4]: "🌱 Umwelt",
    TOPICS[5]: "🎓 Bildung",
    TOPICS[6]: "🏛 Politik & Wirtschaft",
    TOPICS[7]: "🏠 Wohnen & Alltag",
}

# Learning stages (see learning.progression)
STAGE_NAMES = {
    0: "A · Einführung",
    1: "B · Erkennen",
    2: "C · Geführte Übung",
    3: "D · Aktiver Abruf",
    4: "E · Anwendung",
    5: "F · Gefestigt",
}
MASTERED_STAGE = 5


def _hhmm(value: str) -> str:
    try:
        h, m = value.strip().split(":")
        parsed = time(int(h), int(m))
    except (ValueError, AttributeError) as exc:
        msg = f"time must be HH:MM, got {value!r}"
        raise ValueError(msg) from exc
    return parsed.strftime("%H:%M")


class UserSettings(BaseModel):
    daily_target: int = Field(default=20, ge=1, le=60)
    interval_minutes: int = Field(default=30, ge=5, le=240)
    start_time: str = "08:00"
    end_time: str = "17:30"
    timezone: str = "Europe/Berlin"
    level: str = "B2"
    topics: list[str] = Field(default_factory=lambda: list(TOPICS))
    explanation_language: str = "en"
    focus: str = "balanced"
    paused: bool = False
    review_reminders: bool = True
    review_reminder_time: str = "18:00"
    # Mini App (shared with the bot through the same table)
    daily_xp_goal: int = Field(default=30, ge=10, le=500)
    hearts_enabled: bool = False
    animations: bool = True
    audio_on_flip: bool = True

    @field_validator("start_time", "end_time", "review_reminder_time")
    @classmethod
    def _time(cls, v: str) -> str:
        return _hhmm(v)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as exc:
            msg = f"unknown timezone {v!r}"
            raise ValueError(msg) from exc
        return v

    @field_validator("level")
    @classmethod
    def _level(cls, v: str) -> str:
        if v not in {"B1", "B2", "C1"}:
            msg = "level must be B1, B2 or C1"
            raise ValueError(msg)
        return v

    @field_validator("explanation_language")
    @classmethod
    def _lang(cls, v: str) -> str:
        if v not in {"en", "de"}:
            msg = "explanation_language must be en or de"
            raise ValueError(msg)
        return v

    @field_validator("focus")
    @classmethod
    def _focus(cls, v: str) -> str:
        if v not in {"vocabulary", "grammar", "balanced"}:
            msg = "focus must be vocabulary, grammar or balanced"
            raise ValueError(msg)
        return v

    @field_validator("topics")
    @classmethod
    def _topics(cls, v: list[str]) -> list[str]:
        valid = [t for t in v if t in TOPICS]
        return valid or list(TOPICS)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def start(self) -> time:
        return time.fromisoformat(self.start_time)

    @property
    def end(self) -> time:
        return time.fromisoformat(self.end_time)


@dataclass(frozen=True)
class Vocab:
    id: int
    uid: str
    german: str
    lemma: str
    meaning: str
    category: str
    cefr_level: str
    topic: str
    example: str
    translation: str
    grammar: str
    article: str | None
    plural: str | None
    prepositions: str | None
    cases: str | None
    collocation: str | None
    source: str
    llm_model: str | None
    status: str

    @property
    def headword(self) -> str:
        if self.category == "noun" and self.article:
            return f"{self.article} {self.german}"
        return self.german

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Vocab:
        return cls(**{k: row[k] for k in cls.__dataclass_fields__})


@dataclass(frozen=True)
class Progress:
    vocab_id: int
    stage: int
    understood: bool
    saved: bool
    exposures: int
    correct: int
    incorrect: int
    stage_streak: int
    fsrs_card_json: str | None
    due: datetime | None
    mastered_at: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Progress:
        return cls(
            vocab_id=row["vocab_id"],
            stage=row["stage"],
            understood=bool(row["understood"]),
            saved=bool(row["saved"]),
            exposures=row["exposures"],
            correct=row["correct"],
            incorrect=row["incorrect"],
            stage_streak=row["stage_streak"],
            fsrs_card_json=row["fsrs_card_json"],
            due=parse_iso(row["due"]),
            mastered_at=row["mastered_at"],
        )


class DuplicateVocabulary(ValueError):
    pass


class Repo:
    def __init__(self, db: Database, defaults: UserSettings | None = None) -> None:
        self.db = db
        self.defaults = defaults or UserSettings()

    # ---- settings & state --------------------------------------------------
    def settings(self) -> UserSettings:
        data = self.defaults.model_dump()
        for row in self.db.query("SELECT key, value_json FROM user_settings"):
            if row["key"] in data:
                data[row["key"]] = json.loads(row["value_json"])
        try:
            return UserSettings.model_validate(data)
        except ValueError:
            return self.defaults

    def update_setting(self, key: str, value: Any) -> UserSettings:
        current = self.settings().model_dump()
        if key not in current:
            msg = f"unknown setting {key!r}"
            raise KeyError(msg)
        current[key] = value
        validated = UserSettings.model_validate(current)  # raises on invalid values
        if validated.start >= validated.end:
            msg = "start time must be before end time"
            raise ValueError(msg)
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO user_settings(key, value_json, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
                "updated_at=excluded.updated_at",
                (key, json.dumps(getattr(validated, key)), iso(utcnow())),
            )
        return validated

    def get_state(self, key: str, default: str | None = None) -> str | None:
        value = self.db.scalar("SELECT value FROM app_state WHERE key=?", (key,))
        return default if value is None else str(value)

    def set_state(self, key: str, value: str | None) -> None:
        with self.db.tx() as conn:
            if value is None:
                conn.execute("DELETE FROM app_state WHERE key=?", (key,))
            else:
                conn.execute(
                    "INSERT INTO app_state(key, value, updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (key, value, iso(utcnow())),
                )

    # ---- vocabulary ------------------------------------------------------------
    def find_duplicate(self, lemma: str, category: str, meaning: str) -> Vocab | None:
        """Same lemma with the same grammatical usage or the same meaning is a duplicate."""
        key = meaning_key(meaning)
        group = category_group(category)
        for row in self.db.query("SELECT * FROM vocab_items WHERE lemma=?", (lemma,)):
            if category_group(row["category"]) == group or (key and row["meaning_key"] == key):
                return Vocab.from_row(row)
        return None

    def add_vocab(
        self,
        item: VocabularyItem,
        *,
        source: str,
        llm_model: str | None = None,
        status: str = "reserve",
        uid: str | None = None,
        created_at: datetime | None = None,
        delivered_at: datetime | None = None,
    ) -> int:
        if self.find_duplicate(item.lemma, item.category, item.meaning):
            raise DuplicateVocabulary(item.lemma)
        with self.db.tx() as conn:
            cur = conn.execute(
                "INSERT INTO vocab_items(uid, german, lemma, meaning, meaning_key, category, "
                "cefr_level, topic, example, translation, grammar, article, plural, prepositions, "
                "cases, collocation, source, llm_model, status, created_at, delivered_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uid or uuid.uuid4().hex,
                    item.german,
                    item.lemma,
                    item.meaning,
                    item.meaning_key,
                    str(item.category),
                    item.cefr_level,
                    item.topic,
                    item.example,
                    item.translation,
                    item.grammar,
                    item.article,
                    item.plural,
                    item.prepositions,
                    item.cases,
                    item.collocation,
                    source,
                    llm_model,
                    status,
                    iso(created_at or utcnow()),
                    iso(delivered_at) if delivered_at else None,
                ),
            )
            return int(cur.lastrowid)

    def vocab(self, vocab_id: int) -> Vocab | None:
        row = self.db.one("SELECT * FROM vocab_items WHERE id=?", (vocab_id,))
        return Vocab.from_row(row) if row else None

    def vocab_by_lemma(self, lemma: str) -> Vocab | None:
        row = self.db.one(
            "SELECT * FROM vocab_items WHERE lemma=? ORDER BY status='delivered' DESC, id LIMIT 1",
            (lemma,),
        )
        return Vocab.from_row(row) if row else None

    def search_vocab(self, text: str, limit: int = 5) -> list[Vocab]:
        like = f"%{text.strip().lower()}%"
        rows = self.db.query(
            "SELECT * FROM vocab_items WHERE status='delivered' AND "
            "(lemma LIKE ? OR lower(german) LIKE ? OR lower(meaning) LIKE ?) "
            "ORDER BY id DESC LIMIT ?",
            (like, like, like, limit),
        )
        return [Vocab.from_row(r) for r in rows]

    def reserve_count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM vocab_items WHERE status='reserve'"))

    def known_lemmas(self, limit: int = 400) -> list[str]:
        rows = self.db.query("SELECT DISTINCT lemma FROM vocab_items ORDER BY id DESC LIMIT ?", (limit,))
        return [r[0] for r in rows]

    def topic_counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT topic, COUNT(*) FROM vocab_items GROUP BY topic")
        return {r[0]: r[1] for r in rows}

    def next_reserve(self, settings: UserSettings) -> Vocab | None:
        """Pick the next unseen item, rotating through the preferred topics."""
        rows = self.db.query("SELECT * FROM vocab_items WHERE status='reserve' ORDER BY id")
        if not rows:
            return None
        last_topics = [
            r[0]
            for r in self.db.query(
                "SELECT v.topic FROM deliveries d JOIN vocab_items v ON v.id=d.vocab_id "
                "WHERE d.kind IN ('new','manual','test') ORDER BY d.id DESC LIMIT 8"
            )
        ]
        preferred = [r for r in rows if r["topic"] in settings.topics or not r["topic"]]
        level_ok = [r for r in (preferred or rows) if r["cefr_level"] == settings.level]
        pool = level_ok or preferred or rows

        def recency(row: sqlite3.Row) -> int:
            topic = row["topic"]
            return last_topics.index(topic) if topic in last_topics else len(last_topics) + 1

        best = max(pool, key=lambda r: (recency(r), -r["id"]))
        return Vocab.from_row(best)

    def mark_delivered(self, vocab_id: int, when: datetime | None = None) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE vocab_items SET status='delivered', delivered_at=COALESCE(delivered_at, ?) "
                "WHERE id=?",
                (iso(when or utcnow()), vocab_id),
            )
        self.record_exposure(vocab_id, "introduction")

    def delivered_vocab(self, limit: int = 500) -> list[Vocab]:
        rows = self.db.query(
            "SELECT * FROM vocab_items WHERE status='delivered' ORDER BY delivered_at DESC, id DESC "
            "LIMIT ?",
            (limit,),
        )
        return [Vocab.from_row(r) for r in rows]

    def random_delivered(
        self, n: int, *, exclude: set[int] = frozenset(), category: str | None = None
    ) -> list[Vocab]:
        sql = "SELECT * FROM vocab_items WHERE status != 'retired'"
        params: list[Any] = []
        if category:
            sql += " AND category=?"
            params.append(category)
        rows = [r for r in self.db.query(sql, tuple(params)) if r["id"] not in exclude]
        random.shuffle(rows)
        return [Vocab.from_row(r) for r in rows[:n]]

    # ---- deliveries ---------------------------------------------------------------
    def claim_slot(
        self, slot_key: str, vocab_id: int, kind: str, local_date: date, sequence: int | None
    ) -> int | None:
        """Atomically reserve a notification slot. None if the slot was already used."""
        try:
            with self.db.tx() as conn:
                cur = conn.execute(
                    "INSERT INTO deliveries(vocab_id, kind, local_date, slot_key, sequence, status, "
                    "created_at) VALUES (?,?,?,?,?,'sending',?)",
                    (vocab_id, kind, local_date.isoformat(), slot_key, sequence, iso(utcnow())),
                )
                return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return None

    def finish_delivery(
        self, delivery_id: int, status: str, message_id: int | None = None, error: str | None = None
    ) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE deliveries SET status=?, telegram_message_id=?, error=?, sent_at=? WHERE id=?",
                (status, message_id, error, iso(utcnow()), delivery_id),
            )

    def slot_used(self, slot_key: str) -> bool:
        return bool(self.db.scalar("SELECT 1 FROM deliveries WHERE slot_key=?", (slot_key,)))

    def new_words_sent(self, local_date: date) -> int:
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM deliveries WHERE local_date=? AND kind IN ('new','test') "
                "AND status IN ('delivered','sending','uncertain')",
                (local_date.isoformat(),),
            )
        )

    def words_of_day(self, local_date: date) -> list[Vocab]:
        rows = self.db.query(
            "SELECT v.* FROM deliveries d JOIN vocab_items v ON v.id=d.vocab_id "
            "WHERE d.local_date=? AND d.kind IN ('new','manual','test') "
            "AND d.status IN ('delivered','uncertain') ORDER BY d.id",
            (local_date.isoformat(),),
        )
        return [Vocab.from_row(r) for r in rows]

    def recover_inflight(self) -> int:
        """A send that was in progress when the process died may have arrived: never resend."""
        with self.db.tx() as conn:
            cur = conn.execute(
                "UPDATE deliveries SET status='uncertain', error='process stopped during send' "
                "WHERE status='sending'"
            )
            return cur.rowcount

    def delivery_counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT status, COUNT(*) FROM deliveries GROUP BY status")
        return {r[0]: r[1] for r in rows}

    # ---- progress -------------------------------------------------------------------
    def _ensure_progress(self, conn: sqlite3.Connection, vocab_id: int) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO word_progress(vocab_id, updated_at) VALUES (?,?)",
            (vocab_id, iso(utcnow())),
        )

    def progress(self, vocab_id: int) -> Progress:
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
        row = self.db.one("SELECT * FROM word_progress WHERE vocab_id=?", (vocab_id,))
        return Progress.from_row(row)

    def record_exposure(self, vocab_id: int, kind: str) -> None:
        now = iso(utcnow())
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
            conn.execute(
                "INSERT INTO exposures(vocab_id, kind, created_at) VALUES (?,?,?)",
                (vocab_id, kind, now),
            )
            conn.execute(
                "UPDATE word_progress SET exposures=exposures+1, "
                "first_seen_at=COALESCE(first_seen_at, ?), last_seen_at=?, updated_at=? "
                "WHERE vocab_id=?",
                (now, now, now, vocab_id),
            )

    def set_understood(self, vocab_id: int) -> bool:
        """Returns True the first time. Understanding unlocks stage B (recognition)."""
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
            cur = conn.execute(
                "UPDATE word_progress SET understood=1, stage=MAX(stage, 1), updated_at=? "
                "WHERE vocab_id=? AND understood=0",
                (iso(utcnow()), vocab_id),
            )
            return cur.rowcount == 1

    def toggle_saved(self, vocab_id: int) -> bool:
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
            conn.execute(
                "UPDATE word_progress SET saved=1-saved, updated_at=? WHERE vocab_id=?",
                (iso(utcnow()), vocab_id),
            )
        return bool(self.db.scalar("SELECT saved FROM word_progress WHERE vocab_id=?", (vocab_id,)))

    def saved_words(self) -> list[Vocab]:
        rows = self.db.query(
            "SELECT v.* FROM word_progress p JOIN vocab_items v ON v.id=p.vocab_id "
            "WHERE p.saved=1 ORDER BY p.updated_at DESC"
        )
        return [Vocab.from_row(r) for r in rows]

    def mark_due_now(self, vocab_id: int) -> None:
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
            conn.execute(
                "UPDATE word_progress SET due=?, updated_at=? WHERE vocab_id=?",
                (iso(utcnow()), iso(utcnow()), vocab_id),
            )

    def save_progress(
        self,
        vocab_id: int,
        *,
        stage: int,
        stage_streak: int,
        correct_delta: int,
        incorrect_delta: int,
        fsrs_card_json: str,
        due: datetime,
    ) -> None:
        now = iso(utcnow())
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
            conn.execute(
                "UPDATE word_progress SET stage=?, stage_streak=?, correct=correct+?, "
                "incorrect=incorrect+?, fsrs_card_json=?, due=?, last_practiced_at=?, "
                "mastered_at=CASE WHEN ?>=? THEN COALESCE(mastered_at, ?) ELSE NULL END, "
                "updated_at=? WHERE vocab_id=?",
                (
                    stage,
                    stage_streak,
                    correct_delta,
                    incorrect_delta,
                    fsrs_card_json,
                    iso(due),
                    now,
                    stage,
                    MASTERED_STAGE,
                    now,
                    now,
                    vocab_id,
                ),
            )

    def due_vocab(self, now: datetime | None = None, limit: int = 50) -> list[Vocab]:
        rows = self.db.query(
            "SELECT v.* FROM word_progress p JOIN vocab_items v ON v.id=p.vocab_id "
            "WHERE p.due IS NOT NULL AND p.due <= ? ORDER BY p.due LIMIT ?",
            (iso(now or utcnow()), limit),
        )
        return [Vocab.from_row(r) for r in rows]

    def practice_candidates(self, limit: int = 30) -> list[tuple[Vocab, Progress]]:
        """Introduced, not yet mastered words: least practised and lowest stage first."""
        rows = self.db.query(
            "SELECT v.* FROM vocab_items v "
            "LEFT JOIN word_progress p ON p.vocab_id=v.id "
            "WHERE v.status='delivered' AND COALESCE(p.stage, 0) < ? "
            "ORDER BY (p.due IS NOT NULL AND p.due <= ?) DESC, p.last_practiced_at IS NOT NULL, "
            "p.last_practiced_at, p.stage LIMIT ?",
            (MASTERED_STAGE, iso(utcnow()), limit),
        )
        return [(Vocab.from_row(r), self.progress(r["id"])) for r in rows]

    # ---- exercises & evidence -------------------------------------------------------
    def create_exercise(
        self, exercise_type: str, stage: int, payload: dict[str, Any], vocab_id: int | None,
        exercise_id: str | None = None,
    ) -> str:
        exercise_id = exercise_id or uuid.uuid4().hex[:10]
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO exercises(exercise_id, vocab_id, exercise_type, stage, payload_json, "
                "created_at) VALUES (?,?,?,?,?,?)",
                (
                    exercise_id,
                    vocab_id,
                    exercise_type,
                    stage,
                    json.dumps(payload, ensure_ascii=False),
                    iso(utcnow()),
                ),
            )
        return exercise_id

    def exercise(self, exercise_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM exercises WHERE exercise_id=?", (exercise_id,))
        if row is None:
            return None
        data = dict(row)
        data["payload"] = json.loads(row["payload_json"])
        return data

    def set_exercise_message(self, exercise_id: str, message_id: int) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE exercises SET message_id=? WHERE exercise_id=?", (message_id, exercise_id)
            )

    def close_exercise(self, exercise_id: str, status: str = "answered") -> bool:
        """True only for the first close: prevents duplicate learning events."""
        with self.db.tx() as conn:
            cur = conn.execute(
                "UPDATE exercises SET status=? WHERE exercise_id=? AND status='open'",
                (status, exercise_id),
            )
            return cur.rowcount == 1

    def record_result(
        self,
        *,
        exercise_id: str,
        vocab_id: int | None,
        exercise_type: str,
        stage: int,
        topic: str,
        answer: str,
        correct: bool,
        score: float,
        rating: str,
        feedback: str = "",
        llm_model: str | None = None,
        local_date: date | None = None,
        xp: int = 0,
    ) -> bool:
        try:
            with self.db.tx() as conn:
                conn.execute(
                    "INSERT INTO exercise_results(exercise_id, vocab_id, exercise_type, stage, topic, "
                    "answer, correct, score, rating, feedback, llm_model, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        exercise_id,
                        vocab_id,
                        exercise_type,
                        stage,
                        topic,
                        answer[:500],
                        int(correct),
                        score,
                        rating,
                        feedback[:2000],
                        llm_model,
                        iso(utcnow()),
                    ),
                )
                if local_date:
                    conn.execute(
                        "INSERT INTO study_days(local_date, events) VALUES (?,1) "
                        "ON CONFLICT(local_date) DO UPDATE SET events=events+1",
                        (local_date.isoformat(),),
                    )
                    if xp > 0:
                        self._add_xp(conn, local_date, xp, "exercise", exercise_id)
        except sqlite3.IntegrityError:
            return False
        return True

    # ---- XP ---------------------------------------------------------------------------------
    @staticmethod
    def _add_xp(conn: sqlite3.Connection, local_date: date, amount: int, source: str,
                ref: str) -> bool:
        cur = conn.execute(
            "INSERT OR IGNORE INTO xp_events(local_date, amount, source, ref, created_at) "
            "VALUES (?,?,?,?,?)",
            (local_date.isoformat(), amount, source, ref, iso(utcnow())),
        )
        return cur.rowcount == 1

    def add_xp(self, local_date: date, amount: int, source: str, ref: str) -> bool:
        """Idempotent per (source, ref): a bonus is never paid twice."""
        with self.db.tx() as conn:
            return self._add_xp(conn, local_date, amount, source, ref)

    def xp_on(self, local_date: date) -> int:
        return int(self.db.scalar(
            "SELECT COALESCE(SUM(amount), 0) FROM xp_events WHERE local_date=?",
            (local_date.isoformat(),),
        ))

    def xp_total(self) -> int:
        return int(self.db.scalar("SELECT COALESCE(SUM(amount), 0) FROM xp_events"))

    def xp_for_refs(self, refs: list[str]) -> int:
        if not refs:
            return 0
        marks = ",".join("?" * len(refs))
        return int(self.db.scalar(
            f"SELECT COALESCE(SUM(amount), 0) FROM xp_events WHERE ref IN ({marks})",
            tuple(refs),
        ))

    def week_activity(self, today: date, days: int = 7) -> list[dict[str, Any]]:
        start = today - timedelta(days=days - 1)
        xp = {r[0]: r[1] for r in self.db.query(
            "SELECT local_date, SUM(amount) FROM xp_events WHERE local_date>=? GROUP BY local_date",
            (start.isoformat(),))}
        events = {r[0]: r[1] for r in self.db.query(
            "SELECT local_date, events FROM study_days WHERE local_date>=?", (start.isoformat(),))}
        out = []
        for i in range(days):
            d = (start + timedelta(days=i)).isoformat()
            out.append({"date": d, "xp": int(xp.get(d, 0)), "exercises": int(events.get(d, 0))})
        return out

    def add_mistake(self, category: str, description: str, example: str = "") -> None:
        category = category.strip().lower()[:40] or "general"
        description = description.strip()[:200]
        if not description:
            return
        key = f"{category}:{' '.join(description.lower().split())[:120]}"
        now = iso(utcnow())
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO mistakes(mistake_key, category, description, example, count, "
                "first_seen, last_seen) VALUES (?,?,?,?,1,?,?) "
                "ON CONFLICT(mistake_key) DO UPDATE SET count=count+1, last_seen=excluded.last_seen, "
                "example=CASE WHEN excluded.example != '' THEN excluded.example ELSE example END",
                (key, category, description, example.strip()[:200], now, now),
            )

    def top_mistakes(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT category, description, example, count, last_seen FROM mistakes "
            "ORDER BY count DESC, last_seen DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def streak_info(self, today: date) -> dict[str, Any]:
        """Current streak in local days. One missed day per ISO week is bridged by a
        streak freeze (spent automatically), as long as the day before it was studied."""
        days = {
            r[0] for r in self.db.query("SELECT local_date FROM study_days WHERE events > 0")
        }
        studied_today = today.isoformat() in days
        count = 0
        frozen: list[str] = []
        weeks_used: set[tuple[int, int]] = set()
        cursor = today if studied_today else today - timedelta(days=1)
        while True:
            if cursor.isoformat() in days:
                count += 1
                cursor -= timedelta(days=1)
                continue
            week = cursor.isocalendar()[:2]
            before = cursor - timedelta(days=1)
            if week not in weeks_used and before.isoformat() in days:
                weeks_used.add(week)
                frozen.append(cursor.isoformat())
                cursor = before
                continue
            break
        this_week = today.isocalendar()[:2]
        best = max(count, int(self.get_state("best_streak", "0") or 0))
        return {
            "current": count,
            "studied_today": studied_today,
            "frozen_days": frozen,
            "freeze_available": this_week not in weeks_used,
            "best": best,
        }

    def streak(self, today: date) -> int:
        return int(self.streak_info(today)["current"])

    def record_best_streak(self, today: date) -> tuple[int, bool]:
        """Store a new best streak. Returns (current, is_new_record)."""
        info = self.streak_info(today)
        stored = int(self.get_state("best_streak", "0") or 0)
        if info["current"] > stored:
            self.set_state("best_streak", str(info["current"]))
            return info["current"], stored > 0
        return info["current"], False

    def stats(self, today: date) -> dict[str, Any]:
        q = self.db.scalar
        topic_rows = self.db.query(
            "SELECT topic, COUNT(*) AS n, SUM(correct) AS ok FROM exercise_results "
            "WHERE topic != '' GROUP BY topic ORDER BY n DESC LIMIT 8"
        )
        stage_rows = self.db.query(
            "SELECT p.stage, COUNT(*) FROM word_progress p JOIN vocab_items v ON v.id=p.vocab_id "
            "WHERE v.status='delivered' GROUP BY p.stage"
        )
        return {
            "encountered": int(q("SELECT COUNT(*) FROM vocab_items WHERE status='delivered'")),
            "practised": int(
                q("SELECT COUNT(DISTINCT vocab_id) FROM exercise_results WHERE vocab_id IS NOT NULL")
            ),
            "mastered": int(q("SELECT COUNT(*) FROM word_progress WHERE mastered_at IS NOT NULL")),
            "saved": int(q("SELECT COUNT(*) FROM word_progress WHERE saved=1")),
            "due": int(q("SELECT COUNT(*) FROM word_progress WHERE due IS NOT NULL AND due <= ?",
                         (iso(utcnow()),))),
            "exercises": int(q("SELECT COUNT(*) FROM exercise_results")),
            "accuracy": float(q("SELECT COALESCE(AVG(correct), 0) FROM exercise_results")),
            "today_new": self.new_words_sent(today),
            "today_exercises": int(
                q("SELECT COALESCE(events, 0) FROM study_days WHERE local_date=?",
                  (today.isoformat(),)) or 0
            ),
            "streak": self.streak(today),
            "reserve": self.reserve_count(),
            "topics": [(r["topic"], r["n"], r["ok"] or 0) for r in topic_rows],
            "stages": {r[0]: r[1] for r in stage_rows},
            "mistakes": self.top_mistakes(3),
        }

    # ---- Mini App: words, units, undo, lesson runs ---------------------------------------
    def vocab_in_topics(self, topics: tuple[str, ...] | list[str] | None) -> list[Vocab]:
        """Non-retired words of these topics (None: words whose topic is no known topic)."""
        if topics is None:
            marks = ",".join("?" * len(TOPICS))
            rows = self.db.query(
                f"SELECT * FROM vocab_items WHERE status != 'retired' AND topic NOT IN ({marks}) "
                "ORDER BY id", TOPICS)
        else:
            marks = ",".join("?" * len(topics))
            rows = self.db.query(
                f"SELECT * FROM vocab_items WHERE status != 'retired' AND topic IN ({marks}) "
                "ORDER BY id", tuple(topics))
        return [Vocab.from_row(r) for r in rows]

    def stages_for(self, vocab_ids: list[int]) -> dict[int, int]:
        if not vocab_ids:
            return {}
        marks = ",".join("?" * len(vocab_ids))
        rows = self.db.query(
            f"SELECT vocab_id, stage FROM word_progress WHERE vocab_id IN ({marks})",
            tuple(vocab_ids))
        found = {r[0]: r[1] for r in rows}
        return {v: int(found.get(v, 0)) for v in vocab_ids}

    def word_list(self, query: str = "", *, saved_only: bool = False,
                  limit: int = 200) -> list[dict[str, Any]]:
        sql = ("SELECT v.*, COALESCE(p.stage, 0) AS stage, COALESCE(p.saved, 0) AS saved, "
               "p.due AS due FROM vocab_items v LEFT JOIN word_progress p ON p.vocab_id=v.id "
               "WHERE v.status='delivered'")
        params: list[Any] = []
        if saved_only:
            sql += " AND p.saved=1"
        text = query.strip().lower()
        if text:
            like = f"%{text}%"
            sql += " AND (v.lemma LIKE ? OR lower(v.german) LIKE ? OR lower(v.meaning) LIKE ?)"
            params += [like, like, like]
        sql += " ORDER BY v.delivered_at DESC, v.id DESC LIMIT ?"
        params.append(limit)
        out = []
        for r in self.db.query(sql, tuple(params)):
            v = Vocab.from_row(r)
            out.append({"vocab": v, "stage": int(r["stage"]), "saved": bool(r["saved"]),
                        "due": r["due"]})
        return out

    def snapshot_progress(self, vocab_id: int) -> dict[str, Any]:
        with self.db.tx() as conn:
            self._ensure_progress(conn, vocab_id)
        row = self.db.one("SELECT * FROM word_progress WHERE vocab_id=?", (vocab_id,))
        return dict(row)

    def save_undo(self, token: str, vocab_id: int, exercise_id: str, snapshot: dict[str, Any],
                  local_date: date) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO rating_undo(token, vocab_id, exercise_id, progress_json, local_date, "
                "created_at) VALUES (?,?,?,?,?,?)",
                (token, vocab_id, exercise_id, json.dumps(snapshot), local_date.isoformat(),
                 iso(utcnow())),
            )
            conn.execute("DELETE FROM rating_undo WHERE created_at < ?",
                         (iso(utcnow() - timedelta(days=1)),))

    def undo_rating(self, token: str, window_seconds: float, now: datetime | None = None
                    ) -> int | None:
        """Restore the word as it was before the rating. Returns the vocab id, or None if the
        token is unknown, used, or older than the window."""
        now = now or utcnow()
        with self.db.tx() as conn:
            row = conn.execute("SELECT * FROM rating_undo WHERE token=? AND used=0",
                               (token,)).fetchone()
            if row is None:
                return None
            created = parse_iso(row["created_at"])
            if created is None or (now - created).total_seconds() > window_seconds:
                return None
            snap = json.loads(row["progress_json"])
            cols = [c for c in snap if c != "vocab_id"]
            conn.execute(
                f"UPDATE word_progress SET {', '.join(f'{c}=?' for c in cols)} WHERE vocab_id=?",
                (*[snap[c] for c in cols], row["vocab_id"]),
            )
            ex = row["exercise_id"]
            removed = conn.execute("DELETE FROM exercise_results WHERE exercise_id=?", (ex,))
            conn.execute("DELETE FROM exercises WHERE exercise_id=?", (ex,))
            conn.execute("DELETE FROM xp_events WHERE source='exercise' AND ref=?", (ex,))
            if removed.rowcount:
                conn.execute(
                    "UPDATE study_days SET events=MAX(0, events-1) WHERE local_date=?",
                    (row["local_date"],))
            conn.execute("UPDATE rating_undo SET used=1 WHERE token=?", (token,))
            return int(row["vocab_id"])

    def create_lesson_run(self, run_id: str, unit_key: str, lesson_index: int,
                          queue: list[dict[str, Any]], words: list[int], hearts: int | None,
                          local_date: date) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE lesson_runs SET status='abandoned', finished_at=? WHERE status='active'",
                (iso(utcnow()),))
            conn.execute(
                "INSERT INTO lesson_runs(run_id, unit_key, lesson_index, status, queue_json, "
                "words_json, planned, hearts, local_date, started_at) "
                "VALUES (?,?,?,'active',?,?,?,?,?,?)",
                (run_id, unit_key, lesson_index, json.dumps(queue, ensure_ascii=False),
                 json.dumps(words), len(queue), hearts, local_date.isoformat(), iso(utcnow())),
            )

    def lesson_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM lesson_runs WHERE run_id=?", (run_id,))
        if row is None:
            return None
        data = dict(row)
        data["queue"] = json.loads(row["queue_json"])
        data["log"] = json.loads(row["log_json"])
        data["words"] = json.loads(row["words_json"])
        return data

    def update_lesson_run(self, run_id: str, **fields: Any) -> None:
        allowed = {"status", "queue", "log", "answered", "correct", "retries", "hearts", "xp",
                   "finished_at"}
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                msg = f"unknown lesson field {key}"
                raise KeyError(msg)
            column = f"{key}_json" if key in {"queue", "log"} else key
            sets.append(f"{column}=?")
            params.append(json.dumps(value, ensure_ascii=False) if key in {"queue", "log"}
                          else value)
        with self.db.tx() as conn:
            conn.execute(f"UPDATE lesson_runs SET {', '.join(sets)} WHERE run_id=?",
                         (*params, run_id))

    def completed_lessons(self) -> dict[tuple[str, int], float]:
        """Best accuracy of each finished lesson run, by (unit, lesson)."""
        rows = self.db.query(
            "SELECT unit_key, lesson_index, MAX(CAST(correct AS REAL) / MAX(answered, 1)) "
            "FROM lesson_runs WHERE status='completed' GROUP BY unit_key, lesson_index")
        return {(r[0], int(r[1])): float(r[2]) for r in rows}

    # ---- cache & tutor history ----------------------------------------------------------
    def cache_get(self, key: str) -> tuple[str, str | None] | None:
        row = self.db.one("SELECT content, llm_model FROM llm_cache WHERE cache_key=?", (key,))
        return (row[0], row[1]) if row else None

    def cache_set(self, key: str, content: str, llm_model: str | None) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO llm_cache(cache_key, content, llm_model, created_at) "
                "VALUES (?,?,?,?)",
                (key, content, llm_model, iso(utcnow())),
            )

    def add_tutor_message(self, role: str, content: str, llm_model: str | None = None,
                          keep: int = 200) -> None:
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO tutor_messages(role, content, llm_model, created_at) VALUES (?,?,?,?)",
                (role, content[:4000], llm_model, iso(utcnow())),
            )
            conn.execute(
                "DELETE FROM tutor_messages WHERE id NOT IN "
                "(SELECT id FROM tutor_messages ORDER BY id DESC LIMIT ?)",
                (keep,),
            )

    def recent_tutor_messages(self, limit: int = 8) -> list[dict[str, str]]:
        rows = self.db.query(
            "SELECT role, content FROM tutor_messages ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [{"role": r[0], "content": r[1]} for r in reversed(rows)]
