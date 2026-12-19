"""Learning path, lessons, flashcard reviews and profile stats for the Mini App.

Built entirely on the shared ``LearningEngine`` and ``Repo``: every answer here is the
same learning evidence (stages, FSRS, XP, streak) the Telegram bot records, and the
reverse. Deterministic exercises never call an LLM; only free sentence writing does,
and only while the budget allows it.
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from deutsch_lehrer.learning.content import CONNECTORS, GRAMMAR, GRAMMAR_BY_KEY
from deutsch_lehrer.learning.engine import Grade, LearningEngine
from deutsch_lehrer.llm.budget import BudgetExhausted
from deutsch_lehrer.llm.openrouter import LLMError
from deutsch_lehrer.storage.db import iso, utcnow
from deutsch_lehrer.storage.repo import MASTERED_STAGE, STAGE_NAMES, TOPICS, Repo, Vocab

logger = logging.getLogger(__name__)

WORDS_PER_LESSON = 4
CONNECTORS_PER_LESSON = 5
MIN_EXERCISES = 8
MAX_EXERCISES = 12
MAX_RETRIES = 4
HEARTS = 5
LESSON_BONUS_XP = 10
PERFECT_BONUS_XP = 5
LESSON_DONE_STAGE = 2  # every word through guided practice
GROUP_LESSON_PASS = 0.7  # connectors / grammar: accuracy of a finished run

CHOICE_TYPES = {"mc_meaning", "mc_reverse", "cloze", "article", "listen_choice", "connector",
                "grammar", "matching"}
TYPED_TYPES = {"recall", "listen_type"}

PROMPTS = {
    "mc_meaning": "Was bedeutet das?",
    "mc_reverse": "Wie heißt das auf Deutsch?",
    "cloze": "Welches Wort passt in die Lücke?",
    "article": "Welcher Artikel passt?",
    "connector": "Welcher Konnektor passt?",
    "recall": "Schreib das deutsche Wort.",
    "sentence": "Schreib einen eigenen Satz mit diesem Wort.",
}

# Practice types per stage: first round at the word's level, second round a stretch.
ROUND_ONE = {0: ("mc_reverse", "listen_choice"), 1: ("mc_reverse", "listen_choice"),
             2: ("cloze", "article", "wordbank", "listen_choice"),
             3: ("recall", "listen_type", "wordbank"), 4: ("recall", "listen_type", "cloze"),
             5: ("listen_type", "recall", "wordbank")}
ROUND_TWO = {0: ("cloze", "article", "wordbank"), 1: ("cloze", "article", "wordbank"),
             2: ("recall", "listen_type", "wordbank"), 3: ("cloze", "wordbank", "article"),
             4: ("wordbank", "cloze", "listen_choice"), 5: ("cloze", "wordbank", "article")}


class LessonError(ValueError):
    """Unknown unit/lesson, stale item or malformed answer (HTTP 4xx)."""


class LessonConflict(LessonError):
    """The answered item is not the current one (double tap, second tab)."""


@dataclass(frozen=True)
class Unit:
    key: str
    title: str
    subtitle: str
    icon: str
    kind: str  # vocab | connectors | grammar
    topics: tuple[str, ...] = ()
    unknown_topics: bool = False


UNITS: tuple[Unit, ...] = (
    Unit("tech", "Technik & KI", TOPICS[0], "🤖", "vocab", (TOPICS[0],)),
    Unit("work", "Beruf & Bewerbung", TOPICS[1], "💼", "vocab", (TOPICS[1],)),
    Unit("business", "Kommunikation im Job", TOPICS[2], "🏢", "vocab", (TOPICS[2],)),
    Unit("health", "Gesundheit", TOPICS[3], "🩺", "vocab", (TOPICS[3],)),
    Unit("environment", "Umwelt", TOPICS[4], "🌱", "vocab", (TOPICS[4],)),
    Unit("education", "Bildung", TOPICS[5], "🎓", "vocab", (TOPICS[5],)),
    Unit("politics", "Politik & Wirtschaft", TOPICS[6], "🏛", "vocab", (TOPICS[6],)),
    Unit("everyday", "Wohnen & Alltag", TOPICS[7], "🏠", "vocab", (TOPICS[7],),
         unknown_topics=True),
    Unit("connectors", "Konnektoren", "obwohl, trotzdem, sodass …", "🔗", "connectors"),
    Unit("grammar", "Grammatik", "B2-Strukturen", "📝", "grammar"),
)
UNITS_BY_KEY = {u.key: u for u in UNITS}


def vocab_view(v: Vocab) -> dict[str, Any]:
    return {
        "id": v.id, "german": v.german, "headword": v.headword, "article": v.article,
        "plural": v.plural, "meaning": v.meaning, "category": v.category, "topic": v.topic,
        "example": v.example, "translation": v.translation, "grammar": v.grammar,
        "prepositions": v.prepositions, "cases": v.cases, "collocation": v.collocation,
        "level": v.cefr_level,
    }


class LessonService:
    def __init__(self, repo: Repo, engine: LearningEngine, services: Any | None = None,
                 rng: random.Random | None = None) -> None:
        self.repo = repo
        self.engine = engine
        self.services = services  # TutorServices (sentence correction); None = no AI
        self.rng = rng or random.Random()

    # ---- path ---------------------------------------------------------------------------
    def unit_words(self, unit: Unit) -> list[Vocab]:
        words = self.repo.vocab_in_topics(unit.topics)
        if unit.unknown_topics:
            words += self.repo.vocab_in_topics(None)
            words.sort(key=lambda v: v.id)
        return words

    def lesson_count(self, unit: Unit, words: list[Vocab] | None = None) -> int:
        if unit.kind == "connectors":
            return -(-len(CONNECTORS) // CONNECTORS_PER_LESSON)
        if unit.kind == "grammar":
            return len(GRAMMAR)
        words = self.unit_words(unit) if words is None else words
        return -(-len(words) // WORDS_PER_LESSON)

    def lesson_words(self, unit: Unit, index: int) -> list[Vocab]:
        words = self.unit_words(unit)
        return words[index * WORDS_PER_LESSON:(index + 1) * WORDS_PER_LESSON]

    def path(self) -> list[dict[str, Any]]:
        finished = self.repo.completed_lessons()
        units = []
        current_found = False
        for unit in UNITS:
            lessons = []
            if unit.kind == "vocab":
                words = self.unit_words(unit)
                stages = self.repo.stages_for([w.id for w in words])
                for i in range(self.lesson_count(unit, words)):
                    chunk = words[i * WORDS_PER_LESSON:(i + 1) * WORDS_PER_LESSON]
                    values = [stages[w.id] for w in chunk]
                    lessons.append({
                        "index": i,
                        "title": ", ".join(w.german for w in chunk[:2]) + (
                            " …" if len(chunk) > 2 else ""),
                        "words": len(chunk),
                        "done": all(s >= LESSON_DONE_STAGE for s in values),
                        "strength": round(sum(min(s, MASTERED_STAGE) for s in values)
                                          / (MASTERED_STAGE * len(values)), 2),
                    })
            else:
                titles = (
                    [", ".join(c.word.split(" ... ")[0] for c in
                               CONNECTORS[i * CONNECTORS_PER_LESSON:(i + 1) * CONNECTORS_PER_LESSON][:3])
                     + " …" for i in range(self.lesson_count(unit))]
                    if unit.kind == "connectors" else [g.title for g in GRAMMAR]
                )
                for i, title in enumerate(titles):
                    best = finished.get((unit.key, i), 0.0)
                    lessons.append({"index": i, "title": title,
                                    "words": CONNECTORS_PER_LESSON if unit.kind == "connectors"
                                    else len(GRAMMAR[i].quiz),
                                    "done": best >= GROUP_LESSON_PASS,
                                    "strength": round(best, 2)})
            # Sequential inside a unit: the first unfinished lesson is open, later ones locked.
            open_index = next((lesson["index"] for lesson in lessons if not lesson["done"]), None)
            for lesson in lessons:
                if lesson["done"]:
                    lesson["state"] = "completed"
                elif lesson["index"] == open_index:
                    lesson["state"] = "current"
                else:
                    lesson["state"] = "locked"
            is_current = not current_found and open_index is not None
            current_found = current_found or is_current
            units.append({
                "key": unit.key, "title": unit.title, "subtitle": unit.subtitle,
                "icon": unit.icon, "kind": unit.kind, "lessons": lessons,
                "completed": sum(1 for lesson in lessons if lesson["done"]),
                "current": is_current,
            })
        return units

    # ---- lesson start ------------------------------------------------------------------
    def start(self, unit_key: str, lesson_index: int, today: date, *,
              allow_llm: bool) -> dict[str, Any]:
        unit = UNITS_BY_KEY.get(unit_key)
        if unit is None:
            msg = f"unknown unit {unit_key!r}"
            raise LessonError(msg)
        count = self.lesson_count(unit)
        if not 0 <= lesson_index < count:
            msg = "this lesson does not exist (yet)"
            raise LessonError(msg)
        lessons = next(u for u in self.path() if u["key"] == unit_key)["lessons"]
        if lessons[lesson_index]["state"] == "locked":
            msg = "this lesson is still locked"
            raise LessonError(msg)
        if unit.kind == "vocab":
            words = self.lesson_words(unit, lesson_index)
            queue = self._plan_vocab(words, allow_llm=allow_llm)
            word_ids = [w.id for w in words]
        elif unit.kind == "connectors":
            queue = self._plan_connectors(lesson_index)
            word_ids = []
        else:
            queue = self._plan_grammar(lesson_index)
            word_ids = []
        settings = self.repo.settings()
        run_id = uuid.uuid4().hex[:12]
        self.repo.create_lesson_run(run_id, unit_key, lesson_index, queue, word_ids,
                                    HEARTS if settings.hearts_enabled else None, today)
        return self.state(run_id)

    def _item_ex(self, exercise_id: str, ex_type: str, vocab_id: int | None,
                 ref: Any = None) -> dict[str, Any]:
        return {"id": exercise_id, "kind": "exercise", "type": ex_type, "vocab_id": vocab_id,
                "ref": ref}

    def _build(self, types: tuple[str, ...] | list[str], vocab: Vocab, words: list[Vocab],
               avoid: set[str] = frozenset(), extra: dict[str, Any] | None = None
               ) -> dict[str, Any] | None:
        ordered = [t for t in types if t not in avoid] + [t for t in types if t in avoid]
        for ex_type in ordered:
            ex = self.engine.build_type(ex_type, vocab, partners=words, extra=extra)
            if ex is not None:
                return self._item_ex(ex.exercise_id, ex.type, vocab.id)
        return None

    def _plan_vocab(self, words: list[Vocab], *, allow_llm: bool) -> list[dict[str, Any]]:
        if not words:
            msg = "this lesson has no words yet"
            raise LessonError(msg)
        progress = {w.id: self.repo.progress(w.id) for w in words}
        intro_part: list[dict[str, Any]] = []
        used: dict[int, set[str]] = {w.id: set() for w in words}
        for w in words:
            if not progress[w.id].understood and progress[w.id].stage == 0:
                intro_part.append({"id": f"i{uuid.uuid4().hex[:9]}", "kind": "intro",
                                   "type": "intro", "vocab_id": w.id, "ref": None})
                item = self._build(("mc_meaning",), w, words)
                if item:
                    used[w.id].add(item["type"])
                    intro_part.append(item)

        def stage_of(w: Vocab) -> int:
            return max(1, min(progress[w.id].stage, MASTERED_STAGE))

        practice: list[dict[str, Any]] = []
        for w in words:
            item = self._build(ROUND_ONE[stage_of(w)], w, words, used[w.id])
            if item:
                used[w.id].add(item["type"])
                practice.append(item)
        pairs = self._build(("pairs",), words[0], words)
        if pairs:
            practice.append(pairs)

        def count() -> int:
            return sum(1 for i in intro_part + practice if i["kind"] == "exercise")

        rounds = 0
        while count() < MIN_EXERCISES and rounds < 3:
            for w in words:
                if count() >= MIN_EXERCISES:
                    break
                pool = ROUND_TWO[stage_of(w)] if rounds == 0 else (
                    ROUND_ONE[stage_of(w)] + ROUND_TWO[stage_of(w)])
                item = self._build(pool, w, words, used[w.id])
                if item:
                    used[w.id].add(item["type"])
                    practice.append(item)
            rounds += 1
        self.rng.shuffle(practice)
        # avoid the same word twice in a row where possible
        for i in range(1, len(practice)):
            if practice[i]["vocab_id"] == practice[i - 1]["vocab_id"]:
                for j in range(i + 1, len(practice)):
                    if practice[j]["vocab_id"] != practice[i - 1]["vocab_id"]:
                        practice[i], practice[j] = practice[j], practice[i]
                        break
        queue = intro_part + practice
        exercises = [i for i in queue if i["kind"] == "exercise"]
        while len(exercises) > MAX_EXERCISES:
            drop = practice.pop()
            queue.remove(drop)
            exercises.remove(drop)
        if allow_llm and self.services is not None:
            ready = [w for w in words if progress[w.id].stage >= 3]
            if ready:
                w = max(ready, key=lambda v: progress[v.id].stage)
                ex = self.engine.build_type("sentence", w)
                if ex is not None:
                    queue.append(self._item_ex(ex.exercise_id, "sentence", w.id))
        return queue

    def _plan_connectors(self, index: int) -> list[dict[str, Any]]:
        chunk = list(range(index * CONNECTORS_PER_LESSON,
                           min(len(CONNECTORS), (index + 1) * CONNECTORS_PER_LESSON)))
        queue: list[dict[str, Any]] = []
        for i in chunk:
            queue.append({"id": f"i{uuid.uuid4().hex[:9]}", "kind": "intro", "type": "intro",
                          "vocab_id": None, "ref": {"connector": i}})
            ex = self.engine.connector_exercise(CONNECTORS[i])
            queue.append(self._item_ex(ex.exercise_id, "connector", None, {"connector": i}))
        extra = chunk[:]
        self.rng.shuffle(extra)
        for i in extra[:2]:
            ex = self.engine.connector_exercise(CONNECTORS[i])
            queue.append(self._item_ex(ex.exercise_id, "connector", None, {"connector": i}))
        return queue

    def _plan_grammar(self, index: int) -> list[dict[str, Any]]:
        topic = GRAMMAR[index]
        queue: list[dict[str, Any]] = [{"id": f"i{uuid.uuid4().hex[:9]}", "kind": "intro",
                                        "type": "intro", "vocab_id": None,
                                        "ref": {"grammar": topic.key}}]
        for j in range(len(topic.quiz)):
            ex = self.engine.grammar_exercise(topic.key, j)
            queue.append(self._item_ex(ex.exercise_id, "grammar", None,
                                       {"grammar": topic.key, "index": j}))
        return queue

    # ---- presentation --------------------------------------------------------------------
    def present(self, item: dict[str, Any]) -> dict[str, Any]:
        if item["kind"] == "intro":
            ref = item.get("ref") or {}
            if "connector" in ref:
                c = CONNECTORS[ref["connector"]]
                return {"id": item["id"], "kind": "intro", "type": "intro_connector",
                        "connector_index": ref["connector"],
                        "connector": {"word": c.word, "meaning": c.meaning, "kind": c.kind,
                                      "note": c.note, "example": c.example,
                                      "translation": c.translation},
                        "audio_text": c.word.replace(" ... ", " … ")}
            if "grammar" in ref:
                g = GRAMMAR_BY_KEY[ref["grammar"]]
                lang = self.repo.settings().explanation_language
                return {"id": item["id"], "kind": "intro", "type": "intro_grammar",
                        "grammar": {"title": g.title,
                                    "explanation": g.explanation_en if lang == "en"
                                    else g.explanation_de}}
            v = self.repo.vocab(item["vocab_id"])
            assert v is not None
            return {"id": item["id"], "kind": "intro", "type": "intro", "vocab": vocab_view(v),
                    "audio_text": v.headword}
        ex = self.repo.exercise(item["id"])
        assert ex is not None
        p = ex["payload"]
        ex_type = ex["exercise_type"]
        out: dict[str, Any] = {
            "id": item["id"], "kind": "exercise", "type": ex_type, "vocab_id": ex["vocab_id"],
            "prompt": p.get("prompt") if ex_type in {"listen_choice", "listen_type", "wordbank",
                                                     "pairs"} else PROMPTS.get(ex_type, ""),
            "word": p.get("word", ""), "hint": p.get("hint", ""),
            "audio_text": p.get("audio_text"), "retry": bool(p.get("retry")),
        }
        if ex_type == "grammar":
            out["prompt"] = (p.get("topic") or "Grammatik").replace("Grammatik: ", "")
        if ex_type in CHOICE_TYPES:
            out["options"] = p.get("options", [])
            out["check"] = {"answer": p.get("answer")}
        elif ex_type in TYPED_TYPES:
            out["check"] = {"accepted": p.get("accepted", []), "article": p.get("article")}
        elif ex_type == "wordbank":
            out["tiles"] = p["tiles"]
            out["check"] = {"target": p["target"]}
        elif ex_type == "pairs":
            out["left"], out["right"] = p["left"], p["right"]
            out["check"] = {"pairs": p["pairs"]}
        elif ex_type == "sentence":
            out["hint"] = p.get("hint", "")
        return out

    def state(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        done = len(run["log"])
        remaining = len(run["queue"])
        return {
            "run_id": run_id, "unit": run["unit_key"], "lesson": run["lesson_index"],
            "status": run["status"], "hearts": run["hearts"],
            "progress": {"done": done, "total": done + remaining},
            "item": self.present(run["queue"][0]) if run["queue"] and run["status"] == "active"
            else None,
        }

    def _run(self, run_id: str) -> dict[str, Any]:
        run = self.repo.lesson_run(run_id)
        if run is None:
            msg = "unknown lesson run"
            raise LessonError(msg)
        return run

    # ---- answering ---------------------------------------------------------------------
    async def answer(self, run_id: str, item_id: str, answer: dict[str, Any], today: date
                     ) -> dict[str, Any]:
        run = self._run(run_id)
        if run["status"] != "active":
            msg = "this lesson is already finished"
            raise LessonConflict(msg)
        queue: list[dict[str, Any]] = run["queue"]
        if not queue or queue[0]["id"] != item_id:
            msg = "this exercise is not the current one"
            raise LessonConflict(msg)
        item = queue[0]
        log: list[dict[str, Any]] = run["log"]
        result: dict[str, Any]
        answered, correct_n, retries, hearts = (run["answered"], run["correct"], run["retries"],
                                                run["hearts"])
        if item["kind"] == "intro":
            if item.get("vocab_id"):
                self._introduce(item["vocab_id"])
            result = {"kind": "intro"}
            log.append({"id": item_id, "kind": "intro", "vocab_id": item.get("vocab_id")})
        else:
            grade, extra = await self._grade(item, answer, today)
            if grade is None and extra.get("ai_unavailable"):
                # No evidence recorded: the sentence exercise is dropped from this lesson.
                self.repo.close_exercise(item_id, "cancelled")
                result = {"kind": "exercise", "skipped": True, **extra}
                log.append({"id": item_id, "kind": "skipped", "type": item["type"],
                            "vocab_id": item.get("vocab_id")})
            elif grade is None:
                msg = "invalid answer for this exercise"
                raise LessonError(msg)
            else:
                is_retry = bool(self.repo.exercise(item_id)["payload"].get("retry"))
                if not is_retry:
                    answered += 1
                    correct_n += int(grade.correct)
                result = self._grade_view(grade, item, extra)
                log.append({"id": item_id, "kind": "exercise", "type": item["type"],
                            "vocab_id": item.get("vocab_id"), "correct": grade.correct,
                            "retry": is_retry, "expected": grade.expected, "xp": grade.xp})
                if not grade.correct and not grade.duplicate:
                    if hearts is not None:
                        hearts = max(0, hearts - 1)
                    if retries < MAX_RETRIES and item["type"] != "sentence":
                        retry = self._retry_item(item, run["words"])
                        if retry is not None:
                            queue.append(retry)
                            retries += 1
        queue.pop(0)
        status = run["status"]
        if hearts == 0:
            status = "failed"
        elif not queue:
            status = "completed"
        self.repo.update_lesson_run(run_id, queue=queue, log=log, answered=answered,
                                    correct=correct_n, retries=retries, hearts=hearts,
                                    status=status,
                                    finished_at=iso(utcnow()) if status != "active" else None)
        response = self.state(run_id)
        response["result"] = result
        if status != "active":
            response["summary"] = self.finish(run_id, today)
        return response

    async def _grade(self, item: dict[str, Any], answer: dict[str, Any], today: date
                     ) -> tuple[Grade | None, dict[str, Any]]:
        eid = item["id"]
        ex_type = item["type"]
        try:
            if answer.get("skip") is True:
                return self.engine.skip(eid, today), {}
            if ex_type in CHOICE_TYPES:
                return self.engine.grade_choice(eid, int(answer["choice"]), today), {}
            if ex_type in TYPED_TYPES:
                return self.engine.grade_typed(eid, str(answer["text"])[:200], today), {}
            if ex_type == "wordbank":
                tiles = [str(t)[:60] for t in answer["tiles"]][:30]
                return self.engine.grade_tokens(eid, tiles, today), {}
            if ex_type == "pairs":
                attempts = [[str(a) for a in pair] for pair in answer["attempts"]][:40]
                return self.engine.grade_pairs(eid, attempts, today), {}
        except (KeyError, TypeError, ValueError) as exc:
            msg = "malformed answer"
            raise LessonError(msg) from exc
        if ex_type == "sentence":
            text = str(answer.get("text", "")).strip()[:400]
            if not text:
                msg = "empty sentence"
                raise LessonError(msg)
            vocab = self.repo.vocab(item["vocab_id"])
            if self.services is None or vocab is None:
                return None, {"ai_unavailable": True, "message": "KI ist nicht eingerichtet."}
            try:
                grade, ev, lines = await self.services.grade_sentence(eid, vocab, text, today)
            except BudgetExhausted:
                return None, {"ai_unavailable": True,
                              "message": "Das KI-Tageslimit ist erreicht. Morgen geht es weiter."}
            except LLMError as exc:
                logger.warning("Sentence correction failed: %s", exc)
                return None, {"ai_unavailable": True,
                              "message": "Die KI ist gerade nicht erreichbar."}
            return grade, {"corrected": ev.corrected, "better": ev.better_version,
                           "explanation": ev.explanation, "feedback_lines": lines}
        msg = f"unsupported exercise type {ex_type}"
        raise LessonError(msg)

    def _grade_view(self, grade: Grade, item: dict[str, Any], extra: dict[str, Any]
                    ) -> dict[str, Any]:
        ex = self.repo.exercise(item["id"])
        payload = ex["payload"] if ex else {}
        note = grade.feedback.replace("<b>", "").replace("</b>", "")
        return {
            "kind": "exercise", "correct": grade.correct, "rating": grade.rating,
            "expected": grade.expected, "explanation": payload.get("explanation") or note,
            "note": note, "xp": grade.xp,
            "stage_before": grade.stage_before, "stage_after": grade.stage_after,
            "stage_name": STAGE_NAMES.get(grade.stage_after, ""),
            "duplicate": grade.duplicate, **extra,
        }

    def _introduce(self, vocab_id: int) -> None:
        v = self.repo.vocab(vocab_id)
        if v is None:
            return
        if v.status == "reserve":
            self.repo.mark_delivered(vocab_id)  # never sent again as a notification
        else:
            self.repo.record_exposure(vocab_id, "app_introduction")
        self.repo.set_understood(vocab_id)

    def _retry_item(self, item: dict[str, Any], word_ids: list[int]) -> dict[str, Any] | None:
        """The mistake comes back later in the same lesson, as a fresh exercise."""
        ref = item.get("ref") or {}
        if "connector" in ref:
            ex = self.engine.connector_exercise(CONNECTORS[ref["connector"]], retry=True)
            return self._item_ex(ex.exercise_id, "connector", None, ref)
        if "grammar" in ref:
            ex = self.engine.grammar_exercise(ref["grammar"], ref["index"], retry=True)
            return self._item_ex(ex.exercise_id, "grammar", None, ref)
        vocab = self.repo.vocab(item["vocab_id"]) if item.get("vocab_id") else None
        if vocab is None:
            return None
        words = [w for w in (self.repo.vocab(i) for i in word_ids) if w is not None]
        return self._build((item["type"], "mc_meaning"), vocab, words, extra={"retry": True})

    # ---- summary -------------------------------------------------------------------------
    def finish(self, run_id: str, today: date) -> dict[str, Any]:
        run = self._run(run_id)
        log = run["log"]
        graded = [e for e in log if e["kind"] == "exercise"]
        first_try = [e for e in graded if not e.get("retry")]
        wrong = [e for e in first_try if not e["correct"]]
        perfect = run["status"] == "completed" and bool(first_try) and not wrong
        if run["status"] == "completed":
            self.repo.add_xp(today, LESSON_BONUS_XP, "lesson", run_id)
            if perfect:
                self.repo.add_xp(today, PERFECT_BONUS_XP, "perfect", run_id)
        xp = self.repo.xp_for_refs([e["id"] for e in graded] + [run_id])
        self.repo.update_lesson_run(run_id, xp=xp)
        word_ids = list(dict.fromkeys(e["vocab_id"] for e in log if e.get("vocab_id")))
        stages = self.repo.stages_for(word_ids)
        words = []
        for vid in word_ids:
            v = self.repo.vocab(vid)
            if v:
                words.append({"id": vid, "headword": v.headword, "meaning": v.meaning,
                              "stage": stages[vid], "stage_name": STAGE_NAMES[stages[vid]]})
        mistakes = []
        for e in wrong:
            v = self.repo.vocab(e["vocab_id"]) if e.get("vocab_id") else None
            mistakes.append({"type": e["type"], "expected": e["expected"],
                             "headword": v.headword if v else None, "vocab_id": e.get("vocab_id")})
        today_events = int(self.repo.db.scalar(
            "SELECT COALESCE(events, 0) FROM study_days WHERE local_date=?",
            (today.isoformat(),)) or 0)
        current, new_record = self.repo.record_best_streak(today)
        settings = self.repo.settings()
        return {
            "status": run["status"], "xp": xp, "perfect": perfect,
            "accuracy": round(len(first_try) and (len(first_try) - len(wrong)) / len(first_try), 2),
            "answered": len(first_try), "words": words, "mistakes": mistakes,
            "streak": {"current": current, "new_record": new_record,
                       "increased": today_events == len(graded) and len(graded) > 0},
            "daily_xp": self.repo.xp_on(today), "daily_goal": settings.daily_xp_goal,
        }


class ReviewService:
    """Flashcard reviews: due FSRS cards first, then words that need practice."""

    def __init__(self, repo: Repo, engine: LearningEngine) -> None:
        self.repo = repo
        self.engine = engine

    def queue(self, limit: int = 20) -> dict[str, Any]:
        due = self.repo.due_vocab(limit=limit)
        cards = [(v, "due") for v in due]
        if len(cards) < limit:
            seen = {v.id for v, _ in cards}
            for v, _p in self.repo.practice_candidates(limit=limit):
                if v.id not in seen and len(cards) < limit:
                    cards.append((v, "practice"))
                    seen.add(v.id)
        stages = self.repo.stages_for([v.id for v, _ in cards])
        return {
            "due_count": len(due),
            "cards": [{**vocab_view(v), "reason": reason, "stage": stages[v.id],
                       "stage_name": STAGE_NAMES[stages[v.id]]} for v, reason in cards],
        }

    def rate(self, vocab_id: int, rating: str, today: date) -> dict[str, Any]:
        if rating not in {"again", "hard", "good", "easy"}:
            msg = "rating must be again, hard, good or easy"
            raise LessonError(msg)
        if self.repo.vocab(vocab_id) is None:
            msg = "unknown word"
            raise LessonError(msg)
        out = self.engine.review_flashcard(vocab_id, rating, today)
        due = out["due"]
        return {"stage": out["stage"], "undo_token": out["undo_token"], "xp": out["xp"],
                "due": iso(due) if due else None}

    def undo(self, token: str) -> int | None:
        return self.engine.undo_flashcard(token)


def profile(repo: Repo, today: date, *, ai_remaining: int) -> dict[str, Any]:
    stats = repo.stats(today)
    settings = repo.settings()
    flash = repo.db.one(
        "SELECT COUNT(*), COALESCE(AVG(correct), 0) FROM exercise_results "
        "WHERE exercise_type='flashcard'")
    learned = int(repo.db.scalar(
        "SELECT COUNT(*) FROM word_progress p JOIN vocab_items v ON v.id=p.vocab_id "
        "WHERE v.status='delivered' AND p.stage >= ?", (LESSON_DONE_STAGE,)))
    topic_strengths = [
        {"topic": t, "answered": n, "accuracy": round(ok / n, 2) if n else 0.0}
        for t, n, ok in stats["topics"]
    ]
    return {
        "xp": {"today": repo.xp_on(today), "goal": settings.daily_xp_goal,
               "total": repo.xp_total()},
        "streak": repo.streak_info(today),
        "week": repo.week_activity(today),
        "words": {"encountered": stats["encountered"], "learned": learned,
                  "mastered": stats["mastered"], "saved": stats["saved"], "due": stats["due"]},
        "accuracy": round(stats["accuracy"], 2),
        "reviews": {"count": int(flash[0]), "accuracy": round(float(flash[1]), 2)},
        "topics": topic_strengths,
        "stages": {STAGE_NAMES[k]: v for k, v in sorted(stats["stages"].items())},
        "mistakes": stats["mistakes"],
        "ai_remaining": ai_remaining,
    }
