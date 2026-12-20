# Deutsch-Lehrer

A personal German B2 tutor on Telegram. It sends practical B2 vocabulary through
the day, teaches each word before testing it, schedules reviews with FSRS, and
answers questions or corrects sentences through free AI models (Gemini free tier,
then OpenRouter `:free`). **Lernwerk**, a Telegram Mini App, adds a lesson path,
animated flashcards and stats on the same learning data. The bot runs 24/7 on one
free cloud VM using long polling (no webhooks); only the Mini App API needs
ports 80/443, behind Caddy.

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
  Commands: `/start /learn /review /today /progress /settings /pause /resume /app /help`.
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

## AI providers: free tiers only

Requests go through a fixed chain, set by `LLM_PROVIDER_CHAIN`
(default `gemini,github,openrouter`). Each provider has its own key, models,
timeouts, retries and daily budget in `.env`. A provider without a key is skipped
with one log line at startup; nothing crashes.

| Provider | Endpoint | Key | Notes |
|---|---|---|---|
| Gemini (Google AI Studio) | `generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` | `gemini-3.8-flash`, then `gemini-3.5-flash-lite`. Free tier; limits are per model and shown at aistudio.google.com/rate-limit. |
| GitHub Models | `models.github.ai/inference` | `GITHUB_MODELS_TOKEN` | **GitHub retired GitHub Models on 2026-07-30.** Kept configurable, but it is skipped when no token is set. |
| OpenRouter | `openrouter.ai/api/v1` | `LLM_API_KEY` | `:free` models only. |

> **Stay free.**
> - Never link a billing account to the Google AI Studio / Cloud project that owns
>   `GEMINI_API_KEY`. Without billing, Google cannot charge; with billing, the same
>   key becomes paid. Note that on the free tier Google may use prompts to improve
>   its products: send no personal data.
> - Never opt in to paid GitHub Models usage. If you ever use a GitHub token, make it a
>   fine-grained PAT with only `models: read`.
> - On OpenRouter keep only `:free` models; the bot refuses others unless
>   `ALLOW_PAID_MODELS=true`.

- Every request names exactly one provider and one model. Routers, `~` aliases and
  OpenRouter's `models` array are never used; the bot refuses to start if
  configured.
- Keys that look like another provider's key are refused before anything is sent.
- **Failover:** 429, 5xx, timeouts and unavailable models move on to the next model,
  then the next provider. A "per day" quota marks only that model (Gemini) or
  provider as exhausted until the next UTC day. 401/402/403 skips that provider
  (logged as a warning) and tries the next one. `Retry-After` and Gemini's `retryDelay` are respected; otherwise
  exponential backoff with jitter. Every request has a hard wall-clock deadline.
- Structured output tries JSON schema first, then JSON mode, then a "JSON only"
  prompt. Output is always validated with Pydantic; invalid output is discarded.
- **Daily budgets:** every request is counted in SQLite per provider and per UTC
  day (`GEMINI_DAILY_REQUEST_BUDGET`, `LLM_DAILY_REQUEST_BUDGET`, …). Each
  provider keeps a generation reserve for vocabulary. "Mehr erfahren"
  explanations are cached per word. When every budget is used up, the bot says so
  politely and everything without AI keeps working.
- **Reserve:** a validated stock of unseen words, at least two days' worth, is
  refilled in the background in batches of 6. Notifications continue during
  outages.
- The producing `provider:model` is stored for every word, explanation, correction
  and tutor reply.

Test each configured provider with one tiny request per model:

```bash
uv run deutsch-lehrer-bot check-models
uv run deutsch-lehrer-bot status     # requests used today, per provider and model
```

## Lernwerk Mini App

An original lesson-path app inside Telegram (`frontend/`, React + Vite + motion,
API in `src/deutsch_lehrer/miniapp/`). The bot and the app share one engine and one
SQLite database (WAL mode), so FSRS, stages, saved words, settings, streak and XP
are the same in both.

- **Path:** 10 units (topic units, connectors, grammar). Each lesson is locked,
  current or completed, based on recorded answers.
- **Lessons:** 8–12 exercises: word intro, multiple choice both ways, articles,
  cloze, word bank, pairs, connectors, listening, typed recall (tolerates small
  typos and `ae/oe/ue/ss`), and an AI-corrected sentence (the only exercise that
  uses AI). Feedback is instant; mistakes come back later in the lesson; a summary
  closes it.
- **Motivation:** XP, daily goal, streak in Europe/Berlin with one freeze per ISO
  week, optional hearts (off by default).
- **Flashcards:** 3D flip; swipe left = Nochmal, right = Gut, up = Leicht; buttons
  for all four ratings; visible stack; undo; haptics.
- **Screens:** path, lesson, review, saved words with search, profile and stats,
  settings (synced with the bot).
- **Animations** use only `transform`/`opacity`, follow `prefers-reduced-motion`,
  and can be turned off in settings.
- **Telegram:** theme colors, MainButton, BackButton, haptics, `expand()`. The bot
  sets a "Lernen" menu button and has an `/app` command.

**Security.** Every API request carries Telegram's signed `initData`
(`Authorization: tma …`). The API checks the HMAC with the bot token, rejects an
`auth_date` older than `MINIAPP_INIT_DATA_MAX_AGE_SECONDS`, and serves only
`TELEGRAM_ALLOWED_USER_ID`; it never trusts a user ID sent by the page. CORS allows
exactly `MINIAPP_ORIGIN`. Requests, AI calls and failed logins are rate-limited.
The frontend bundle contains only the API's public URL.

**Run locally (dev mode, no Telegram).** Dev mode accepts a fake login and only
starts on 127.0.0.1 with a localhost origin:

```bash
# terminal 1 (API on 127.0.0.1:8000)
MINIAPP_DEV_MODE=true MINIAPP_ORIGIN=http://127.0.0.1:5173 uv run deutsch-lehrer-api
# terminal 2 (Vite proxies /api to the API)
cd frontend && npm install && npm run dev      # http://127.0.0.1:5173
npm test && npm run build
```

Use a copy of the database for experiments (`DATABASE_PATH=...`), so test answers
do not end up in your real progress.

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
`backup`, `import-gva PATH`, and `import-words FILE.json` for your own word lists
(JSON array of vocabulary items, each needing an example sentence and translation; `"saved": true` stars a word). Imported
words count as already seen: they go straight into flashcards, lessons and practice and are never sent again as new words.
Keep personal lists in `data/imports/` (git-ignored).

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
- Tokens and keys are never logged. A redaction filter masks the configured
  secrets plus anything shaped like a Telegram, OpenRouter, Gemini or GitHub token
  or Telegram `initData`, and HTTP client request logs are silenced.
- `.env`, databases, backups, logs and caches are git-ignored.

## Running everything on your Windows PC (no VM)

The PC must stay on and awake. `deploy\windows\run-all.ps1` runs the bot, the
Mini App API (127.0.0.1:8000) and Caddy (serving the built page and `/api`), and
restarts whatever crashes. Logs go to `data\logs\`; the current Mini App address
is in `data\logs\supervisor.log` and `data\run\miniapp-url.txt`.

**Default: Cloudflare quick tunnel** (no router access needed, no open ports).
The user lifted the "no tunnels" rule for the Mini App only.

```powershell
winget install CaddyServer.Caddy Cloudflare.cloudflared
cd frontend; npm run build; cd ..                # again after frontend changes
powershell -ExecutionPolicy Bypass -File deploy\windows\run-all.ps1
deploy\windows\install-autostart.ps1              # optional: start at logon
deploy\windows\stop-all.ps1                       # stop everything
```

- The `https://<words>.trycloudflare.com` address changes every time the tunnel
  restarts. The supervisor then restarts the API and bot with the new address, and
  the bot updates its "Lernen" menu button, so `/app` and the button keep working.
  A link set in BotFather would go stale, so don't set one in this mode.
- Every 5 minutes it checks `/api/health` through the tunnel and reconnects after
  three failures.
- Cloudflare terminates HTTPS and can see the traffic. Quick tunnels are free but
  come with no uptime guarantee. Access is still limited to your Telegram account
  by the signed `initData`.

**Alternative: DuckDNS + router port forwarding** (`run-all.ps1 -Mode duckdns`).
Put `DUCKDNS_DOMAIN` and `DUCKDNS_TOKEN` in `.env`, forward TCP 80/443 to this PC,
and run `deploy\windows\open-firewall.ps1` once as Administrator. Caddy then gets
a Let's Encrypt certificate for `<name>.duckdns.org`. That address never changes,
so you can also set it in BotFather.

## Deployment on a free VM

Any Ubuntu 22.04/24.04 or Debian 12 VM works, x86_64 or ARM64. Examples: Oracle
Cloud Always Free (Ampere A1 ARM, or VM.Standard.E2.1.Micro), or a Google Cloud
e2-micro in us-west1, us-central1 or us-east1. The bot needs about 150 MB of RAM,
the Mini App API about 100 MB more. The bot needs no inbound ports besides SSH;
the Mini App adds 80 and 443 for Caddy, nothing else.

### 1. Create the VM

1. Create an Ubuntu 24.04 instance on the free tier and add your SSH public key.
2. In the cloud firewall or security list, open SSH (22), and for the Mini App
   also TCP 80 and 443. Nothing else. (Oracle: add ingress rules for 80/443 to
   the subnet's security list; `setup.sh` handles ufw on the VM itself.)

### 2. Get the code onto the VM

Either clone it from GitHub (the repository holds no secrets):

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

### 6. Mini App: DuckDNS, Caddy, GitHub Pages, BotFather

1. **DuckDNS (free):** sign in at duckdns.org, create a name such as `lernwerk`,
   and point it at the VM's public IP. Keep the token private.
2. **On the VM**, rerun setup with the name. It enables ufw (SSH, 80, 443 only),
   installs Caddy with automatic HTTPS, the DuckDNS updater timer and the API
   service (bound to 127.0.0.1:8000):

   ```bash
   sudo MINIAPP_DOMAIN=lernwerk.duckdns.org bash /opt/deutsch-lehrer/deploy/setup.sh
   sudo nano /etc/deutsch-lehrer/duckdns.conf      # paste DUCKDNS_TOKEN (file is root-only)
   ```

3. **In `/opt/deutsch-lehrer/.env`** set:

   ```ini
   TELEGRAM_MINI_APP_URL=https://<github-user>.github.io/<repo>/
   MINIAPP_ORIGIN=https://<github-user>.github.io
   ```

   then `sudo systemctl start deutsch-lehrer-api && sudo systemctl restart deutsch-lehrer`
   and check `curl https://lernwerk.duckdns.org/api/health` → `{"status":"ok"}`.
4. **GitHub Pages:** in the repository settings choose Pages → Source "GitHub
   Actions", and add the Actions variable `MINIAPP_API_URL=https://lernwerk.duckdns.org`.
   The workflow `.github/workflows/pages.yml` tests, builds and publishes
   `frontend/` on every push to `main` that touches it (or run it by hand). To keep
   the source private, push only the workflow and `frontend/` to a separate public
   repository instead. Pages always needs a public repo on a free account.
5. **BotFather:** `/mybots` → your bot → Bot Settings → Configure Mini App → Enable,
   with the Pages URL. The bot sets its own "Lernen" menu button and `/app` once
   `TELEGRAM_MINI_APP_URL` is set.

### Operations

```bash
sudo systemctl status deutsch-lehrer deutsch-lehrer-api caddy
journalctl -u deutsch-lehrer --since today          # bot
journalctl -u deutsch-lehrer-api --since today      # Mini App API
journalctl -u caddy --since today                   # certificates
sudo tail -f /var/log/caddy/deutsch-lehrer.log      # HTTP access log (no auth headers)
journalctl -u deutsch-lehrer-duckdns --since today  # DNS updates
sudo ufw status verbose
sudo -u deutsch bash -c 'cd /opt/deutsch-lehrer && .venv/bin/deutsch-lehrer-bot status'
```

**Update to a new version**

```bash
cd /opt/deutsch-lehrer
sudo -u deutsch git pull            # or rsync the new code as in step 2
sudo bash deploy/setup.sh           # add MINIAPP_DOMAIN=... if you use the Mini App
sudo systemctl restart deutsch-lehrer deutsch-lehrer-api
```

**Roll back a bad update**

```bash
cd /opt/deutsch-lehrer
sudo -u deutsch git log --oneline -5           # pick the last good commit
sudo -u deutsch git checkout <commit>
sudo bash deploy/setup.sh
sudo systemctl restart deutsch-lehrer deutsch-lehrer-api
```

Migrations only add tables and columns, so older code still runs on a newer
database. If a migration itself went wrong, restore the backup it made
(`data/backups/`, see below). To roll back the frontend, run the Pages workflow
by hand on the older commit.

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
`bot.handlers`, entry point `deutsch-lehrer-legacy-bot`) and the first Mini App API
(`api/`, entry point `deutsch-lehrer-legacy-api`) are kept but not used. The old
frontend was replaced by Lernwerk. See [docs/legacy-mini-app.md](docs/legacy-mini-app.md).
