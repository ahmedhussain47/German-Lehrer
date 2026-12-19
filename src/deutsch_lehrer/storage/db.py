"""SQLite connection and non-destructive, versioned migrations.

The tutor shares the learner database with the legacy exercise tutor and Mini App.
Their tables (and PRAGMA user_version) are never touched: the tutor tracks its own
schema in ``app_schema_migrations``. Every migration is preceded by a full backup.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

MIGRATIONS: dict[int, tuple[str, str]] = {
    1: (
        "tutor core",
        """
        CREATE TABLE vocab_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL UNIQUE,
            german TEXT NOT NULL,
            lemma TEXT NOT NULL,
            meaning TEXT NOT NULL,
            meaning_key TEXT NOT NULL,
            category TEXT NOT NULL,
            cefr_level TEXT NOT NULL DEFAULT 'B2',
            topic TEXT NOT NULL DEFAULT '',
            example TEXT NOT NULL,
            translation TEXT NOT NULL,
            grammar TEXT NOT NULL DEFAULT '',
            article TEXT,
            plural TEXT,
            prepositions TEXT,
            cases TEXT,
            collocation TEXT,
            pronunciation TEXT,
            source TEXT NOT NULL,
            llm_model TEXT,
            status TEXT NOT NULL DEFAULT 'reserve'
                CHECK (status IN ('reserve', 'delivered', 'retired')),
            created_at TEXT NOT NULL,
            delivered_at TEXT
        );
        CREATE INDEX idx_vocab_lemma ON vocab_items(lemma);
        CREATE INDEX idx_vocab_status ON vocab_items(status, id);

        CREATE TABLE deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vocab_id INTEGER NOT NULL REFERENCES vocab_items(id),
            kind TEXT NOT NULL CHECK (kind IN ('new', 'manual', 'review', 'test')),
            local_date TEXT NOT NULL,
            slot_key TEXT NOT NULL UNIQUE,
            sequence INTEGER,
            status TEXT NOT NULL
                CHECK (status IN ('sending', 'delivered', 'failed', 'uncertain')),
            telegram_message_id INTEGER,
            error TEXT,
            created_at TEXT NOT NULL,
            sent_at TEXT
        );
        CREATE INDEX idx_deliveries_date ON deliveries(local_date, status);
        CREATE UNIQUE INDEX idx_deliveries_once_new ON deliveries(vocab_id)
            WHERE kind IN ('new', 'manual', 'test') AND status != 'failed';

        CREATE TABLE word_progress (
            vocab_id INTEGER PRIMARY KEY REFERENCES vocab_items(id),
            stage INTEGER NOT NULL DEFAULT 0,
            understood INTEGER NOT NULL DEFAULT 0,
            saved INTEGER NOT NULL DEFAULT 0,
            exposures INTEGER NOT NULL DEFAULT 0,
            correct INTEGER NOT NULL DEFAULT 0,
            incorrect INTEGER NOT NULL DEFAULT 0,
            stage_streak INTEGER NOT NULL DEFAULT 0,
            fsrs_card_json TEXT,
            due TEXT,
            first_seen_at TEXT,
            last_seen_at TEXT,
            last_practiced_at TEXT,
            mastered_at TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_progress_due ON word_progress(due);

        CREATE TABLE exposures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vocab_id INTEGER NOT NULL REFERENCES vocab_items(id),
            kind TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE exercises (
            exercise_id TEXT PRIMARY KEY,
            vocab_id INTEGER REFERENCES vocab_items(id),
            exercise_type TEXT NOT NULL,
            stage INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            message_id INTEGER,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'answered', 'cancelled')),
            created_at TEXT NOT NULL
        );

        CREATE TABLE exercise_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exercise_id TEXT NOT NULL UNIQUE,
            vocab_id INTEGER,
            exercise_type TEXT NOT NULL,
            stage INTEGER NOT NULL,
            topic TEXT NOT NULL DEFAULT '',
            answer TEXT NOT NULL,
            correct INTEGER NOT NULL,
            score REAL NOT NULL,
            rating TEXT NOT NULL,
            feedback TEXT NOT NULL DEFAULT '',
            llm_model TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_results_vocab ON exercise_results(vocab_id, created_at);

        CREATE TABLE mistakes (
            mistake_key TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            description TEXT NOT NULL,
            example TEXT NOT NULL DEFAULT '',
            count INTEGER NOT NULL DEFAULT 1,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );

        CREATE TABLE study_days (
            local_date TEXT PRIMARY KEY,
            events INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE user_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE app_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE llm_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usage_day TEXT NOT NULL,
            model TEXT NOT NULL,
            purpose TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'pending',
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            latency_ms INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_llm_usage_day ON llm_usage(usage_day, purpose);

        CREATE TABLE llm_cache (
            cache_key TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            llm_model TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE tutor_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            llm_model TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE import_log (
            source TEXT NOT NULL,
            source_uid TEXT NOT NULL,
            vocab_id INTEGER,
            outcome TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            PRIMARY KEY (source, source_uid)
        );
        """,
    ),
    2: (
        "providers, xp and mini app lessons",
        """
        ALTER TABLE llm_usage ADD COLUMN provider TEXT NOT NULL DEFAULT 'openrouter';
        CREATE INDEX idx_llm_usage_provider ON llm_usage(usage_day, provider);

        CREATE TABLE xp_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            local_date TEXT NOT NULL,
            amount INTEGER NOT NULL,
            source TEXT NOT NULL,
            ref TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (source, ref)
        );
        CREATE INDEX idx_xp_day ON xp_events(local_date);

        CREATE TABLE lesson_runs (
            run_id TEXT PRIMARY KEY,
            unit_key TEXT NOT NULL,
            lesson_index INTEGER NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('active', 'completed', 'failed', 'abandoned')),
            queue_json TEXT NOT NULL,
            log_json TEXT NOT NULL DEFAULT '[]',
            words_json TEXT NOT NULL DEFAULT '[]',
            planned INTEGER NOT NULL,
            answered INTEGER NOT NULL DEFAULT 0,
            correct INTEGER NOT NULL DEFAULT 0,
            retries INTEGER NOT NULL DEFAULT 0,
            hearts INTEGER,
            xp INTEGER NOT NULL DEFAULT 0,
            local_date TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE INDEX idx_lesson_runs_unit ON lesson_runs(unit_key, lesson_index, status);

        CREATE TABLE rating_undo (
            token TEXT PRIMARY KEY,
            vocab_id INTEGER NOT NULL,
            exercise_id TEXT NOT NULL,
            progress_json TEXT NOT NULL,
            local_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        )
        """,
    ),
}
CURRENT_VERSION = max(MIGRATIONS)


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class Database:
    def __init__(self, path: Path | str, backup_dir: Path | str | None = None) -> None:
        self.path = Path(path)
        self.backup_dir = Path(backup_dir) if backup_dir else self.path.parent / "backups"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._in_tx = False
        # One connection per process, shared by async handlers and worker threads: the
        # lock keeps a transaction from interleaving with another thread's statements.
        self._lock = threading.RLock()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Atomic write transaction (re-entrant: nested calls join the outer one)."""
        with self._lock:
            if self._in_tx:
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._in_tx = True
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
            finally:
                self._in_tx = False

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple | dict = ()) -> object:
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
        return None if row is None else row[0]

    # ---- migrations -------------------------------------------------------
    def schema_version(self) -> int:
        exists = self.scalar(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_schema_migrations'"
        )
        if not exists:
            return 0
        return int(self.scalar("SELECT COALESCE(MAX(version), 0) FROM app_schema_migrations"))

    def backup(self, label: str) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        target = self.backup_dir / f"{self.path.stem}_{label}_{stamp}.sqlite3"
        dest = sqlite3.connect(target)
        try:
            self.conn.backup(dest)
        finally:
            dest.close()
        return target

    def migrate(self) -> list[int]:
        version = self.schema_version()
        if version > CURRENT_VERSION:
            msg = f"Database tutor schema {version} is newer than this code ({CURRENT_VERSION})"
            raise RuntimeError(msg)
        pending = [v for v in sorted(MIGRATIONS) if v > version]
        if not pending:
            return []
        has_data = bool(self.scalar("SELECT COUNT(*) FROM sqlite_master WHERE type='table'"))
        if has_data:
            path = self.backup(f"pre_tutor_v{pending[-1]}")
            logger.info("Database backed up to %s before migration", path)
        for target in pending:
            name, script = MIGRATIONS[target]
            statements = [s.strip() for s in script.split(";") if s.strip()]
            with self.tx() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS app_schema_migrations ("
                    "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
                )
                # The bot and the API may start together: the other one may have won.
                if conn.execute("SELECT 1 FROM app_schema_migrations WHERE version=?",
                                (target,)).fetchone():
                    continue
                for statement in statements:
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO app_schema_migrations(version, name, applied_at) VALUES (?,?,?)",
                    (target, name, iso(utcnow())),
                )
            logger.info("Applied tutor migration %s (%s)", target, name)
        return pending
