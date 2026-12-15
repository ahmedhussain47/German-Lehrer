# Deutsch-Lehrer

A personal German B2 learning system, initially designed for a single Telegram
user.

## Development setup

The project uses Python 3.11 and uv:

```powershell
uv sync
Copy-Item .env.example .env
```

Set `TELEGRAM_BOT_TOKEN` in `.env` before connecting a bot. Local SQLite
databases belong in `data/` and are excluded from Git.

## Learning content

Flashcard domain models and review ratings are defined in
`src/deutsch_lehrer/learning/models.py`. JSON content is loaded and validated
with `load_flashcards` from `src/deutsch_lehrer/content/loader.py`; the
12-card UTF-8 sample set is in `src/deutsch_lehrer/content/sample_flashcards.json`.
`LearningSettings` accepts a non-negative daily new-card limit and category
shares that sum to 1.0. Learning progress and scheduling are not part of these
content models.

Run the test suite and lint checks with:

```powershell
uv run pytest
uv run ruff check .
```

## Tutor agent core

The provider-independent tutor loop lives in `src/deutsch_lehrer/agent/`.
It accepts learner-message and scheduled triggers, uses registered typed tools,
and loads/saves bounded conversation context through the
`MemoryInterface`. `MockLLMProvider` supports deterministic orchestration tests.
The OmniRoute Chat Completions adapter uses the official asynchronous OpenAI
SDK. `SQLiteMemory` persists conversations, learner evidence, and model usage;
periodic Telegram notification scheduling is not included yet.

The SQLite backend defaults to `data/learner_memory.sqlite3`. It stores
observations separately from inferred proficiency estimates, records
exercise/answer/correction evidence, tracks recurring mistakes and evidence-
based topic mastery, and retains per-request model usage and latency (including
reasoning-token counts when reported). Context loading limits recent messages
and retrieves a bounded set of history relevant to the incoming message rather
than loading the full database.

The CLI registers nine learner tools from `src/deutsch_lehrer/tools/domain.py`.
They retrieve learner context, history, mistakes, due reviews, and statistics;
save generated exercises; record evaluations; update evidence-based proficiency;
and schedule reviews with FSRS. Review prompts omit answer and explanation
fields. Evaluation attempts use UUID idempotency keys, and duplicate exercise
prompts are rejected per learner. Proficiency updates require at least three
distinct evaluations for the exact skill topic and derive levels from the
recorded exercise CEFR levels and scores rather than accepting a model-asserted
level. Review scheduling persists FSRS state using the learner's explicit
Again/Hard/Good/Easy rating; background notifications are not implemented.

`ExecutionPolicy` bounds steps, tool calls, output tokens per request, reported
total tokens, context messages, and elapsed execution time. The provider
adapter must report token usage; total usage is checked after each response, so
the final provider request can exceed the remaining total-token budget by its
reported prompt-token usage. Exact pre-request billing caps require
provider-specific token counting and are not implemented.

## Testing conversations with OmniRoute

Copy `.env.example` to `.env`, then set `LLM_API_KEY` to the key issued by your
OmniRoute gateway and `LLM_MODEL` to a model available through that gateway.
`LLM_BASE_URL` defaults to `http://localhost:20128/v1`. The gateway key is used;
no separate OpenAI subscription or OpenAI API key is required.

Start a terminal conversation with:

```powershell
uv run deutsch-lehrer
```

The CLI stores learner memory in `data/learner_memory.sqlite3`, so conversation
context persists across restarts. Type `/quit` or `/exit` to end the session.

## Telegram bot

The asynchronous Telegram bot reuses the tutor, SQLite memory, and registered
learning tools. It accepts updates only from `TELEGRAM_ALLOWED_USER_ID` in a
private chat. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_ID` in the
ignored project-root `.env` file; both Telegram settings are read directly from
that file. Keep the existing `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`
settings there for OmniRoute.

From the project root, install/sync dependencies and start polling:

```powershell
uv sync
uv run deutsch-lehrer-bot
```

The bot persists the active exercise, Telegram message ID, interaction state,
and notification pause preference in the SQLite database. `/pause` and
`/resume` record the preference, but periodic notifications are not implemented.
