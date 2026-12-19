"""AI tutor: validated JSON actions, typed tools, bounded loop.

The model never runs SQL, shell commands or code. It may only return one JSON action:
``reply`` (final answer, optionally with mistakes to record) or ``tool`` with a name
from a fixed allow-list and validated arguments. Most messages need exactly one LLM
request because a compact learner profile is included up front.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from deutsch_lehrer.learning.content import GRAMMAR, GRAMMAR_BY_KEY
from deutsch_lehrer.learning.engine import Exercise, LearningEngine
from deutsch_lehrer.llm.openrouter import OpenRouterClient
from deutsch_lehrer.storage.repo import STAGE_NAMES, Repo

logger = logging.getLogger(__name__)

MAX_STEPS = 3
READ_TOOLS = {"get_progress", "get_mistakes", "search_vocabulary", "get_due_reviews"}
WRITE_TOOLS = {"record_mistake"}
TERMINAL_TOOLS = {"create_exercise", "introduce_new_word"}
ALL_TOOLS = READ_TOOLS | WRITE_TOOLS | TERMINAL_TOOLS


class MistakeNote(BaseModel):
    category: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=3, max_length=200)
    example: str | None = Field(default=None, max_length=200)


class ToolArgs(BaseModel):
    query: str | None = Field(default=None, max_length=80)
    kind: str | None = None
    word: str | None = Field(default=None, max_length=80)
    grammar_topic: str | None = None
    category: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=200)
    example: str | None = Field(default=None, max_length=200)


class TutorAction(BaseModel):
    action: Literal["reply", "tool"]
    message: str = Field(default="", max_length=3500)
    tool: str | None = None
    arguments: ToolArgs = Field(default_factory=ToolArgs)
    mistakes: list[MistakeNote] = Field(default_factory=list, max_length=6)

    @field_validator("arguments", mode="before")
    @classmethod
    def _args(cls, v: Any) -> Any:
        return {} if v is None else v

    @field_validator("mistakes", mode="before")
    @classmethod
    def _mistakes(cls, v: Any) -> Any:
        return [] if v is None else v

    def check(self) -> TutorAction:
        if self.action == "reply" and not self.message.strip():
            msg = "reply without message"
            raise ValueError(msg)
        if self.action == "tool":
            if self.tool not in ALL_TOOLS:
                msg = f"unknown tool {self.tool!r}"
                raise ValueError(msg)
            a = self.arguments
            if self.tool == "search_vocabulary" and not (a.query or "").strip():
                msg = "search_vocabulary needs query"
                raise ValueError(msg)
            if self.tool == "record_mistake" and not (a.category and a.description):
                msg = "record_mistake needs category and description"
                raise ValueError(msg)
            if self.tool == "create_exercise":
                if a.kind not in {"adaptive", "review", "word", "connector", "grammar"}:
                    msg = "create_exercise.kind must be adaptive|review|word|connector|grammar"
                    raise ValueError(msg)
                if a.kind == "grammar" and a.grammar_topic not in GRAMMAR_BY_KEY:
                    msg = f"grammar_topic must be one of {sorted(GRAMMAR_BY_KEY)}"
                    raise ValueError(msg)
                if a.kind == "word" and not (a.word or "").strip():
                    msg = "create_exercise kind=word needs word"
                    raise ValueError(msg)
        return self


def validate_action(data: Any) -> TutorAction:
    if not isinstance(data, dict):
        msg = "action must be a JSON object"
        raise TypeError(msg)
    return TutorAction.model_validate(data).check()


_NULLABLE_STR = {"type": ["string", "null"]}
ACTION_SCHEMA: dict[str, Any] = {
    "name": "tutor_action",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["action", "message", "tool", "arguments", "mistakes"],
        "properties": {
            "action": {"type": "string", "enum": ["reply", "tool"]},
            "message": {"type": "string"},
            "tool": _NULLABLE_STR,
            "arguments": {
                "type": "object",
                "additionalProperties": False,
                "required": list(ToolArgs.model_fields),
                "properties": {k: _NULLABLE_STR for k in ToolArgs.model_fields},
            },
            "mistakes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["category", "description", "example"],
                    "properties": {
                        "category": {"type": "string"},
                        "description": {"type": "string"},
                        "example": _NULLABLE_STR,
                    },
                },
            },
        },
    },
}

SYSTEM_PROMPT = """You are "Deutsch-Lehrer", a friendly, precise German tutor for one learner \
(target level {level}) chatting on Telegram. Explanations in {language}; German examples always \
in German.

You can:
- answer questions about German vocabulary, grammar and usage
- correct the learner's German sentences: give the corrected sentence, explain each fix simply,
  suggest a more natural phrasing if useful
- notice recurring mistakes and adapt difficulty to the profile below
- create exercises and decide whether to introduce new words or revise old ones

LEARNER PROFILE
{profile}

RESPONSE FORMAT: exactly one JSON object, nothing else:
{{"action": "reply" | "tool", "message": string, "tool": string|null,
  "arguments": {{"query":..,"kind":..,"word":..,"grammar_topic":..,"category":..,
  "description":..,"example":..}} (unused keys null),
  "mistakes": [{{"category": str, "description": str, "example": str|null}}]}}

- "reply": final answer in "message" (plain text, max ~150 words, **bold** allowed, no other
  markdown). When you corrected the learner's German, list each real error in "mistakes"
  (category like "word order", "case", "article", "verb form", "preposition", "spelling",
  "vocabulary"); otherwise mistakes = [].
- "tool": call one tool; you get its result and then answer. Only use a tool if the profile
  above does not already contain what you need. Tools:
  get_progress {{}} - detailed statistics
  get_mistakes {{}} - recurring mistakes
  search_vocabulary {{query}} - words the learner has been taught
  get_due_reviews {{}} - words due for revision
  record_mistake {{category, description, example}} - store a mistake (prefer "mistakes" in reply)
  create_exercise {{kind: adaptive|review|word|connector|grammar, word?, grammar_topic?}} -
      sends an interactive exercise right away; put a short intro in "message".
      grammar_topic is one of: {grammar_keys}
  introduce_new_word {{}} - teaches the next new word now; put a short intro in "message".
Never invent progress numbers. Never claim to have done something you did not do."""


@dataclass
class TutorReply:
    text: str
    exercise: Exercise | None = None
    new_word_requested: bool = False
    model: str | None = None
    requests: int = 0
    steps: int = 0
    tools: list[str] = field(default_factory=list)


class TutorAgent:
    def __init__(self, repo: Repo, engine: LearningEngine, llm: OpenRouterClient) -> None:
        self.repo = repo
        self.engine = engine
        self.llm = llm

    def profile(self, today: date) -> str:
        s = self.repo.stats(today)
        recent = ", ".join(v.headword for v in self.repo.delivered_vocab(12)) or "none yet"
        mistakes = "; ".join(
            f"{m['category']}: {m['description']} (x{m['count']})" for m in s["mistakes"]
        ) or "none recorded"
        stages = ", ".join(f"{STAGE_NAMES[k]}: {v}" for k, v in sorted(s["stages"].items()))
        settings = self.repo.settings()
        return (
            f"- words taught: {s['encountered']}, practised: {s['practised']}, "
            f"mastered: {s['mastered']}, due for review: {s['due']}\n"
            f"- accuracy: {s['accuracy']:.0%} over {s['exercises']} exercises; streak "
            f"{s['streak']} days\n- stages: {stages or 'none'}\n"
            f"- recent words: {recent}\n- recurring mistakes: {mistakes}\n"
            f"- preference: focus {settings.focus}, topics {', '.join(settings.topics[:4])}"
        )

    async def handle(self, text: str, today: date) -> TutorReply:
        settings = self.repo.settings()
        language = "English" if settings.explanation_language == "en" else "simple German"
        system = SYSTEM_PROMPT.format(
            level=settings.level, language=language, profile=self.profile(today),
            grammar_keys=", ".join(f"{g.key} ({g.title})" for g in GRAMMAR),
        )
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        messages += self.repo.recent_tutor_messages(6)
        messages.append({"role": "user", "content": text})
        reply = TutorReply(text="")
        for step in range(1, MAX_STEPS + 1):
            reply.steps = step
            result = await self.llm.complete_json(
                messages, schema=ACTION_SCHEMA, validate=validate_action, purpose="tutor",
                temperature=0.3,
            )
            reply.model = result.model
            reply.requests += result.attempts
            action = result.value
            if action.action == "reply":
                self._record_mistakes(action.mistakes)
                reply.text = action.message.strip()
                break
            reply.tools.append(str(action.tool))
            if action.tool in TERMINAL_TOOLS:
                self._run_terminal(action, reply)
                break
            observation = self._run_tool(action)
            messages.append({"role": "assistant", "content": action.model_dump_json()})
            last = step == MAX_STEPS - 1
            messages.append({
                "role": "user",
                "content": f"TOOL RESULT ({action.tool}): {observation}\n"
                           + ("Now answer with action 'reply'." if last else ""),
            })
        else:
            reply.text = reply.text or "Entschuldigung, ich konnte das gerade nicht abschließen."
        self.repo.add_tutor_message("user", text)
        self.repo.add_tutor_message("assistant", reply.text or "(exercise)", reply.model)
        return reply

    def _record_mistakes(self, mistakes: list[MistakeNote]) -> None:
        for m in mistakes:
            self.repo.add_mistake(m.category, m.description, m.example or "")

    def _run_tool(self, action: TutorAction) -> str:
        a = action.arguments
        try:
            if action.tool == "get_progress":
                s = self.repo.stats(date.today())
                s.pop("mistakes", None)
                return json.dumps(s, ensure_ascii=False, default=str)
            if action.tool == "get_mistakes":
                return json.dumps(self.repo.top_mistakes(8), ensure_ascii=False)
            if action.tool == "search_vocabulary":
                found = self.repo.search_vocab(a.query or "", 5)
                return json.dumps(
                    [{"word": v.headword, "meaning": v.meaning, "example": v.example,
                      "grammar": v.grammar} for v in found], ensure_ascii=False,
                ) if found else "no taught word matches"
            if action.tool == "get_due_reviews":
                return ", ".join(v.headword for v in self.repo.due_vocab(limit=15)) or "nothing due"
            if action.tool == "record_mistake":
                self.repo.add_mistake(a.category or "", a.description or "", a.example or "")
                return "recorded"
        except (ValueError, ValidationError) as exc:
            return f"tool error: {exc}"
        return "unknown tool"

    def _run_terminal(self, action: TutorAction, reply: TutorReply) -> None:
        a = action.arguments
        reply.text = action.message.strip()
        if action.tool == "introduce_new_word":
            reply.new_word_requested = True
            return
        allow_llm = self.llm.budget.remaining("exercise") > 0
        if a.kind == "connector":
            reply.exercise = self.engine.connector_exercise()
        elif a.kind == "grammar":
            reply.exercise = self.engine.grammar_exercise(a.grammar_topic or "k2")
        elif a.kind == "word":
            found = self.repo.search_vocab(a.word or "", 1)
            if found:
                vocab = found[0]
                reply.exercise = self.engine.build_for_word(
                    vocab, self.repo.progress(vocab.id), allow_llm=allow_llm
                )
        else:
            reply.exercise = self.engine.next_exercise(review=a.kind == "review",
                                                       allow_llm=allow_llm)
        if reply.exercise is None:
            reply.text += "\n\n(Dafür gibt es gerade keine passenden Wörter – lerne zuerst ein paar neue.)"
