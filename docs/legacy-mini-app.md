# Legacy: Telegram Mini App and exercise tutor

Moved from the README in Phase 1. The Mini App is out of scope for Phase 1; its
implementation (schema v5-v7 migrations) is not in the working tree, although the
live database was already migrated to v7 by it.

> **Outdated since Phase 2.** `frontend/` is now the Lernwerk Mini App, which talks to
> the new API (`deutsch-lehrer-api`, `src/deutsch_lehrer/miniapp/`); see the README.
> The old API below runs only as `deutsch-lehrer-legacy-api`, and the old frontend it
> served has been removed. This page is kept for history.

## Telegram Mini App

The React/TypeScript Mini App is in `frontend/`. It uses the authenticated
FastAPI contracts and the same autonomous tutor, learning service, SQLite
memory and FSRS review state as the Telegram bot. The interface includes the
dashboard, agent-selected activities, flashcard reveal, graded exercises,
reviews, tutor conversation, profile, themes and responsive navigation.

### Standalone local application

The standalone app runs at `http://127.0.0.1:8000`; FastAPI serves the built
React frontend and the API from the same loopback-only process. Build the
frontend when its source changes, then start the API from the repository root:

```powershell
uv sync
Set-Location frontend
npm ci
npm run build
Set-Location ..
uv run deutsch-lehrer-api
```

On first launch, create a local password of 14–128 characters. The password
verifier uses scrypt and is stored in the local SQLite database; the raw
password is not persisted. Local sessions expire after four hours, and five
failed attempts trigger a five-minute lock. Local authentication is restricted
to loopback requests and rejects forwarded traffic. It maps to the existing
single authorized learner and does not create a separate profile.

The existing Telegram Mini App sign-in remains available through verified
Telegram `initData`; local password authentication does not bypass or weaken
that path. The Telegram bot continues to use the same tutor, learning service,
SQLite database, and learner identity.

For frontend development with Vite, use a second terminal:

```powershell
Set-Location frontend
npm ci
npm run dev
```

Vite serves `http://127.0.0.1:5173` and proxies `/v1` requests to FastAPI.
The API health check is `http://127.0.0.1:8000/health`. UI tests use mocked
API responses and temporary databases; they do not access the production
learner database.

For a production frontend bundle, run `npm run build` in `frontend/`; Vite
writes the assets into `src/deutsch_lehrer/api/static/`, which FastAPI serves
at `/` when present. To launch the app inside Telegram, `TELEGRAM_MINI_APP_URL`
must be a trusted HTTPS URL reachable by Telegram. The API intentionally
remains loopback-only in this phase, and no tunnel, public deployment or
LLM gateway exposure is configured. Do not point Telegram at the local HTTP
development URL.

### Authentication, data and coordinated upgrades

Local password setup and login are available only from loopback. The API
verifies Telegram `initData` signatures, age, replay status and the configured
`TELEGRAM_ALLOWED_USER_ID` for Mini App sessions. Both methods issue opaque
bearer tokens and store only token hashes. The frontend keeps the active token
in session storage. Never log or send `initData`, passwords, bearer tokens,
bot credentials or LLM settings to third parties.

Graded exercises do not include answer fields. Flashcard answers are returned
only after an explicit reveal. Exercise revisions and idempotency keys protect
against stale submissions and duplicate evaluations. Both the bot and API
share the SQLite database and schema v7 migration. Before applying a schema
migration to production data, stop both processes, make and verify a SQLite
backup, then upgrade and restart the bot and API from the same code version.
No public deployment or tunnel is used.

### Checks

```powershell
uv run pytest
uv run ruff check .
Set-Location frontend
npm test
npm run build
```
