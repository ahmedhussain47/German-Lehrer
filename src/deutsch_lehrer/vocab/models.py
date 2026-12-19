"""Validated vocabulary items, lemma/meaning normalisation and duplicate keys."""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator, model_validator


class WordCategory(StrEnum):
    NOUN = "noun"
    VERB = "verb"
    ADJECTIVE = "adjective"
    ADVERB = "adverb"
    CONNECTOR = "connector"
    PREPOSITION_VERB = "preposition_verb"
    NOUN_VERB_COMBINATION = "noun_verb_combination"
    COLLOCATION = "collocation"
    IDIOM = "idiom"
    EXPRESSION = "expression"
    REDEMITTEL = "redemittel"


EXPRESSION_LIKE = {
    WordCategory.NOUN_VERB_COMBINATION,
    WordCategory.COLLOCATION,
    WordCategory.IDIOM,
    WordCategory.EXPRESSION,
    WordCategory.REDEMITTEL,
}

CATEGORY_LABELS = {
    WordCategory.NOUN: "Nomen",
    WordCategory.VERB: "Verb",
    WordCategory.ADJECTIVE: "Adjektiv",
    WordCategory.ADVERB: "Adverb",
    WordCategory.CONNECTOR: "Konnektor",
    WordCategory.PREPOSITION_VERB: "Verb mit Präposition",
    WordCategory.NOUN_VERB_COMBINATION: "Nomen-Verb-Verbindung",
    WordCategory.COLLOCATION: "Kollokation",
    WordCategory.IDIOM: "Redewendung",
    WordCategory.EXPRESSION: "Ausdruck",
    WordCategory.REDEMITTEL: "Redemittel",
}

_CATEGORY_ALIASES = {
    "conjunction": WordCategory.CONNECTOR,
    "connective": WordCategory.CONNECTOR,
    "konnektor": WordCategory.CONNECTOR,
    "verb_with_preposition": WordCategory.PREPOSITION_VERB,
    "prepositional_verb": WordCategory.PREPOSITION_VERB,
    "nomen_verb_verbindung": WordCategory.NOUN_VERB_COMBINATION,
    "nomen-verb-verbindung": WordCategory.NOUN_VERB_COMBINATION,
    "idiomatic_expression": WordCategory.IDIOM,
    "phrase": WordCategory.EXPRESSION,
    "discussion_phrase": WordCategory.REDEMITTEL,
}

# Beginner words that must never be taught as B2 material.
BASIC_LEMMAS = frozenset(
    ["haus", "gehen", "kommen", "machen", "sein", "haben", "schön", "gut", "schlecht", "groß", "klein", "essen", "trinken", "arbeit", "arbeiten", "schule", "lernen", "spielen", "kaufen", "wohnen", "wohnung", "auto", "zug", "bus", "tag", "woche", "jahr", "monat", "zeit", "freund", "freundin", "familie", "mutter", "vater", "kind", "kinder", "wasser", "brot", "kaffee", "tee", "buch", "lesen", "schreiben", "sprechen", "hören", "sehen", "sagen", "fragen", "antworten", "heute", "morgen", "gestern", "immer", "oft", "manchmal", "nie", "und", "oder", "aber", "weil", "dass", "wenn", "denn", "sehr", "viel", "wenig", "neu", "alt", "jung", "billig", "teuer", "stadt", "land", "straße", "zimmer", "küche", "bett", "tisch", "stuhl", "tür", "fenster", "arzt", "krank", "gesund", "wetter", "regen", "sonne", "schnee", "winter", "sommer", "frühling", "herbst"]
)

_ARTICLES = ("der ", "die ", "das ")
_LEADING_STRIP = ("sich ", "etw. ", "etwas ", "jdn. ", "jdm. ", "jemanden ", "jemandem ")
_MEANING_STOP = frozenset(
    ["to", "a", "an", "the", "of", "for", "with", "on", "in", "at", "by", "sb", "sth", "someone", "something", "be", "oneself"]
)


def normalize_lemma(text: str) -> str:
    """'die Entscheidung', 'Entscheidung (die, -en)' -> 'entscheidung'."""
    s = unicodedata.normalize("NFC", text).strip().lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = s.split(",")[0]
    s = re.sub(r"[\"'„“”‚‘’.!?;:]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    changed = True
    while changed:
        changed = False
        for prefix in _ARTICLES + _LEADING_STRIP:
            if s.startswith(prefix) and len(s) > len(prefix):
                s = s[len(prefix) :].strip()
                changed = True
    return s


def meaning_key(meaning: str) -> str:
    """Content words of the first English gloss, sorted: 'to take into account' -> 'account into take'."""
    first = re.split(r"[/;,]", meaning.lower())[0]
    words = [w for w in re.findall(r"[a-z]+", first) if w not in _MEANING_STOP]
    return " ".join(sorted(set(words)))


def category_group(category: str) -> str:
    """Coarse grammatical usage used for duplicate detection."""
    if category in (WordCategory.VERB, WordCategory.PREPOSITION_VERB):
        return "verb"
    if category in (WordCategory.ADJECTIVE, WordCategory.ADVERB):
        return "adj"
    return category


class VocabularyItem(BaseModel):
    """One validated vocabulary item as produced by the LLM (or imported)."""

    german: str = Field(min_length=1, max_length=80)
    lemma: str = ""
    meaning: str = Field(min_length=1, max_length=160)
    category: WordCategory
    cefr_level: str = "B2"
    topic: str = Field(default="", max_length=80)
    example: str = Field(min_length=8, max_length=300)
    translation: str = Field(min_length=5, max_length=300)
    grammar: str = Field(default="", max_length=300)
    article: str | None = None
    plural: str | None = None
    prepositions: str | None = None
    cases: str | None = None
    collocation: str | None = Field(default=None, max_length=160)

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, v: object) -> object:
        if isinstance(v, str):
            key = v.strip().lower().replace(" ", "_")
            return _CATEGORY_ALIASES.get(key, key)
        return v

    @field_validator(
        "german", "meaning", "example", "translation", "grammar", "cefr_level", "topic",
        mode="before",
    )
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else ("" if v is None else v)

    @field_validator("article", "plural", "prepositions", "cases", "collocation", mode="before")
    @classmethod
    def _optional(cls, v: object) -> object:
        if v is None:
            return None
        s = str(v).strip()
        return None if s.lower() in {"", "-", "none", "null", "n/a"} else s

    @field_validator("cefr_level")
    @classmethod
    def _cefr(cls, v: str) -> str:
        v = (v or "B2").upper()
        if v not in {"B1", "B2", "C1"}:
            msg = f"CEFR level {v!r} is outside the B1-C1 target range"
            raise ValueError(msg)
        return v

    @model_validator(mode="after")
    def _checks(self) -> VocabularyItem:
        self.lemma = normalize_lemma(self.lemma or self.german)
        if not self.lemma:
            msg = "empty lemma"
            raise ValueError(msg)
        if self.lemma in BASIC_LEMMAS:
            msg = "beginner (A1/A2) word"
            raise ValueError(msg)
        if len(self.german.split()) > 9:
            msg = "German entry too long to be a word or expression"
            raise ValueError(msg)
        if self.example.strip().lower() == self.translation.strip().lower():
            msg = "translation identical to example"
            raise ValueError(msg)
        if self.example[-1] not in '.!?…"“”»«':
            msg = "example is not a complete sentence"
            raise ValueError(msg)
        if self.category == WordCategory.NOUN:
            art = (self.article or "").lower()
            words = self.german.split()
            if art not in {"der", "die", "das"}:
                if words[0].lower() in {"der", "die", "das"}:
                    art = words[0].lower()
                else:
                    msg = "noun without valid article (der/die/das)"
                    raise ValueError(msg)
            self.article = art
            if words[0].lower() in {"der", "die", "das"} and len(words) > 1:
                self.german = " ".join(words[1:])
        return self

    @property
    def meaning_key(self) -> str:
        return meaning_key(self.meaning)
