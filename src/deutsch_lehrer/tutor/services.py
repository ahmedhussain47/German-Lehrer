"""LLM features with clear value: explanations (cached), free-text correction, personal drills."""

from __future__ import annotations

import html
import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, field_validator

from deutsch_lehrer.learning.engine import Exercise, Grade, LearningEngine
from deutsch_lehrer.llm.budget import BudgetExhausted
from deutsch_lehrer.llm.openrouter import LLMChain, LLMError
from deutsch_lehrer.storage.repo import Repo, Vocab
from deutsch_lehrer.vocab.models import CATEGORY_LABELS, WordCategory

logger = logging.getLogger(__name__)


def _schema(name: str, properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        },
    }


_STR = {"type": "string"}
_STR_LIST = {"type": "array", "items": {"type": "string"}}

# ---- Mehr erfahren -----------------------------------------------------------------------


class Explanation(BaseModel):
    explanation: str = Field(min_length=10, max_length=900)
    examples: list[str] = Field(default_factory=list, max_length=4)
    synonyms: list[str] = Field(default_factory=list, max_length=6)
    usage_tip: str = Field(default="", max_length=300)

    @field_validator("examples", "synonyms", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> Any:
        return [] if v is None else [str(x) for x in v if str(x).strip()]


EXPLANATION_SCHEMA = _schema(
    "word_explanation",
    {"explanation": _STR, "examples": _STR_LIST, "synonyms": _STR_LIST, "usage_tip": _STR},
)


def offline_details(v: Vocab) -> str:
    e = html.escape
    lines = [f"📖 <b>{e(v.headword)}</b> — {e(v.meaning)}"]
    label = CATEGORY_LABELS.get(WordCategory(v.category), v.category) if v.category in set(
        WordCategory) else v.category
    lines.append(f"<i>{e(label)}</i>")
    grammar = []
    if v.article:
        grammar.append(f"Artikel: {v.article}")
    if v.plural:
        grammar.append(f"Plural: {v.plural}")
    if v.prepositions:
        grammar.append(f"Präposition: {v.prepositions}")
    if v.cases:
        grammar.append(f"Kasus: {v.cases}")
    if grammar:
        lines.append(e(" · ".join(grammar)))
    if v.grammar:
        lines.append(e(v.grammar))
    lines += ["", f"🇩🇪 {e(v.example)}", f"🇬🇧 {e(v.translation)}"]
    if v.collocation:
        lines.append(f"\n💡 {e(v.collocation)}")
    return "\n".join(lines)


def render_explanation(v: Vocab, ex: Explanation) -> str:
    e = html.escape
    parts = [f"📖 <b>{e(v.headword)}</b> — {e(v.meaning)}", "", e(ex.explanation)]
    if ex.examples:
        parts += ["", "<b>Beispiele</b>"] + [f"• {e(x)}" for x in ex.examples]
    if ex.synonyms:
        parts += ["", f"<b>Ähnlich:</b> {e(', '.join(ex.synonyms))}"]
    if ex.usage_tip:
        parts += ["", f"💡 {e(ex.usage_tip)}"]
    return "\n".join(parts)


# ---- free-text correction ---------------------------------------------------------------


class SentenceEvaluation(BaseModel):
    correct: bool
    uses_word_correctly: bool
    score: float = Field(ge=0, le=1)
    corrected: str = Field(max_length=500)
    explanation: str = Field(min_length=3, max_length=900)
    better_version: str = Field(default="", max_length=500)
    mistakes: list[dict[str, str]] = Field(default_factory=list, max_length=6)

    @field_validator("mistakes", mode="before")
    @classmethod
    def _mistakes(cls, v: Any) -> Any:
        if not v:
            return []
        out = []
        for m in v:
            if isinstance(m, dict) and m.get("description"):
                out.append({"category": str(m.get("category") or "general"),
                            "description": str(m["description"])})
        return out


EVAL_SCHEMA = _schema(
    "sentence_evaluation",
    {
        "correct": {"type": "boolean"},
        "uses_word_correctly": {"type": "boolean"},
        "score": {"type": "number"},
        "corrected": _STR,
        "explanation": _STR,
        "better_version": _STR,
        "mistakes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "description"],
                "properties": {"category": _STR, "description": _STR},
            },
        },
    },
)


@dataclass
class EvaluationOutcome:
    evaluation: SentenceEvaluation
    model: str


# ---- personalised exercise ---------------------------------------------------------------


class GeneratedQuiz(BaseModel):
    question: str = Field(min_length=8, max_length=400)
    options: list[str] = Field(min_length=3, max_length=4)
    answer_index: int = Field(ge=0, le=3)
    explanation: str = Field(min_length=5, max_length=500)
    focus: str = Field(default="", max_length=80)

    @field_validator("options")
    @classmethod
    def _distinct(cls, v: list[str]) -> list[str]:
        cleaned = [str(o).strip() for o in v]
        if len({o.lower() for o in cleaned}) != len(cleaned) or any(not o for o in cleaned):
            msg = "options must be distinct and non-empty"
            raise ValueError(msg)
        if any(len(o) > 60 for o in cleaned):
            msg = "options too long for buttons"
            raise ValueError(msg)
        return cleaned

    def check(self) -> GeneratedQuiz:
        if self.answer_index >= len(self.options):
            msg = "answer_index out of range"
            raise ValueError(msg)
        return self


QUIZ_SCHEMA = _schema(
    "personal_quiz",
    {
        "question": _STR,
        "options": _STR_LIST,
        "answer_index": {"type": "integer"},
        "explanation": _STR,
        "focus": _STR,
    },
)


@dataclass
class TutorServices:
    repo: Repo
    engine: LearningEngine
    llm: LLMChain | None
    errors: list[str] = field(default_factory=list)

    def _lang(self) -> str:
        return "English" if self.repo.settings().explanation_language == "en" else "simple German"

    async def explain(self, v: Vocab) -> tuple[str, str]:
        """(html, source) where source is 'cache', a model id, or 'offline'."""
        lang = self.repo.settings().explanation_language
        key = f"explain:v1:{v.id}:{lang}"
        cached = self.repo.cache_get(key)
        if cached:
            return cached[0], "cache"
        if self.llm is None:
            return offline_details(v), "offline"
        messages = [
            {"role": "system", "content": "You are a precise German teacher. Reply with JSON."},
            {"role": "user", "content": (
                f"Explain the German {v.category} \"{v.headword}\" ({v.meaning}) for a "
                f"{self.repo.settings().level} learner, in {self._lang()}. Known example: "
                f"\"{v.example}\".\nReturn JSON: explanation (meaning nuances, grammar, register; "
                "max 80 words), examples (2 new natural German sentences, each followed by "
                "' – ' and the English translation), synonyms (0-4 German words), usage_tip "
                "(one common mistake or collocation)."
            )},
        ]
        try:
            result = await self.llm.complete_json(
                messages, schema=EXPLANATION_SCHEMA,
                validate=lambda d: Explanation.model_validate(d), purpose="explanation",
            )
        except BudgetExhausted:
            note = "\n\n<i>(KI-Erklärung morgen wieder verfügbar – Tageslimit erreicht.)</i>"
            return offline_details(v) + note, "offline"
        except LLMError as exc:
            logger.warning("Explanation failed: %s", exc)
            return offline_details(v) + "\n\n<i>(KI gerade nicht erreichbar.)</i>", "offline"
        text = render_explanation(v, result.value)
        self.repo.cache_set(key, text, result.source)
        return text, result.source

    async def evaluate_sentence(self, v: Vocab, sentence: str) -> EvaluationOutcome:
        messages = [
            {"role": "system", "content": (
                "You are a strict but encouraging German teacher. Evaluate a learner's sentence. "
                "Reply with JSON only.")},
            {"role": "user", "content": (
                f"Target word: \"{v.headword}\" ({v.meaning}). Learner level: "
                f"{self.repo.settings().level}.\nLearner sentence: \"{sentence}\"\n\n"
                f"Return JSON: correct (bool, grammatically correct and natural enough), "
                "uses_word_correctly (bool), score (0-1), corrected (the corrected sentence, "
                "unchanged if correct), explanation (why, in " + self._lang() + ", max 70 words), "
                "better_version (a more natural version or empty), mistakes (list of {category, "
                "description}; categories like word order, case, article, verb form, "
                "preposition, spelling, vocabulary)."
            )},
        ]
        result = await self.llm.complete_json(  # type: ignore[union-attr]
            messages, schema=EVAL_SCHEMA,
            validate=lambda d: SentenceEvaluation.model_validate(d), purpose="correction",
            temperature=0.2,
        )
        return EvaluationOutcome(result.value, result.source)

    async def grade_sentence(self, exercise_id: str, v: Vocab, sentence: str,
                             today: date) -> tuple[Grade | None, SentenceEvaluation, list[str]]:
        """Stage E for bot and Mini App: AI evaluation, mistakes recorded, evidence applied.
        Returns the grade, the evaluation and plain-text feedback lines.
        Raises BudgetExhausted / LLMError (nothing is recorded then)."""
        outcome = await self.evaluate_sentence(v, sentence)
        ev = outcome.evaluation
        for m in ev.mistakes:
            self.repo.add_mistake(m["category"], m["description"], sentence)
        correct = ev.correct and ev.uses_word_correctly
        lines: list[str] = []
        if not ev.correct or ev.corrected.strip() != sentence.strip():
            lines.append(f"Korrektur: {ev.corrected}")
        lines.append(ev.explanation)
        if ev.better_version and ev.better_version.strip() != ev.corrected.strip():
            lines.append(f"Natürlicher: {ev.better_version}")
        grade = self.engine.grade_external(exercise_id, sentence, correct=correct, score=ev.score,
                                           feedback="\n".join(lines), today=today,
                                           llm_model=outcome.model)
        return grade, ev, lines

    async def personal_exercise(self) -> tuple[Exercise, str]:
        mistakes = self.repo.top_mistakes(4)
        words = [v.headword for v in self.repo.delivered_vocab(15)]
        focus = "; ".join(f"{m['category']}: {m['description']}" for m in mistakes) or \
            "general B2 grammar and the recent words"
        messages = [
            {"role": "system", "content": "You write precise German B2 exercises. JSON only."},
            {"role": "user", "content": (
                f"Write ONE multiple-choice exercise for a {self.repo.settings().level} learner. "
                f"Target their weak points: {focus}. If possible use one of these taught words: "
                f"{', '.join(words) or 'none'}.\nQuestion: a German sentence with a gap '_____' "
                "plus a short instruction. Exactly one option must be correct; options are short "
                "(max 6 words). Explanation in " + self._lang() + ".\nReturn JSON: question, "
                "options (4), answer_index (0-3), explanation, focus."
            )},
        ]
        result = await self.llm.complete_json(  # type: ignore[union-attr]
            messages, schema=QUIZ_SCHEMA,
            validate=lambda d: GeneratedQuiz.model_validate(d).check(), purpose="exercise",
            temperature=0.6,
        )
        quiz = result.value
        payload = {
            "type": "personal",
            "prompt": "🎯 <b>Persönliche Übung</b>\n\n{w}",
            "word": quiz.question,
            "options": quiz.options,
            "answer": quiz.answer_index,
            "expected": quiz.options[quiz.answer_index],
            "explanation": quiz.explanation,
            "topic": f"KI: {quiz.focus}"[:60] if quiz.focus else "KI-Übung",
            "llm_model": result.source,
        }
        exercise_id = self.repo.create_exercise("personal", 2, payload, None)
        return LearningEngine.render(exercise_id, payload, 2, None), result.source


def mistakes_json(evaluation: SentenceEvaluation) -> str:
    return json.dumps(evaluation.mistakes, ensure_ascii=False)
