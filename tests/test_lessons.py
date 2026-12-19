"""Phase 2 shared learning layer: lessons, XP, streak freeze, undo, shared FSRS, concurrency."""

from __future__ import annotations

import json
import random
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fsrs import Card, Scheduler

from deutsch_lehrer.learning.engine import (
    XP_CORRECT,
    LearningEngine,
    check_pairs,
    check_tokens,
    check_typed,
)
from deutsch_lehrer.learning.lessons import (
    LESSON_BONUS_XP,
    PERFECT_BONUS_XP,
    UNITS,
    LessonConflict,
    LessonError,
    LessonService,
    ReviewService,
    profile,
)
from deutsch_lehrer.notify.schedule import local_today
from deutsch_lehrer.storage.db import Database
from deutsch_lehrer.storage.repo import TOPICS, Repo, UserSettings
from tests.conftest import add_word

CASES = json.loads((Path(__file__).parent / "fixtures" / "answer_cases.json").read_text("utf-8"))
TODAY = date(2026, 12, 20)
TOPIC = TOPICS[5]  # Bildung -> unit "education"
NOUNS = [("Entscheidung", "die", "the decision"), ("Anforderung", "die", "the requirement"),
         ("Ansatz", "der", "the approach"), ("Gehalt", "das", "the salary"),
         ("Bewerbung", "die", "the application"), ("Vertrag", "der", "the contract")]


@pytest.fixture
def engine(repo):
    return LearningEngine(repo, Scheduler(enable_fuzzing=False), random.Random(7))


@pytest.fixture
def lessons(repo, engine):
    return LessonService(repo, engine, None, random.Random(3))


def seed_unit(repo: Repo, n: int = 6, delivered: bool = False) -> list[int]:
    ids = []
    for german, article, meaning in NOUNS[:n]:
        ids.append(add_word(repo, german, delivered=delivered, category="noun", article=article,
                            plural=german + "en", meaning=meaning, topic=TOPIC,
                            example=f"Die {german} ist für uns heute sehr wichtig.",
                            translation=f"The {meaning} is very important for us today."))
    return ids


def right_answer(item: dict) -> dict:
    """Answer an item correctly using only what the client receives."""
    if item["kind"] == "intro":
        return {}
    check = item.get("check", {})
    if "answer" in check:
        return {"choice": check["answer"]}
    if "accepted" in check:
        return {"text": check["accepted"][0]}
    if "target" in check:
        return {"tiles": check["target"]}
    if "pairs" in check:
        return {"attempts": [[k, v] for k, v in check["pairs"].items()]}
    raise AssertionError(item)


def wrong_answer(item: dict) -> dict:
    check = item["check"]
    if "answer" in check:
        return {"choice": (check["answer"] + 1) % len(item["options"])}
    if "accepted" in check:
        return {"text": "völlig falsch"}
    if "target" in check:
        return {"tiles": list(reversed(check["target"]))}
    left = list(check["pairs"])
    rights = list(check["pairs"].values())
    return {"attempts": [[left[0], rights[1]], [left[0], rights[2]]]
            + [[k, v] for k, v in check["pairs"].items()]}


# ---- shared answer checking (same vectors as the frontend) ---------------------------------

@pytest.mark.parametrize("case", CASES["typed"], ids=lambda c: c["answer"] or "empty")
def test_typed_answer_vectors(case):
    verdict = check_typed(case["answer"], case["accepted"], case["article"])
    assert (verdict["correct"], verdict["rating"]) == (case["correct"], case["rating"])


@pytest.mark.parametrize("case", CASES["tokens"])
def test_token_vectors(case):
    assert check_tokens(case["tiles"], case["target"]) is case["correct"]


@pytest.mark.parametrize("case", CASES["pairs"])
def test_pairs_vectors(case):
    result = check_pairs(case["attempts"], case["pairs"])
    assert (list(result) if result else None) == case["result"]


# ---- path ---------------------------------------------------------------------------------

def test_path_units_and_lesson_states(repo, lessons):
    seed_unit(repo, 6)
    path = lessons.path()
    assert [u["key"] for u in path] == [u.key for u in UNITS]
    assert len(path) == 10 and path[-2]["kind"] == "connectors" and path[-1]["kind"] == "grammar"
    edu = next(u for u in path if u["key"] == "education")
    assert [lesson["state"] for lesson in edu["lessons"]] == ["current", "locked"]  # 6 words -> 4 + 2
    assert edu["lessons"][0]["words"] == 4
    connectors = path[-2]["lessons"]
    assert len(connectors) == 4 and connectors[0]["state"] == "current"


def test_locked_lesson_cannot_start(repo, lessons):
    seed_unit(repo, 6)
    with pytest.raises(LessonError, match="locked"):
        lessons.start("education", 1, TODAY, allow_llm=False)
    with pytest.raises(LessonError):
        lessons.start("nope", 0, TODAY, allow_llm=False)


def test_words_without_known_topic_go_to_everyday(repo, lessons):
    add_word(repo, "erledigen", topic="")
    assert lessons.unit_words(next(u for u in UNITS if u.key == "everyday"))[0].german == "erledigen"


# ---- a full lesson --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_full_lesson_teaches_first_and_completes(repo, lessons):
    ids = seed_unit(repo, 6)  # reserve words: never notified yet
    state = lessons.start("education", 0, TODAY, allow_llm=False)
    run = repo.lesson_run(state["run_id"])
    kinds = [i["kind"] for i in run["queue"]]
    exercises = [i for i in run["queue"] if i["kind"] == "exercise"]
    assert 8 <= len(exercises) <= 12
    # teach before test: every word's intro comes before any exercise on it
    for vid in ids[:4]:
        positions = [n for n, i in enumerate(run["queue"]) if i["vocab_id"] == vid]
        assert run["queue"][positions[0]]["kind"] == "intro"
    assert kinds[0] == "intro"
    assert {"pairs"} & {i["type"] for i in exercises}

    answers = 0
    while state["item"] is not None:
        item = state["item"]
        state = await lessons.answer(state["run_id"], item["id"], right_answer(item), TODAY)
        answers += 1
        if item["kind"] == "exercise":
            assert state["result"]["correct"] is True
    summary = state["summary"]
    assert summary["status"] == "completed" and summary["perfect"] is True
    assert summary["accuracy"] == 1.0
    assert summary["xp"] == len(exercises) * XP_CORRECT + LESSON_BONUS_XP + PERFECT_BONUS_XP
    assert summary["daily_xp"] == summary["xp"]
    assert summary["streak"]["current"] == 1 and summary["streak"]["increased"] is True
    # learning evidence moved the words, and introduced words are no longer in the reserve
    for vid in ids[:4]:
        assert repo.progress(vid).stage >= 2 and repo.vocab(vid).status == "delivered"
    assert repo.vocab(ids[4]).status == "reserve"
    edu = next(u for u in lessons.path() if u["key"] == "education")
    assert [lesson["state"] for lesson in edu["lessons"]] == ["completed", "current"]


@pytest.mark.asyncio
async def test_mistake_comes_back_and_hearts(repo, lessons):
    seed_unit(repo, 4, delivered=True)
    for vid in range(1, 5):
        repo.set_understood(vid)
    repo.update_setting("hearts_enabled", True)
    state = lessons.start("education", 0, TODAY, allow_llm=False)
    assert state["hearts"] == 5
    first = state["item"]
    total_before = state["progress"]["total"]
    state = await lessons.answer(state["run_id"], first["id"], wrong_answer(first), TODAY)
    assert state["result"]["correct"] is False and state["hearts"] == 4
    assert state["result"]["expected"]
    assert state["progress"]["total"] == total_before + 1  # the retry was appended
    run = repo.lesson_run(state["run_id"])
    retry = run["queue"][-1]
    assert retry["vocab_id"] == first["vocab_id"]
    assert repo.exercise(retry["id"])["payload"]["retry"] is True
    # four more wrong answers: out of hearts -> failed, evidence kept
    for _ in range(4):
        item = state["item"]
        state = await lessons.answer(state["run_id"], item["id"], wrong_answer(item), TODAY)
    assert state["status"] == "failed" and state["summary"]["status"] == "failed"
    assert state["summary"]["perfect"] is False
    assert repo.db.scalar("SELECT COUNT(*) FROM exercise_results") == 5


@pytest.mark.asyncio
async def test_hearts_off_by_default(repo, lessons):
    seed_unit(repo, 4, delivered=True)
    state = lessons.start("education", 0, TODAY, allow_llm=False)
    assert state["hearts"] is None


@pytest.mark.asyncio
async def test_double_answer_is_rejected(repo, lessons):
    seed_unit(repo, 4)
    state = lessons.start("education", 0, TODAY, allow_llm=False)
    item = state["item"]
    await lessons.answer(state["run_id"], item["id"], right_answer(item), TODAY)
    with pytest.raises(LessonConflict):
        await lessons.answer(state["run_id"], item["id"], right_answer(item), TODAY)


@pytest.mark.asyncio
async def test_malformed_answer_keeps_item(repo, lessons):
    seed_unit(repo, 4, delivered=True)
    for vid in range(1, 5):
        repo.set_understood(vid)
    state = lessons.start("education", 0, TODAY, allow_llm=False)
    with pytest.raises(LessonError):
        await lessons.answer(state["run_id"], state["item"]["id"], {"bogus": 1}, TODAY)
    assert lessons.state(state["run_id"])["item"]["id"] == state["item"]["id"]


@pytest.mark.asyncio
async def test_connector_and_grammar_lessons(repo, lessons):
    state = lessons.start("connectors", 0, TODAY, allow_llm=False)
    assert state["item"]["type"] == "intro_connector"
    while state["item"] is not None:
        state = await lessons.answer(state["run_id"], state["item"]["id"],
                                     right_answer(state["item"]), TODAY)
    assert state["summary"]["status"] == "completed"
    path = lessons.path()
    assert path[-2]["lessons"][0]["state"] == "completed"
    assert path[-2]["lessons"][1]["state"] == "current"
    g = lessons.start("grammar", 0, TODAY, allow_llm=False)
    assert g["item"]["type"] == "intro_grammar" and g["item"]["grammar"]["explanation"]


@pytest.mark.asyncio
async def test_sentence_needs_ai_and_is_skipped_without_it(repo, engine):
    ids = seed_unit(repo, 4, delivered=True)
    for vid in ids:
        repo.save_progress(vid, stage=3, stage_streak=0, correct_delta=0, incorrect_delta=0,
                           fsrs_card_json=Card().to_json(), due=datetime.now(UTC) + timedelta(days=3))
        repo.set_understood(vid)

    class NoAI:
        async def grade_sentence(self, *a, **k):
            from deutsch_lehrer.llm.budget import BudgetExhausted
            raise BudgetExhausted("none left")

    service = LessonService(repo, engine, NoAI(), random.Random(1))
    assert all(i["type"] != "sentence" for i in repo.lesson_run(
        service.start("education", 0, TODAY, allow_llm=False)["run_id"])["queue"])
    state = service.start("education", 0, TODAY, allow_llm=True)
    run = repo.lesson_run(state["run_id"])
    assert run["queue"][-1]["type"] == "sentence"
    while state["item"]["type"] != "sentence":
        state = await service.answer(state["run_id"], state["item"]["id"],
                                     right_answer(state["item"]), TODAY)
    state = await service.answer(state["run_id"], state["item"]["id"],
                                 {"text": "Die Entscheidung fällt schwer."}, TODAY)
    assert state["result"]["skipped"] is True and "Tageslimit" in state["result"]["message"]
    assert state["summary"]["status"] == "completed"


# ---- bot <-> app sharing ----------------------------------------------------------------------

def test_bot_exercise_xp_counts_in_app_profile(repo, engine):
    vid = seed_unit(repo, 1, delivered=True)[0]
    repo.set_understood(vid)
    ex = engine.build_for_word(repo.vocab(vid), repo.progress(vid), allow_llm=False,
                               preferred="mc_meaning")
    engine.grade_choice(ex.exercise_id, repo.exercise(ex.exercise_id)["payload"]["answer"], TODAY)
    data = profile(repo, TODAY, ai_remaining=3)
    assert data["xp"]["today"] == XP_CORRECT and data["streak"]["current"] == 1
    assert data["week"][-1] == {"date": TODAY.isoformat(), "xp": XP_CORRECT, "exercises": 1}


def test_flashcard_rating_feeds_shared_fsrs_and_undo(repo, engine):
    vid = seed_unit(repo, 1, delivered=True)[0]
    reviews = ReviewService(repo, engine)
    assert reviews.queue()["cards"][0]["id"] == vid
    before = repo.snapshot_progress(vid)
    out = reviews.rate(vid, "good", TODAY)
    after = repo.progress(vid)
    assert after.fsrs_card_json and after.due is not None  # the bot's /review sees this card
    assert repo.xp_on(TODAY) == 2
    assert reviews.undo(out["undo_token"]) == vid
    restored = repo.snapshot_progress(vid)
    assert {k: restored[k] for k in ("stage", "fsrs_card_json", "due", "correct")} == \
        {k: before[k] for k in ("stage", "fsrs_card_json", "due", "correct")}
    assert repo.xp_on(TODAY) == 0
    assert repo.db.scalar("SELECT COUNT(*) FROM exercise_results") == 0
    assert reviews.undo(out["undo_token"]) is None  # only once


def test_undo_window_expires(repo, engine):
    vid = seed_unit(repo, 1, delivered=True)[0]
    out = ReviewService(repo, engine).rate(vid, "again", TODAY)
    later = datetime.now(UTC) + timedelta(seconds=30)
    assert engine.undo_flashcard(out["undo_token"], now=later) is None
    assert repo.progress(vid).fsrs_card_json


def test_bot_review_rating_and_app_queue_agree(repo, engine):
    vid = seed_unit(repo, 1, delivered=True)[0]
    engine.rate_flashcard(vid, "again", TODAY)  # bot path
    repo.mark_due_now(vid)
    assert ReviewService(repo, engine).queue()["due_count"] == 1


def test_settings_are_shared_and_validated(repo):
    repo.update_setting("daily_xp_goal", 50)
    repo.update_setting("animations", False)
    assert Repo(repo.db, UserSettings()).settings().daily_xp_goal == 50
    with pytest.raises(ValueError):
        repo.update_setting("daily_xp_goal", 5)


# ---- streaks -------------------------------------------------------------------------------

def _study(repo: Repo, *days: date) -> None:
    for d in days:
        repo.db.conn.execute(
            "INSERT INTO study_days(local_date, events) VALUES (?, 1) "
            "ON CONFLICT(local_date) DO UPDATE SET events=events+1", (d.isoformat(),))


def test_streak_freeze_bridges_one_day_per_week(repo):
    d = date(2026, 12, 16)  # Wednesday
    _study(repo, d - timedelta(days=3), d - timedelta(days=2), d)  # Sun, Mon, (Tue missed), Wed
    info = repo.streak_info(d)
    assert info["current"] == 3 and info["frozen_days"] == ["2026-12-15"]
    assert info["freeze_available"] is False


def test_second_missed_day_in_same_week_breaks_streak(repo):
    d = date(2026, 12, 18)  # Friday
    _study(repo, date(2026, 12, 14), date(2026, 12, 16), d)  # Mon, Wed, Fri; Tue + Thu missed
    assert repo.streak_info(d)["current"] == 2


def test_two_missed_days_in_a_row_break_streak(repo):
    d = date(2026, 12, 18)
    _study(repo, date(2026, 12, 14), d)
    assert repo.streak_info(d)["current"] == 1


def test_streak_not_lost_before_studying_today(repo):
    _study(repo, TODAY - timedelta(days=2), TODAY - timedelta(days=1))
    info = repo.streak_info(TODAY)
    assert info["current"] == 2 and info["studied_today"] is False


def test_best_streak_record(repo):
    _study(repo, TODAY - timedelta(days=1))
    assert repo.record_best_streak(TODAY - timedelta(days=1)) == (1, False)  # first ever
    _study(repo, TODAY)
    assert repo.record_best_streak(TODAY) == (2, True)
    assert repo.record_best_streak(TODAY) == (2, False)


@pytest.mark.parametrize(("utc", "expected"), [
    ("2026-12-20T22:59:00+00:00", "2026-12-20"),  # 23:59 Berlin (CET)
    ("2026-12-20T23:01:00+00:00", "2026-12-21"),  # 00:01 Berlin
    ("2026-03-28T22:30:00+00:00", "2026-03-28"),  # 23:30 CET, the night clocks go forward
    ("2026-03-28T23:30:00+00:00", "2026-03-29"),  # 00:30 CET on the DST day
    ("2026-10-24T22:30:00+00:00", "2026-10-25"),  # 00:30 CEST on the day clocks go back
    ("2026-10-25T22:30:00+00:00", "2026-10-25"),  # 23:30 CET, same local day
])
def test_local_day_across_midnight_and_dst(utc, expected):
    settings = UserSettings(timezone="Europe/Berlin")
    assert local_today(datetime.fromisoformat(utc), settings).isoformat() == expected


def test_streak_counts_berlin_days_across_dst(repo):
    settings = UserSettings()
    berlin = ZoneInfo("Europe/Berlin")
    # studied 23:30 local on Oct 24 (CEST), 23:30 local on Oct 25 (CET, after the switch)
    for local in (datetime(2026, 10, 24, 23, 30, tzinfo=berlin),
                  datetime(2026, 10, 25, 23, 30, tzinfo=berlin)):
        _study(repo, local_today(local.astimezone(UTC), settings))
    assert repo.streak_info(date(2026, 10, 25))["current"] == 2


# ---- concurrency --------------------------------------------------------------------------

def test_concurrent_bot_and_api_writes(tmp_path):
    path = tmp_path / "shared.sqlite3"
    first = Database(path, tmp_path / "b")
    first.migrate()
    bot_db, api_db = first, Database(path, tmp_path / "b")  # two processes' connections
    bot_repo, api_repo = Repo(bot_db), Repo(api_db)
    errors: list[Exception] = []

    def writer(repo: Repo, prefix: str) -> None:
        try:
            for i in range(60):
                repo.record_result(exercise_id=f"{prefix}-{i}", vocab_id=None,
                                   exercise_type="grammar", stage=2, topic="t", answer="a",
                                   correct=True, score=1.0, rating="good", local_date=TODAY,
                                   xp=1)
                repo.set_state(f"{prefix}-last", str(i))
        except Exception as exc:  # noqa: BLE001 - any error must fail the test
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(bot_repo, "bot")),
               threading.Thread(target=writer, args=(api_repo, "api")),
               threading.Thread(target=writer, args=(api_repo, "api2"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert bot_repo.xp_on(TODAY) == 180
    assert int(api_db.scalar("SELECT events FROM study_days")) == 180
    assert api_db.scalar("PRAGMA journal_mode") == "wal"
    first.close()
    api_db.close()
