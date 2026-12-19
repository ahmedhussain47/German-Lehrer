"""Teach-before-test progression, FSRS scheduling, exercises and the AI tutor loop."""

from __future__ import annotations

import random
from datetime import date

import pytest
from fsrs import Scheduler

from deutsch_lehrer.learning.engine import LearningEngine, find_form_in_sentence
from deutsch_lehrer.llm.openrouter import OpenRouterClient
from deutsch_lehrer.storage.db import utcnow
from deutsch_lehrer.tutor.agent import MAX_STEPS, TutorAgent, validate_action
from tests.conftest import FakeOpenAI, add_word, no_sleep

TODAY = date(2027, 1, 11)


@pytest.fixture
def engine(repo):
    return LearningEngine(repo, Scheduler(enable_fuzzing=False), random.Random(1))


def _seed(repo, n=5):
    words = ["bewältigen", "erörtern", "beanspruchen", "veranlassen", "befürworten", "hinterfragen"]
    return [add_word(repo, w, meaning=f"meaning {w}") for w in words[:n]]


def _answer_right(engine, ex):
    payload = engine.repo.exercise(ex.exercise_id)["payload"]
    if ex.typed:
        return engine.grade_typed(ex.exercise_id, payload["expected"], TODAY)
    return engine.grade_choice(ex.exercise_id, payload["answer"], TODAY)


def test_never_tests_untaught_words(repo, engine):
    add_word(repo, "bewältigen", delivered=False)
    assert engine.next_exercise() is None  # in reserve = not taught yet


def test_progression_needs_evidence_not_exposure(repo, engine):
    vid = _seed(repo)[0]
    for _ in range(10):
        repo.record_exposure(vid, "notification")
    assert repo.progress(vid).stage == 0  # seeing is not learning

    vocab = repo.vocab(vid)
    stages = []
    for _ in range(20):
        progress = repo.progress(vid)
        if progress.stage >= 3:
            break
        ex = engine.build_for_word(vocab, progress, allow_llm=False)
        assert ex.type in {"mc_meaning", "mc_reverse", "cloze", "article", "matching"}
        grade = _answer_right(engine, ex)
        stages.append(grade.stage_after)
    assert repo.progress(vid).stage == 3  # A -> B -> C -> D only through correct answers
    assert stages == sorted(stages)
    ex = engine.build_for_word(vocab, repo.progress(vid), allow_llm=False)
    assert ex.type == "recall" and ex.options == []  # stage D: no options


def test_easy_exercises_cannot_promote_advanced_words(repo, engine):
    vid = _seed(repo)[0]
    repo.save_progress(vid, stage=3, stage_streak=0, correct_delta=0, incorrect_delta=0,
                       fsrs_card_json=None or "", due=utcnow())
    ex = engine.build_for_word(repo.vocab(vid), repo.progress(vid), allow_llm=False,
                               preferred="mc_meaning")
    _answer_right(engine, ex)
    _answer_right(engine, engine.build_for_word(repo.vocab(vid), repo.progress(vid),
                                                allow_llm=False, preferred="mc_meaning"))
    assert repo.progress(vid).stage == 3


def test_wrong_answer_demotes_and_schedules_review_soon(repo, engine):
    vid = _seed(repo)[0]
    repo.save_progress(vid, stage=3, stage_streak=1, correct_delta=0, incorrect_delta=0,
                       fsrs_card_json="", due=utcnow())
    ex = engine.build_for_word(repo.vocab(vid), repo.progress(vid), allow_llm=False)
    grade = engine.grade_typed(ex.exercise_id, "völlig falsch", TODAY)
    assert not grade.correct and grade.stage_after == 2
    p = repo.progress(vid)
    assert p.due is not None and (p.due - utcnow()).total_seconds() < 3600  # FSRS: Again
    assert p.incorrect == 1


def test_fsrs_good_answer_schedules_later_and_duplicate_answers_are_ignored(repo, engine):
    vid = _seed(repo)[0]
    ex = engine.build_for_word(repo.vocab(vid), repo.progress(vid), allow_llm=False)
    first = _answer_right(engine, ex)
    again = _answer_right(engine, ex)  # same button pressed twice
    assert first.correct and again.duplicate
    assert repo.db.scalar("SELECT COUNT(*) FROM exercise_results") == 1
    assert repo.progress(vid).correct == 1
    assert repo.progress(vid).due > utcnow()


def test_typed_recall_tolerates_small_typos_and_checks_article(repo, engine):
    vid = add_word(repo, "Herausforderung", category="noun", article="die",
                   meaning="challenge", example="Das ist eine große Herausforderung.")
    repo.save_progress(vid, stage=3, stage_streak=0, correct_delta=0, incorrect_delta=0,
                       fsrs_card_json="", due=utcnow())
    v = repo.vocab(vid)
    ex = engine.build_for_word(v, repo.progress(vid), allow_llm=False)
    assert engine.grade_typed(ex.exercise_id, "die Herausforderng", TODAY).rating == "hard"
    ex = engine.build_for_word(v, repo.progress(vid), allow_llm=False)
    wrong_article = engine.grade_typed(ex.exercise_id, "der Herausforderung", TODAY)
    assert not wrong_article.correct and "Artikel" in wrong_article.feedback
    assert repo.progress(vid).stage == 2  # wrong answer at stage D -> back to guided practice
    ex = engine.build_for_word(v, repo.progress(vid), allow_llm=False, preferred="recall")
    assert engine.grade_typed(ex.exercise_id, "Herausforderung", TODAY).rating == "good"


def test_cloze_finds_inflected_form():
    assert find_form_in_sentence("berücksichtigen",
                                 "Wir haben alle Wünsche berücksichtigt.") == "berücksichtigt"
    assert find_form_in_sentence("an", "Ich denke an dich.") is None


def test_connector_and_grammar_exercises_need_no_llm(repo, engine):
    ex = engine.connector_exercise()
    assert "_____" in ex.prompt and len(ex.options) == 4
    payload = repo.exercise(ex.exercise_id)["payload"]
    grade = engine.grade_choice(ex.exercise_id, payload["answer"], TODAY)
    assert grade.correct and grade.vocab_id is None
    g = engine.grammar_exercise("relativ", 1)
    assert engine.grade_choice(g.exercise_id, 1, TODAY).correct


def test_flashcard_rating_updates_fsrs(repo, engine):
    vid = _seed(repo)[0]
    engine.rate_flashcard(vid, "again", TODAY)
    soon = repo.progress(vid).due
    engine.rate_flashcard(vid, "easy", TODAY)
    assert repo.progress(vid).due > soon
    assert repo.progress(vid).stage == 1  # self-rating alone never unlocks recall


def test_streak_and_stats(repo, engine):
    vid = _seed(repo)[0]
    ex = engine.build_for_word(repo.vocab(vid), repo.progress(vid), allow_llm=False)
    _answer_right(engine, ex)
    stats = repo.stats(TODAY)
    assert stats["streak"] == 1 and stats["practised"] == 1 and stats["encountered"] == 5


# ---- tutor --------------------------------------------------------------------------------


def _action(**kw):
    base = {"action": "reply", "message": "", "tool": None, "arguments": {}, "mistakes": []}
    base.update(kw)
    return base


def test_action_validation_rejects_unknown_tools_and_bad_args():
    for bad in (
        _action(action="tool", tool="run_sql", arguments={"query": "DROP TABLE x"}),
        _action(action="tool", tool="search_vocabulary", arguments={}),
        _action(action="tool", tool="create_exercise", arguments={"kind": "shell"}),
        _action(action="tool", tool="create_exercise", arguments={"kind": "grammar",
                                                                  "grammar_topic": "nope"}),
        _action(action="reply", message="  "),
        ["not", "an", "object"],
    ):
        with pytest.raises((ValueError, TypeError)):
            validate_action(bad)
    ok = validate_action(_action(message="Hallo!", mistakes=[{"category": "case",
                                                              "description": "dative after mit",
                                                              "example": None}]))
    assert ok.mistakes[0].category == "case"


def _tutor(app_settings, budget, repo, engine, responses):
    fake = FakeOpenAI(responses)
    llm = OpenRouterClient(app_settings, budget, client=fake, sleep=no_sleep)
    return TutorAgent(repo, engine, llm), fake


@pytest.mark.asyncio
async def test_tutor_reply_costs_one_request_and_records_mistakes(app_settings, budget, repo,
                                                                 engine):
    agent, fake = _tutor(app_settings, budget, repo, engine, [_action(
        message="Richtig: **Ich habe mit dem Kollegen gesprochen.**",
        mistakes=[{"category": "case", "description": "mit + Dativ", "example": "mit den"}],
    )])
    reply = await agent.handle("Ich habe mit den Kollegen gesprochen", TODAY)
    assert reply.requests == 1 and len(fake.calls) == 1
    assert "Kollegen" in reply.text
    assert repo.top_mistakes()[0]["description"] == "mit + Dativ"
    system = fake.calls[0]["messages"][0]["content"]
    assert "LEARNER PROFILE" in system and "words taught" in system
    assert repo.recent_tutor_messages()[-1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_tutor_loop_is_bounded(app_settings, budget, repo, engine):
    looping = _action(action="tool", tool="get_progress")
    agent, fake = _tutor(app_settings, budget, repo, engine, [looping] * 10)
    reply = await agent.handle("Wie gut bin ich?", TODAY)
    assert reply.steps == MAX_STEPS and len(fake.calls) == MAX_STEPS
    assert reply.text  # polite fallback
    assert "TOOL RESULT (get_progress)" in fake.calls[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_tutor_create_exercise_is_terminal_and_deterministic(app_settings, budget, repo,
                                                                   engine):
    _seed(repo)
    agent, fake = _tutor(app_settings, budget, repo, engine, [_action(
        action="tool", tool="create_exercise", message="Los geht's!",
        arguments={"kind": "grammar", "grammar_topic": "passiv"},
    )])
    reply = await agent.handle("Gib mir eine Passiv-Übung", TODAY)
    assert reply.exercise is not None and "Passiv" in reply.exercise.prompt
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_invalid_tutor_output_is_discarded_then_next_model(app_settings, budget, repo,
                                                                 engine):
    agent, _fake = _tutor(app_settings, budget, repo, engine, [
        _action(action="tool", tool="delete_everything"),
        _action(action="tool", tool="delete_everything"),
        _action(message="Hallo!"),
    ])
    reply = await agent.handle("Hallo", TODAY)
    assert reply.text == "Hallo!" and reply.model == "fallback/one:free"
