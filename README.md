# Deutsch-Lehrer

A personal German B2 tutor on Telegram. It sends practical B2 vocabulary through
the day, teaches each word before testing it, schedules reviews with FSRS, and
answers questions or corrects sentences through free OpenRouter models. It runs
24/7 on one free cloud VM using long polling (no webhooks, no open ports).

## What it does

- **Vocabulary notifications:** 20 new B2 words or expressions per day (default),
  one every 30 minutes between 08:00 and 17:30 Europe/Berlin (DST-aware). Each
  word is sent at most once and the history survives restarts. Slots missed during
  downtime are skipped, so there are no bursts. Buttons: 🔊 Aussprache,
  📖 Mehr erfahren, ✅ Verstanden, 🔁 Wiederholen, ⭐ Speichern.
- **Teach before test:** each word moves through stages A Introduction, B Recognition
  (multiple choice), C Guided practice (cloze, article, matching), D Active recall
  (typed, with hint), E Application (own sentence, corrected by the AI) and
  F Consolidated. A word advances only on correct answers at its own level; seeing
  it again does not count. Stages A–D never call the LLM.
- **Menu:** 📚 Wortschatz · 🃏 Smart Flashcards · 🔗 Konnektoren · 📝 Grammatik ·
  💬 KI-Lehrer · 🎯 Übungen · 🔄 Wiederholung · 📊 Fortschritt ·
  ⭐ Gespeicherte Wörter · ⚙️ Einstellungen.
  Commands: `/start /learn /review /today /progress /settings /pause /resume /help`.
- **AI tutor:** any free text goes to the tutor. It answers questions, corrects
  sentences, records recurring mistakes and can start exercises or introduce a new
  word. It returns one validated JSON action per step (max 3 steps, usually 1
  request). It has typed tools only: no SQL, shell or code.
- **Settings in Telegram:** words per day (10/15/20/30), interval (15/30/45/60),
  learning hours, timezone, level (B1/B2/C1), topics, explanation language,
  vocabulary/grammar focus, pause, and a daily review reminder. Changes apply at the
  next 30-second scheduler tick; no restart is needed.
- **Pronunciation:** edge-tts (Microsoft read-aloud voice) with gTTS as fallback.
  Both are free, need no key, and run on x86 and ARM. Audio is cached per word. If
  both fail, the bot says so instead of sending a broken file.

## LLM: OpenRouter, free models only

- Every request names exactly one model. The client-side fallback chain is
  `LLM_MODEL` followed by `LLM_FALLBACK_MODELS`. OpenRouter's `models` array,
  routers and `~` aliases are never used.
- The bot refuses to start if any model does not end in `:free`, unless
  `ALLOW_PAID_MODELS=true`. Aliases and routers are refused even then. Keys that
  don't start with `sk-or-` are refused before anything is sent.
- On 429, 5xx, timeout, provider 400 or 404 it moves to the next model. On 401, 402
  or 403 it stops everything. It respects `Retry-After`; otherwise it uses
  exponential backoff with jitter. Each request also has a hard wall-clock
  deadline, because OpenRouter can keep a connection open without ever finishing.
- Structured output tries JSON schema first, then JSON mode, then a "JSON only"
  prompt. Output is always validated with Pydantic; invalid output is discarded
  and logged.
- **Daily budget:** every request is counted in SQLite (`LLM_DAILY_REQUEST_BUDGET`,
  per UTC day, matching OpenRouter's reset). `LLM_GENERATION_RESERVE` is kept for
  vocabulary generation. "Mehr erfahren" explanations are cached per word. When the
  budget is used up, the bot says so politely and every non-LLM feature keeps
  working.
- **Reserve:** a validated stock of unseen words, at least two days' worth, is
  refilled in the background in batches of 6. Notifications continue during
  outages.
- The producing model is stored for every word, explanation, correction and tutor
  reply.

Re-test the current free models (5 requests):

```bash
uv run deutsch-lehrer-bot check-models
```

## Local development (Windows or Linux)

```bash
uv sync
cp .env.example .env            # fill in the tokens; never commit .env
uv run deutsch-lehrer-bot migrate
uv run deutsch-lehrer-bot run --dev   # with TELEGRAM_DEV_BOT_TOKEN set
uv run pytest
uv run ruff check .
```

Other commands: `status` (reserve, deliveries, budget), `refill --batches N`,
`backup`, `import-gva PATH`.

Only one process may poll a bot. A lock file in `data/` makes a second local
instance exit with code 3. Across machines, Telegram itself returns
**409 Conflict**; the bot then logs this and stops. Test locally with a separate
dev bot (create one with @BotFather and set `TELEGRAM_DEV_BOT_TOKEN`), never with
the bot the VM is running.

### Importing German-Vocab-App history

```bash
uv run deutsch-lehrer-bot import-gva "C:/HUSSAIN/Job Huting/Project/New folder/data/vocabulary.db"
```

Delivered words are stored as already seen (never sent again); unsent queued words
go into the reserve. The import is idempotent. Running it again also marks words
that German-Vocab-App has delivered since the last run, so nothing is repeated.

## Data and safety

- One SQLite file, `data/learner_memory.sqlite3`, shared with the legacy tutor
  and Mini App tables, which are never modified. The tutor tracks its own schema in
  `app_schema_migrations` and backs up the whole database before every migration
  (`data/backups/`).
- Only `TELEGRAM_ALLOWED_USER_ID` in a private chat is served; every other update
  is dropped silently.
- Tokens and keys are never logged. A redaction filter masks Telegram tokens and
  OpenRouter keys, and HTTP client request logs are silenced.
- `.env`, databases, backups, logs and caches are git-ignored.

## Deployment on a free VM

Any Ubuntu 22.04/24.04 or Debian 12 VM works, x86_64 or ARM64. Examples: Oracle
Cloud Always Free (Ampere A1 ARM, or VM.Standard.E2.1.Micro), or a Google Cloud
e2-micro in us-west1, us-central1 or us-east1. The bot needs about 150 MB of RAM.
No inbound ports are needed besides SSH.

### 1. Create the VM

1. Create an Ubuntu 24.04 instance on the free tier and add your SSH public key.
2. Keep only SSH (22) open in the firewall or security list. Long polling needs no
   inbound ports.

### 2. Get the code onto the VM

Either push this repository to a **private** GitHub repo and clone it:

```bash
ssh ubuntu@VM_IP
sudo git clone https://github.com/<you>/Deutsch-Lehrer.git /opt/deutsch-lehrer
```

or copy it from your PC (from the project folder, Git Bash/WSL):

```bash
rsync -av --exclude .venv --exclude data --exclude .env --exclude node_modules \
  ./ ubuntu@VM_IP:/tmp/deutsch-lehrer/
ssh ubuntu@VM_IP 'sudo mv /tmp/deutsch-lehrer /opt/deutsch-lehrer'
```

### 3. Copy `.env` safely (never commit it)

```bash
scp .env ubuntu@VM_IP:/tmp/dl.env
ssh ubuntu@VM_IP 'sudo install -m 600 /tmp/dl.env /opt/deutsch-lehrer/.env && shred -u /tmp/dl.env'
```

### 4. Move your learner database (keeps all history)

On your PC, **stop the local bot first**, then make a consistent copy:

```bash
uv run deutsch-lehrer-bot backup        # prints data/backups/learner_memory_manual_<time>.sqlite3
scp data/backups/learner_memory_manual_<time>.sqlite3 ubuntu@VM_IP:/tmp/learner.sqlite3
ssh ubuntu@VM_IP 'sudo mkdir -p /opt/deutsch-lehrer/data && sudo install -m 600 /tmp/learner.sqlite3 /opt/deutsch-lehrer/data/learner_memory.sqlite3 && rm /tmp/learner.sqlite3'
```

Copy only the backup file, never the live `.sqlite3` together with its `-wal`/`-shm` files.

### 5. Set up and start

```bash
ssh ubuntu@VM_IP
sudo bash /opt/deutsch-lehrer/deploy/setup.sh   # uv, Python, deps, user, systemd, backups
sudo systemctl start deutsch-lehrer
journalctl -u deutsch-lehrer -f                 # look for "Bot @... ready"
```

`setup.sh` creates the non-root `deutsch` user, installs uv and Python inside
`/opt/deutsch-lehrer`, runs `uv sync --frozen --no-dev` and the migration, adds a
1 GB swap file on small VMs, and enables the service (restart on failure, start
on boot) and the daily backup timer (02:30, keeps the last 7, in
`data/backups/daily`).

### Operations

```bash
sudo systemctl status deutsch-lehrer
journalctl -u deutsch-lehrer --since today
sudo -u deutsch bash -c 'cd /opt/deutsch-lehrer && .venv/bin/deutsch-lehrer-bot status'
```

**Update to a new version**

```bash
cd /opt/deutsch-lehrer
sudo -u deutsch git pull            # or rsync the new code as in step 2
sudo bash deploy/setup.sh           # re-syncs dependencies, migrates (with backup)
sudo systemctl restart deutsch-lehrer
```

**Restore a backup**

```bash
sudo systemctl stop deutsch-lehrer
cd /opt/deutsch-lehrer/data
sudo -u deutsch cp learner_memory.sqlite3 learner_memory.before_restore.sqlite3
gunzip -c backups/daily/learner_memory_<stamp>.sqlite3.gz | sudo -u deutsch tee learner_memory.sqlite3 >/dev/null
sudo rm -f learner_memory.sqlite3-wal learner_memory.sqlite3-shm
sudo systemctl start deutsch-lehrer
```

## Legacy components

The earlier exercise-centric tutor (`deutsch_lehrer.agent`, `tools`, `memory`,
`bot.handlers`, entry point `deutsch-lehrer-legacy-bot`) and the Mini App API and
React frontend (`api/`, `frontend/`) are kept but are not used by the Telegram
tutor. See [docs/legacy-mini-app.md](docs/legacy-mini-app.md).
