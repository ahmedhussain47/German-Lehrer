"""Teach-before-test progression, deterministic exercises and FSRS scheduling.

Stages (per word, advanced only by learning evidence, never by display count):
  0 A Introduction    - the word was taught (notification / 📚 card)
  1 B Recognition     - multiple choice on meaning
  2 C Guided practice - cloze with options, article, matching
  3 D Active recall   - type the word from its meaning (hint available)
  4 E Application     - write an own sentence (LLM correction)
  5 F Consolidated    - FSRS-scheduled reinforcement only
Stages A-D never call the LLM.
"""

from __future__ import annotations

import random
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from fsrs import Card, Rating, Scheduler

from deutsch_lehrer.learning.content import CONNECTORS, GRAMMAR_BY_KEY, Connector
from deutsch_lehrer.storage.db import utcnow
from deutsch_lehrer.storage.repo import MASTERED_STAGE, Progress, Repo, Vocab

# Correct answers in a row needed to leave a stage.
ADVANCE_AFTER = {0: 1, 1: 2, 2: 2, 3: 2, 4: 1}

STAGE_TYPES = {
    0: ("mc_meaning",),
    1: ("mc_meaning", "mc_reverse"),
    2: ("cloze", "article", "matching", "mc_reverse"),
    3: ("recall",),
    4: ("sentence",),
    5: ("recall", "cloze"),
}
TYPED = {"recall", "sentence"}
# Difficulty level of each exercise type; only exercises at or above a word's stage
# count towards promoting it (an easy multiple choice cannot unlock active recall).
TYPE_LEVEL = {"mc_meaning": 1, "mc_reverse": 1, "cloze": 2, "article": 2, "matching": 2,
              "recall": 3, "sentence": 4}
MIN_STAGE = {"recall": 3, "sentence": 3}

_CONNECTOR_GROUPS = {
    "obwohl": "contrast", "trotzdem": "contrast", "dennoch": "contrast", "aber": "contrast",
    "deshalb": "result", "infolgedessen": "result", "folglich": "result", "sodass": "result",
    "zumal": "reason", "sofern": "condition", "falls": "condition", "indem": "means",
    "damit": "purpose", "wohingegen": "compare", "während": "compare",
    "stattdessen": "alternative",
}


@dataclass
class Exercise:
    exercise_id: str
    type: str
    stage: int
    prompt: str
    options: list[str] = field(default_factory=list)
    vocab_id: int | None = None
    hint: str = ""
    topic: str = ""

    @property
    def typed(self) -> bool:
        return self.type in TYPED


@dataclass
class Grade:
    correct: bool
    score: float
    rating: str
    feedback: str
    expected: str
    vocab_id: int | None = None
    stage_before: int = 0
    stage_after: int = 0
    duplicate: bool = False
    llm_model: str | None = None


def fold(text: str) -> str:
    text = unicodedata.normalize("NFC", text).strip().lower()
    text = re.sub(r"[.!?,;:\"'„“”»«()]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def find_form_in_sentence(word: str, sentence: str) -> str | None:
    """The (possibly inflected) form of a single word inside an example sentence."""
    stem = fold(word).split()[-1] if fold(word) else ""
    if len(stem) < 4:
        return None
    tokens = re.findall(r"[\wäöüÄÖÜß-]+", sentence)
    best, best_len = None, 0
    for tok in tokens:
        low = tok.lower()
        common = 0
        for x, y in zip(low, stem, strict=False):
            if x != y:
                break
            common += 1
        if common >= max(4, int(len(stem) * 0.7)) and common > best_len:
            best, best_len = tok, common
    return best


def blank_out(sentence: str, form: str) -> str:
    return re.sub(rf"(?<![\wäöüß]){re.escape(form)}(?![\wäöüß])", "_____", sentence, count=1)


class LearningEngine:
    def __init__(
        self,
        repo: Repo,
        scheduler: Scheduler | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.repo = repo
        self.scheduler = scheduler or Scheduler(enable_fuzzing=False)
        self.rng = rng or random.Random()

    # ---- selection ---------------------------------------------------------------
    def pick_word(self, *, review: bool = False) -> tuple[Vocab, Progress] | None:
        if review:
            due = self.repo.due_vocab(limit=10)
            if not due:
                return None
            vocab = due[0]
            return vocab, self.repo.progress(vocab.id)
        candidates = self.repo.practice_candidates(limit=12)
        if not candidates:
            due = self.repo.due_vocab(limit=1)
            return (due[0], self.repo.progress(due[0].id)) if due else None
        return candidates[0]

    def build_for_word(
        self, vocab: Vocab, progress: Progress, *, allow_llm: bool, preferred: str | None = None
    ) -> Exercise:
        stage = progress.stage
        types = list(STAGE_TYPES[min(stage, MASTERED_STAGE)])
        if preferred:
            types = [preferred]
        self.rng.shuffle(types)
        if not allow_llm:
            types = [t for t in types if t != "sentence"] or ["recall"]
        for exercise_type in types:
            payload = self._make(exercise_type, vocab)
            if payload is not None:
                return self._store(exercise_type, stage, payload, vocab)
        return self._store("mc_meaning", stage, self._make("mc_meaning", vocab), vocab)

    def exercise_of_type(self, exercise_type: str, *, allow_llm: bool) -> Exercise | None:
        """A specific exercise type on a word that is ready for it (stage gating)."""
        if exercise_type == "sentence" and not allow_llm:
            return None
        words = self.repo.delivered_vocab(200)
        self.rng.shuffle(words)
        for vocab in words:
            progress = self.repo.progress(vocab.id)
            if progress.stage < MIN_STAGE.get(exercise_type, 0):
                continue
            payload = self._make(exercise_type, vocab)
            if payload is not None:
                return self._store(exercise_type, progress.stage, payload, vocab)
        return None

    def next_exercise(self, *, review: bool = False, allow_llm: bool = True) -> Exercise | None:
        picked = self.pick_word(review=review)
        if picked is None:
            return None
        vocab, progress = picked
        return self.build_for_word(vocab, progress, allow_llm=allow_llm)

    # ---- builders --------------------------------------------------------------------
    def _distractors(self, vocab: Vocab, n: int, attr: str) -> list[str]:
        values: list[str] = []
        pool = self.repo.random_delivered(30, exclude={vocab.id})
        same_cat = [v for v in pool if v.category == vocab.category]
        for other in same_cat + [v for v in pool if v not in same_cat]:
            value = getattr(other, attr)
            if fold(value) != fold(getattr(vocab, attr)) and value not in values:
                values.append(value)
            if len(values) == n:
                break
        fallback = {
            "meaning": ["to postpone", "reliable", "the requirement", "in the meantime",
                        "to emphasise", "the approach"],
            "headword": ["verschieben", "zuverlässig", "die Anforderung", "inzwischen",
                         "betonen", "der Ansatz"],
        }[attr if attr == "meaning" else "headword"]
        for value in fallback:
            if len(values) == n:
                break
            if fold(value) != fold(getattr(vocab, attr)) and value not in values:
                values.append(value)
        return values

    def _options(self, correct: str, distractors: list[str]) -> tuple[list[str], int]:
        options = [correct, *distractors[:3]]
        self.rng.shuffle(options)
        return options, options.index(correct)

    def _make(self, exercise_type: str, vocab: Vocab) -> dict[str, Any] | None:
        if exercise_type == "mc_meaning":
            options, answer = self._options(vocab.meaning, self._distractors(vocab, 3, "meaning"))
            return {
                "prompt": "Was bedeutet <b>{w}</b>?",
                "word": vocab.headword,
                "options": options,
                "answer": answer,
                "expected": vocab.meaning,
            }
        if exercise_type == "mc_reverse":
            options, answer = self._options(
                vocab.headword, self._distractors(vocab, 3, "headword")
            )
            return {
                "prompt": "Welches deutsche Wort bedeutet <b>{w}</b>?",
                "word": vocab.meaning,
                "options": options,
                "answer": answer,
                "expected": vocab.headword,
            }
        if exercise_type == "cloze":
            if len(vocab.german.split()) > 1:
                return None
            form = find_form_in_sentence(vocab.german, vocab.example)
            if not form:
                return None
            options, answer = self._options(form, [
                d.split()[-1] for d in self._distractors(vocab, 3, "headword")
            ])
            return {
                "prompt": "Welches Wort passt in die Lücke?\n\n<i>{w}</i>",
                "word": blank_out(vocab.example, form),
                "hint": vocab.translation,
                "options": options,
                "answer": answer,
                "expected": form,
                "explanation": vocab.example,
            }
        if exercise_type == "article":
            if vocab.category != "noun" or not vocab.article:
                return None
            options = ["der", "die", "das"]
            return {
                "prompt": "Welcher Artikel? <b>___ {w}</b>",
                "word": vocab.german,
                "options": options,
                "answer": options.index(vocab.article),
                "expected": f"{vocab.article} {vocab.german}",
            }
        if exercise_type == "matching":
            others = [v for v in self.repo.random_delivered(10, exclude={vocab.id})
                      if fold(v.meaning) != fold(vocab.meaning)][:3]
            if len(others) < 3:
                return None
            words = [vocab, *others]
            self.rng.shuffle(words)
            letters = "ABCD"
            meanings = words[:]
            self.rng.shuffle(meanings)
            correct = " ".join(
                f"{i + 1}{letters[meanings.index(w)]}" for i, w in enumerate(words)
            )
            wrong: set[str] = set()
            while len(wrong) < 3:
                perm = list(range(4))
                self.rng.shuffle(perm)
                text = " ".join(f"{i + 1}{letters[p]}" for i, p in enumerate(perm))
                if text != correct:
                    wrong.add(text)
            options, answer = self._options(correct, sorted(wrong))
            left = "\n".join(f"{i + 1}. {w.headword}" for i, w in enumerate(words))
            right = "\n".join(f"{letters[i]}. {m.meaning}" for i, m in enumerate(meanings))
            return {
                "prompt": "Ordne zu:\n\n{w}",
                "word": f"{left}\n\n{right}",
                "options": options,
                "answer": answer,
                "expected": correct,
                "related": [w.id for w in words],
            }
        if exercise_type == "recall":
            accepted = {fold(vocab.german), fold(vocab.headword), fold(vocab.lemma)}
            first = vocab.german.strip()[:1]
            article = f"{vocab.article} " if vocab.article else ""
            return {
                "prompt": "Schreib das deutsche Wort für:\n<b>{w}</b>",
                "word": vocab.meaning,
                "hint": f"{article}{first}… ({len(vocab.german)} Buchstaben)",
                "accepted": sorted(a for a in accepted if a),
                "article": vocab.article,
                "expected": vocab.headword,
            }
        if exercise_type == "sentence":
            return {
                "prompt": "Schreib einen eigenen Satz mit <b>{w}</b>.",
                "word": vocab.headword,
                "hint": f"Beispiel: {vocab.example}",
                "expected": vocab.headword,
            }
        return None

    def _store(self, exercise_type: str, stage: int, payload: dict[str, Any] | None,
               vocab: Vocab | None) -> Exercise:
        assert payload is not None
        payload["type"] = exercise_type
        payload["topic"] = vocab.topic if vocab else payload.get("topic", "")
        exercise_id = self.repo.create_exercise(
            exercise_type, stage, payload, vocab.id if vocab else None
        )
        return self.render(exercise_id, payload, stage, vocab.id if vocab else None)

    @staticmethod
    def render(exercise_id: str, payload: dict[str, Any], stage: int,
               vocab_id: int | None) -> Exercise:
        import html

        prompt = payload["prompt"].replace("{w}", html.escape(payload.get("word", "")))
        return Exercise(
            exercise_id=exercise_id,
            type=payload["type"],
            stage=stage,
            prompt=prompt,
            options=list(payload.get("options", [])),
            vocab_id=vocab_id,
            hint=payload.get("hint", ""),
            topic=payload.get("topic", ""),
        )

    # ---- connector & grammar (no vocab id, no FSRS) -------------------------------------
    def connector_exercise(self, connector: Connector | None = None) -> Exercise:
        connector = connector or self.rng.choice(CONNECTORS)
        first = connector.word.split(" ... ")[0]
        two_part = " ... " in connector.word
        group = _CONNECTOR_GROUPS.get(first, first)
        pool = [
            c.word.split(" ... ")[0] for c in CONNECTORS
            if (" ... " in c.word) == two_part
            and _CONNECTOR_GROUPS.get(c.word.split(" ... ")[0], c.word) != group
        ]
        self.rng.shuffle(pool)
        options, answer = self._options(first, pool[:3])
        sentence = re.sub(rf"\b{re.escape(first)}\b", "_____", connector.example, count=1,
                          flags=re.IGNORECASE)
        payload = {
            "prompt": "Welcher Konnektor passt?\n\n<i>{w}</i>",
            "word": sentence,
            "options": options,
            "answer": answer,
            "expected": first,
            "explanation": f"{connector.word} = {connector.meaning} · {connector.kind}. "
                           f"{connector.example}",
            "topic": "Konnektoren",
        }
        return self._store("connector", 2, payload, None)

    def grammar_exercise(self, key: str, index: int | None = None) -> Exercise:
        topic = GRAMMAR_BY_KEY[key]
        item = topic.quiz[index if index is not None else self.rng.randrange(len(topic.quiz))]
        options = list(item.options)
        payload = {
            "prompt": f"📝 <b>{topic.title}</b>\n\n{{w}}",
            "word": item.question,
            "options": options,
            "answer": item.answer,
            "expected": options[item.answer],
            "explanation": item.explanation,
            "topic": f"Grammatik: {topic.title}",
            "grammar_key": key,
        }
        return self._store("grammar", 2, payload, None)

    # ---- grading -----------------------------------------------------------------------------
    def grade_choice(self, exercise_id: str, index: int, today: date) -> Grade | None:
        ex = self.repo.exercise(exercise_id)
        if ex is None or ex["exercise_type"] in TYPED:
            return None
        payload = ex["payload"]
        options = payload.get("options", [])
        if not 0 <= index < len(options):
            return None
        correct = index == payload["answer"]
        feedback = payload.get("explanation", "")
        return self._finish(ex, options[index], correct, 1.0 if correct else 0.0,
                            Rating.Good if correct else Rating.Again, feedback, today)

    def grade_typed(self, exercise_id: str, answer: str, today: date) -> Grade | None:
        ex = self.repo.exercise(exercise_id)
        if ex is None or ex["exercise_type"] != "recall":
            return None
        payload = ex["payload"]
        given = fold(answer)
        accepted = payload.get("accepted", [])
        words = given.split()
        article_given = words[0] if words and words[0] in {"der", "die", "das"} else None
        bare = " ".join(words[1:]) if article_given and len(words) > 1 else given
        expected_article = payload.get("article")
        correct, rating, note = False, Rating.Again, ""
        if given in accepted or bare in accepted:
            correct, rating = True, Rating.Good
        else:
            best = min((levenshtein(bare, a) for a in accepted), default=99)
            target_len = max((len(a) for a in accepted), default=0)
            if best == 1 and target_len >= 6:
                correct, rating, note = True, Rating.Hard, "Fast richtig – kleiner Tippfehler. "
        if correct and article_given and expected_article and article_given != expected_article:
            correct, rating = False, Rating.Hard
            note = f"Wort richtig, aber der Artikel ist <b>{expected_article}</b>. "
        score = 1.0 if rating == Rating.Good else 0.6 if correct else 0.0
        return self._finish(ex, answer, correct, score, rating, note, today)

    def grade_external(self, exercise_id: str, answer: str, *, correct: bool, score: float,
                       feedback: str, today: date, llm_model: str | None) -> Grade | None:
        ex = self.repo.exercise(exercise_id)
        if ex is None:
            return None
        rating = Rating.Good if score >= 0.85 else Rating.Hard if correct else Rating.Again
        return self._finish(ex, answer, correct, score, rating, feedback, today,
                            llm_model=llm_model)

    def skip(self, exercise_id: str, today: date) -> Grade | None:
        """'Weiß nicht' is honest evidence: counted as a miss, answer revealed."""
        ex = self.repo.exercise(exercise_id)
        if ex is None:
            return None
        return self._finish(ex, "(weiß nicht)", False, 0.0, Rating.Again, "", today)

    def _finish(self, ex: dict[str, Any], answer: str, correct: bool, score: float,
                rating: Rating, feedback: str, today: date,
                llm_model: str | None = None) -> Grade:
        payload = ex["payload"]
        vocab_id = ex["vocab_id"]
        expected = payload.get("expected", "")
        grade = Grade(correct, score, rating.name.lower(), feedback, expected, vocab_id,
                      ex["stage"], ex["stage"], llm_model=llm_model)
        if not self.repo.close_exercise(ex["exercise_id"]):
            grade.duplicate = True
            return grade
        self.repo.record_result(
            exercise_id=ex["exercise_id"], vocab_id=vocab_id, exercise_type=ex["exercise_type"],
            stage=ex["stage"], topic=payload.get("topic", ""), answer=answer, correct=correct,
            score=score, rating=grade.rating, feedback=feedback, llm_model=llm_model,
            local_date=today,
        )
        if vocab_id is not None:
            grade.stage_after = self.apply_evidence(
                vocab_id, correct, rating, level=TYPE_LEVEL.get(ex["exercise_type"], 1)
            )
        return grade

    def apply_evidence(self, vocab_id: int, correct: bool, rating: Rating,
                       now: datetime | None = None, level: int = 5) -> int:
        now = now or utcnow()
        progress = self.repo.progress(vocab_id)
        stage, streak = progress.stage, progress.stage_streak
        if correct and level < stage:
            pass  # easier than the word's stage: refreshes memory (FSRS) but no promotion
        elif correct:
            streak += 1
            if stage < MASTERED_STAGE and streak >= ADVANCE_AFTER.get(stage, 2):
                stage, streak = stage + 1, 0
        else:
            streak = 0
            if stage >= 3:
                stage -= 1  # back to guided practice with options
            stage = max(stage, 1)
        card = Card.from_json(progress.fsrs_card_json) if progress.fsrs_card_json else Card()
        card, _ = self.scheduler.review_card(card, rating, now)
        self.repo.save_progress(
            vocab_id, stage=stage, stage_streak=streak, correct_delta=int(correct),
            incorrect_delta=int(not correct), fsrs_card_json=card.to_json(), due=card.due,
        )
        return stage

    def rate_flashcard(self, vocab_id: int, rating_name: str, today: date) -> int:
        rating = {"again": Rating.Again, "hard": Rating.Hard, "good": Rating.Good,
                  "easy": Rating.Easy}[rating_name]
        exercise_id = self.repo.create_exercise("flashcard", self.repo.progress(vocab_id).stage,
                                                {"type": "flashcard"}, vocab_id)
        self.repo.close_exercise(exercise_id)
        correct = rating != Rating.Again
        self.repo.record_result(
            exercise_id=exercise_id, vocab_id=vocab_id, exercise_type="flashcard",
            stage=self.repo.progress(vocab_id).stage, topic=(self.repo.vocab(vocab_id).topic
                                                             if self.repo.vocab(vocab_id) else ""),
            answer=rating_name, correct=correct, score=1.0 if correct else 0.0,
            rating=rating_name, local_date=today,
        )
        # Self-rated flashcards update FSRS but only advance stage up to recognition level:
        # stronger stages need objective evidence.
        progress = self.repo.progress(vocab_id)
        card = Card.from_json(progress.fsrs_card_json) if progress.fsrs_card_json else Card()
        card, _ = self.scheduler.review_card(card, rating, utcnow())
        stage = max(progress.stage, 1)
        self.repo.save_progress(
            vocab_id, stage=stage, stage_streak=progress.stage_streak,
            correct_delta=int(correct), incorrect_delta=int(not correct),
            fsrs_card_json=card.to_json(), due=card.due,
        )
        return stage
