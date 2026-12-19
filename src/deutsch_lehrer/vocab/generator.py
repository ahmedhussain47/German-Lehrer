"""LLM vocabulary generation with topic rotation and a validated reserve."""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from deutsch_lehrer.llm.budget import GENERATION, BudgetExhausted
from deutsch_lehrer.llm.openrouter import LLMError, OpenRouterClient
from deutsch_lehrer.storage.repo import TOPICS, DuplicateVocabulary, Repo, UserSettings
from deutsch_lehrer.vocab.models import VocabularyItem, WordCategory

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an experienced teacher of German as a foreign language who prepares \
learners for B2 exams (Goethe-Zertifikat B2, telc Deutsch B2). You select genuinely useful, \
practical vocabulary at CEFR level {level} and write natural, correct example sentences of \
the kind a native speaker would actually say or write. You respond with JSON only."""

USER_PROMPT = """Select {count} NEW German vocabulary items for a learner at level {level}.

Topic for this batch: "{topic}". Every item's "topic" field must be exactly "{topic}".

Mix the batch across these kinds (roughly): {mix}.
Register: mix professional, academic, everyday and opinion/argumentation language as used \
in B2 exams.

Quality rules:
- Level {level}: no beginner words (A1/A2 like "Haus", "gehen", "schön"); no rare, archaic, \
regional or highly technical words.
- One word or fixed expression per item, in its dictionary form.
- "lemma": base form without article, lowercase (e.g. "entscheidung", "sich beziehen auf").
- Nouns: "german" without article, article in "article" (der/die/das), plural in "plural" \
(e.g. "die Entscheidungen", or "-").
- Verbs: preposition in "prepositions" and case in "cases" if any; irregular forms or \
separability in "grammar".
- Expressions/idioms/collocations/Redemittel: "grammar" is a short usage note.
- Connectors: "grammar" states the word order (e.g. "verb directly after it (position 1)").
- "collocation": one typical collocation or chunk with the item (German), or null.
- "example": one natural German sentence using the item, max 18 words.
- "translation": natural English translation of the example.
- "meaning": concise English meaning (1-6 words, alternatives separated by " / ").
- "cefr_level": "{level}".
- Double-check spelling, gender, plural and grammar of every item.

Do NOT use any of these already-taught lemmas (or forms of them):
{avoid}

Return {{"items": [ ... ]}}; each item has exactly these keys:
german, lemma, meaning, category, cefr_level, topic, example, translation, grammar, article, \
plural, prepositions, cases, collocation.
"category" must be one of: {categories}.
Use null for article/plural/prepositions/cases/collocation when not applicable."""

_FIELDS = [
    "german", "lemma", "meaning", "category", "cefr_level", "topic", "example", "translation",
    "grammar", "article", "plural", "prepositions", "cases", "collocation",
]
_NULLABLE = {"article", "plural", "prepositions", "cases", "collocation"}

VOCAB_SCHEMA: dict[str, Any] = {
    "name": "vocabulary_batch",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": _FIELDS,
                    "properties": {
                        f: ({"type": ["string", "null"]} if f in _NULLABLE else {"type": "string"})
                        for f in _FIELDS
                    },
                },
            }
        },
    },
}

_KIND_WEIGHTS = {
    "nouns": 0.2,
    "verbs": 0.12,
    "adjectives/adverbs": 0.14,
    "connectors (e.g. 'infolgedessen', 'zumal')": 0.1,
    "verbs with fixed prepositions": 0.12,
    "Nomen-Verb-Verbindungen (e.g. 'in Frage kommen')": 0.1,
    "idiomatic expressions / collocations": 0.12,
    "Redemittel for discussion and argumentation": 0.1,
}


@dataclass
class BatchOutcome:
    added: list[int] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)
    model: str = ""
    topic: str = ""


def choose_topic(repo: Repo, settings: UserSettings, rng: random.Random | None = None) -> str:
    """Least-covered preferred topic (ties broken randomly)."""
    rng = rng or random.Random()
    counts = repo.topic_counts()
    topics = settings.topics or list(TOPICS)
    low = min(counts.get(t, 0) for t in topics)
    return rng.choice([t for t in topics if counts.get(t, 0) == low])


def build_messages(
    count: int, level: str, topic: str, avoid: list[str], rng: random.Random | None = None
) -> list[dict[str, str]]:
    rng = rng or random.Random()
    kinds = list(_KIND_WEIGHTS)
    rng.shuffle(kinds)
    mix = ", ".join(kinds)
    return [
        {"role": "system", "content": SYSTEM_PROMPT.format(level=level)},
        {
            "role": "user",
            "content": USER_PROMPT.format(
                count=count,
                level=level,
                topic=topic,
                mix=mix,
                avoid=", ".join(avoid) if avoid else "(none yet)",
                categories=", ".join(c.value for c in WordCategory),
            ),
        },
    ]


def parse_batch(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        data = {"items": data}
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        msg = "JSON has no 'items' array"
        raise TypeError(msg)
    if not data["items"]:
        msg = "empty items array"
        raise ValueError(msg)
    return [d for d in data["items"] if isinstance(d, dict)]


def store_batch(
    repo: Repo, raw_items: list[dict[str, Any]], *, topic: str, level: str, model: str
) -> BatchOutcome:
    outcome = BatchOutcome(model=model, topic=topic)
    for raw in raw_items:
        label = str(raw.get("german", "?"))
        raw = {**raw, "topic": topic}
        raw.setdefault("cefr_level", level)
        try:
            item = VocabularyItem.model_validate(raw)
        except ValidationError as exc:
            reason = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            outcome.rejected.append((label, reason))
            continue
        try:
            outcome.added.append(repo.add_vocab(item, source="llm", llm_model=model))
        except DuplicateVocabulary:
            outcome.rejected.append((label, "duplicate"))
    for label, reason in outcome.rejected:
        logger.info("Discarded generated item %r: %s", label, reason)
    return outcome


class VocabularyGenerator:
    def __init__(self, repo: Repo, llm: OpenRouterClient, batch_size: int = 6) -> None:
        self.repo = repo
        self.llm = llm
        self.batch_size = batch_size

    def reserve_target(self, settings: UserSettings) -> int:
        return settings.daily_target * 2  # at least two days' worth

    async def generate_batch(self, settings: UserSettings, topic: str | None = None) -> BatchOutcome:
        topic = topic or choose_topic(self.repo, settings)
        messages = build_messages(
            self.batch_size, settings.level, topic, self.repo.known_lemmas(250)
        )
        result = await self.llm.complete_json(
            messages, schema=VOCAB_SCHEMA, validate=parse_batch, purpose=GENERATION,
            temperature=0.8,
        )
        outcome = store_batch(
            self.repo, result.value, topic=topic, level=settings.level, model=result.model
        )
        logger.info(
            "Generated %d new items (%d rejected) on %r with %s",
            len(outcome.added), len(outcome.rejected), topic, result.model,
        )
        return outcome

    async def refill(self, max_batches: int = 3) -> int:
        """Top the reserve up towards two days' worth. Returns items added."""
        settings = self.repo.settings()
        added = 0
        for _ in range(max_batches):
            if self.repo.reserve_count() >= self.reserve_target(settings):
                break
            try:
                outcome = await self.generate_batch(settings)
            except BudgetExhausted:
                logger.info("Reserve refill paused: LLM budget exhausted for today")
                break
            except LLMError as exc:
                logger.warning("Reserve refill failed: %s", exc)
                break
            added += len(outcome.added)
            if not outcome.added:
                break
        return added
