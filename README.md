# Reel Mind

[![CI](https://github.com/4LPH7/reel-mind/actions/workflows/ci.yml/badge.svg)](https://github.com/4LPH7/reel-mind/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**Local-first personal knowledge capture & intelligence engine.**

Turn your Instagram Saved graveyard, YouTube Shorts, web articles, and Telegram shares into a searchable **Obsidian knowledge graph**—with local transcription, keyframe vision fallback, hybrid search, grounded QA, and keyboard-driven triage. Zero subscriptions, zero scraping bans.

> **Full walkthroughs & platform setup:** see [docs/SETUP.md](docs/SETUP.md) and [docs/ROADMAP.md](docs/ROADMAP.md).

## Use it in 3 steps

1. **Install once** (needs [`uv`](https://docs.astral.sh/uv/) and `ffmpeg`):
   ```powershell
   git clone https://github.com/4LPH7/reel-mind.git
   cd reel-mind
   uv sync
   ```
2. **Start it:**
   ```powershell
   uv run reel-mind
   ```
   The first time, it asks a few questions (vault folder, LLM endpoint, Telegram bot). After that it checks everything, shows only what needs fixing, and keeps running in the system tray.
3. **Share links** (Reels, Shorts, articles) to your Telegram bot from your phone. Notes appear in your Obsidian vault.

Want it to start with Windows? Run `uv run reel-mind autostart install` once. Everything else is optional: `uv run reel-mind --help`.

---

## Architecture

```mermaid
flowchart LR
    T[Telegram Bot getUpdates] -->|durable update_id| DB[(SQLite WAL + FTS5 + Vectors)]
    A[Instagram saved_posts.json] --> DB
    B[Android Share -> POST /ingest] --> DB
    DW[Drop Folder .txt/.md/.url] --> DB

    DB -->|shared rate limit + lease| WK[Single-Worker ThreadPoolExecutor]
    WK -->|IG / YouTube| D[yt-dlp audio + thumb + caption]
    WK -->|Web Article| AR[SSRF-safe HTML Extractor]
    D --> E[faster-whisper small int8]
    E -->|transcript < 60 chars| V[ffmpeg 4 keyframes -> Vision LLM]
    E -->|transcript >= 60 chars| F[LLM Structured Extractor]
    V --> F
    AR --> F
    G[Top-60 vault/concepts/*.md + Feedback] --> F
    F -->|atomic os.replace| H[vault/reels/<id>.md]
    F --> I[vault/concepts/<Concept>.md + Base embed]
    H --> J[Obsidian 1.14+ Kanban & Web /dashboard]
```

---

## Key Features

- **Multi-Source Capture**:
  - **Instagram Backlog**: Official Meta Accounts Center `saved_posts.json` importer (zero DOM scraping or ban risk).
  - **Telegram Long-Polling**: Captures links shared from your phone while your PC sleeps (up to 24h server buffer) with durable SQLite `update_id` tracking, chat allowlists, captions, and reply-to-ack notes.
  - **Android Share Sheet**: FastAPI `POST /ingest` (`202 Accepted`) over LAN/Tailscale with `X-Webhook-Secret` verification.
  - **YouTube/Shorts, Web Articles & Drop Folder**: `SourceRegistry` supports YouTube/Shorts (`yt-dlp`), SSRF-guarded web articles (`HTMLParser`), and `./data/drop/` file watching.
- **Multimodal Understanding**: `faster-whisper` (`small`, `int8`, VAD enabled) with segment timestamps, plus automatic 4-frame `ffmpeg` vision OCR/summarization when speech `< 60` characters.
- **Structured Knowledge Graph**: Extracts `content_type`, `quality_score` (1–5 recommendation), `facts`, `techniques`, `tools`, cross-concept `relationships`, and timestamped `evidence`. Living concept pages aggregate facts/tools/edges alongside embedded `this.file` Obsidian Bases while preserving your own notes.
- **Hybrid Retrieval & Grounded QA**: Reciprocal Rank Fusion over SQLite FTS5, `local_hash` / OmniRoute vector embeddings, and graph edges (`reel-mind search`, `reel-mind related`, `reel-mind ask`).
- **Human-Controlled Triage & Feedback**: Obsidian frontmatter owns triage (`inbox | actionable | reference | archived | trash`) via `vault/triage.base` (`1.14+` Kanban + `1.9+` Cards) or the CSP-hardened `/dashboard` (`1`/`2`/`3`/`X`/`J`/`K`). Human edits sync back as explicit, reversible preferences (`reel-mind feedback`).
- **Reliable Operations**: Versioned SQLite migrations, worker leases + heartbeats, exponential backoff (`retry_wait`) + `dead_letter`, persisted `auth_paused`, `reel-mind init`, `reel-mind doctor`, Windows Task Scheduler `autostart`, Windows `tray` companion, and secret-free `backup`/`restore`.

---

## Prerequisites

- **Python 3.12 / 3.13** managed automatically by [`uv`](https://docs.astral.sh/uv/) (`.python-version` pins `3.12`)
- **`ffmpeg`** installed on `PATH`
- **Obsidian 1.9+** baseline (`Cards`/`Table` views), **Obsidian 1.14+** for drag-and-drop **Kanban** triage
- An OpenAI-compatible LLM endpoint (default configured for local **OmniRoute** at `http://127.0.0.1:20128/v1`)

---

## Manual Setup (advanced)

The 3 steps above do all of this for you. Use these when you want each step on its own:

```powershell
git clone https://github.com/4LPH7/reel-mind.git
cd reel-mind

# 1. Install dependencies into .venv (Python 3.12)
uv sync --extra dev

# 2. Run the setup wizard (writes config.yaml, .env, and vault/triage.base)
uv run reel-mind init

# 3. Verify ffmpeg, SQLite, vault permissions, and OmniRoute connectivity
uv run reel-mind doctor
```

> [!TIP]
> For large Instagram backlogs, export cookies from a **burner** Instagram account to `./data/ig_cookies.txt`, set `fetcher.cookies_file: "./data/ig_cookies.txt"` in `config.yaml`, and verify with `uv run reel-mind doctor --probe-ig`. See [docs/SETUP.md](docs/SETUP.md) for step-by-step instructions.

---

## Usage Guide

### 1. Import Backlog or Queue Single URLs

```powershell
# Import Meta Accounts Center saved_posts.json
uv run reel-mind import-export path\to\saved_posts.json

# Queue an Instagram Reel, YouTube Short, or Web Article
uv run reel-mind add "https://www.instagram.com/reel/C9SEsmYCx_M/" --note "try for homelab"
uv run reel-mind add "https://youtube.com/shorts/dQw4w9WgXcQ"
uv run reel-mind add "https://caddyserver.com/docs/quick-starts/reverse-proxy"

# Process queued items in controlled batches
uv run reel-mind process --limit 10
uv run reel-mind process --retry-failed
```

### 2. Run Always-On Service (Webhook + Dashboard + Telegram + Drop Watcher)

```powershell
# Local foreground server
uv run reel-mind run --host 127.0.0.1 --port 8787

# Or expose securely on your Tailscale IP for Android Share Sheet
uv run reel-mind run --host 100.x.y.z --port 8787

# Or launch with a Windows System Tray icon
uv run reel-mind tray --host 127.0.0.1 --port 8787

# Optional: register background startup on Windows login
uv run reel-mind autostart install
```

Open `http://127.0.0.1:8787/dashboard` in your browser and unlock with `REEL_MIND_WEBHOOK_SECRET` from `.env`:
- **Keyboard Triage**: `1` Actionable · `2` Reference · `3` Archive · `X` Trash · `J`/`K` Next/Prev
- **Queue Monitor**: Inspect live counts, retry failed jobs, resume auth, or prune trash.

### 3. Search, Ask Questions & Evolve Your Graph

```powershell
# Hybrid search (FTS5 + vector similarity + graph links)
uv run reel-mind search "docker reverse proxy"

# Grounded QA across saved sources with [shortcode] & timestamp citations
uv run reel-mind ask "What have I saved about securing local AI containers?"

# Discover related Reels/articles
uv run reel-mind related C9SEsmYCx_M

# Deduplicate, merge, rename, or inspect concept nodes
uv run reel-mind concepts list
uv run reel-mind concepts dedup --apply
uv run reel-mind concepts merge "AI Agent" "AI Agents"
uv run reel-mind concepts graph "Self-Hosting"
uv run reel-mind concepts refresh
```

### 4. Triage Maintenance, Feedback & Backups

```powershell
# Learn from your Obsidian frontmatter/concept edits (reversible)
uv run reel-mind feedback sync
uv run reel-mind feedback list
uv run reel-mind feedback undo <id>

# Non-destructive low quality_score inbox suggestions
uv run reel-mind review-low-signal --max-score 2

# Delete notes marked `status: trash` (+ orphaned thumbnails)
uv run reel-mind prune --dry-run
uv run reel-mind prune

# Reconcile deleted Obsidian files with SQLite
uv run reel-mind reconcile

# Secret-free SQLite-safe zip backup & restore
uv run reel-mind backup
uv run reel-mind restore data\backups\reel-mind-backup-YYYYMMDD-HHMMSS.zip --force
```

---

## Configuration Reference

`config.yaml` stores non-secret settings (merged with `.env` overrides):

| Section | Key Settings |
| --- | --- |
| `vault_dir`, `db_path`, `temp_dir` | Vault root (`./vault`), SQLite DB (`./data/state.db`), ephemeral audio dir |
| `fetcher` | Jittered delay (`3.5`–`6.5s`), retries, `cookies_file`, `cookies_from_browser` |
| `worker` | `lease_sec` (`300`), `max_job_retries` (`3`), exponential backoff (`30s`–`3600s`) |
| `whisper` | `model_size` (`small`), `device` (`auto`), `compute_type` (`int8`) |
| `vision_fallback` | `enabled`, `min_transcript_chars` (`60`), `frame_positions` |
| `llm` | `base_url` (`http://127.0.0.1:20128/v1`), `model`, `vision_model`, `max_injected_concepts` (`60`) |
| `embeddings` | `provider` (`auto` \| `omniroute` \| `local_hash`), `model`, `dims` (`384`) |
| `telegram` | `enabled`, `allowed_chat_ids`, `poll_timeout_sec`, `notify_on_complete` |
| `capture` | `allow_articles`, `drop_folder` (`./data/drop`), `drop_poll_sec` (`10.0`) |
| `taxonomy` | Allowed `categories`, `seed_concepts`, `concept_aliases` |

Secrets live exclusively in `.env` (gitignored; see [`.env.example`](.env.example)):
- `OMNIROUTE_BASE_URL`, `OMNIROUTE_API_KEY`, `OMNIROUTE_MODEL`, `OMNIROUTE_VISION_MODEL`
- `REEL_MIND_WEBHOOK_SECRET`
- `TELEGRAM_BOT_TOKEN`

---

## HTTP & Webhook Endpoints

All endpoints except `/health` and `/dashboard` require `X-Webhook-Secret: <REEL_MIND_WEBHOOK_SECRET>`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/dashboard` | Keyboard triage deck, queue monitor & QA UI (CSP-hardened) |
| `GET` | `/health` | Queue pending/retry counts, worker active flag, `auth_paused` state |
| `POST` | `/ingest` | Enqueue `{ "url": "...", "note": "..." }`; returns `202 Accepted` |
| `POST` | `/auth/resume` | Clear persisted `auth_paused` flag after cookie refresh |
| `GET` | `/reels/{shortcode}` | Check `ingest_status`, `error_code`, `retry_count`, and `note_path` |
| `GET` | `/search?q=...&mode=hybrid` | Hybrid (FTS5 + vector + graph) or `fts` search |
| `GET` | `/related/{shortcode}` | Discover semantically & graph-related items |
| `GET` | `/ask?q=...&limit=6` | Synthesize cited answer across saved knowledge |

---

## Project Structure

```text
reel-mind/
├── config.yaml                  # Non-secret pipeline, taxonomy, capture & LLM config
├── pyproject.toml               # uv / hatchling package metadata & dependencies
├── docs/
│   ├── SETUP.md                 # Full setup, Telegram, Share Sheet & troubleshooting guide
│   ├── ROADMAP.md               # Product vision & Phase 0-5 engineering roadmap
│   └── android-http-shortcuts-example.json
├── reel_mind/
│   ├── cli.py                   # CLI entrypoint (`reel-mind`)
│   ├── config.py                # Typed Pydantic settings + .env overrides
│   ├── notifications.py         # Unified log & throttled Telegram alerts
│   ├── capture/                 # SourceRegistry (IG/YouTube/Articles), Telegram & drop watcher
│   ├── ingest/                  # URL utils, saved_posts.json importer, FastAPI webhook
│   ├── pipeline/                # yt-dlp fetcher, article reader, Whisper, vision, classifier, runner
│   ├── knowledge/               # Concept dedup, merge/rename, dashboards & graph queries
│   ├── retrieval/               # local_hash/OmniRoute embeddings, hybrid search & ask QA
│   ├── intelligence/            # Reversible feedback loop & low-signal recommendations
│   ├── interfaces/              # CSP keyboard web dashboard & Windows tray companion
│   ├── ops/                     # init wizard, doctor, single-instance lock, autostart, backup
│   └── storage/                 # SQLite migrations, WAL/leases store, FTS5 & atomic vault writer
├── tests/                       # 62 offline unit, integration & E2E CLI tests
└── vault/
    └── triage.base              # Obsidian 1.14+ Kanban + Cards + Stale Inbox Base
```

---

## Development

```powershell
uv run pytest -v
uv run ruff check .
```

## License

[MIT](LICENSE)
