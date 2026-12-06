# Reel Mind

**Turn your Instagram Saved graveyard into a searchable Obsidian knowledge graph—locally, privately, and with zero subscriptions.**

Reel Mind ingests your official Instagram `saved_posts.json` backlog, live Telegram shares (buffered up to 24h while your PC sleeps), and Android Share Sheet webhooks. It extracts audio/captions/thumbnails via `yt-dlp`, transcribes speech locally with `faster-whisper`, falls back to keyframe vision extraction on music-only Reels, classifies notes via an OpenAI-compatible LLM gateway (OmniRoute), and writes atomic Obsidian Markdown notes with `[[Concept]]` Base embeds and Kanban/Cards triage.

---

## Architecture

```mermaid
flowchart LR
    T[Telegram Bot getUpdates] -->|durable update_id| DB[(SQLite WAL + Leases)]
    A[Instagram saved_posts.json] --> DB
    B[Android Share -> POST /ingest] --> DB
    DB -->|shared rate limit + lease| WK[Single-Worker ThreadPoolExecutor]
    WK --> D[yt-dlp audio + thumb + caption]
    D --> E[faster-whisper small int8]
    E -->|transcript < 60 chars| V[ffmpeg 4 keyframes -> Vision LLM]
    E -->|transcript >= 60 chars| F[LLM JSON Classifier]
    V --> F
    G[Top-60 vault/concepts/*.md] --> F
    F -->|atomic os.replace| H[vault/reels/<shortcode>.md]
    F --> I[vault/concepts/<Concept>.md + Base embed]
    H --> J[Obsidian 1.14+ Kanban & Cards]
```

## Key Features

- **Capture even when PC sleeps**: Durable Telegram Bot API long-polling (`update_id` persisted in SQLite) retrieves Reels sent while offline (within Telegram's 24h retention window). Attach notes via caption or by replying directly to the bot's acknowledgement message.
- **Zero-friction setup & ops**: `reel-mind init` wizard, `reel-mind doctor` health checks, `reel-mind autostart install` (Windows Task Scheduler), and single-instance locking (`data/worker.lock`).
- **Crash-safe & reliable**: SQLite schema migrations, processing leases + heartbeats, exponential backoff (`retry_wait`) + `dead_letter`, cross-process shared rate limiting, persisted `auth_paused` state, and atomic `os.replace()` note writes.
- **Music-only Reel coverage**: Conditional 4-frame `ffmpeg` keyframe extraction + OmniRoute vision OCR when speech `< 60` chars.
- **Obsidian-first triage & graph**: `vault/triage.base` includes a native **Workflow Kanban** (`1.14+`), **Inbox Cards** (`1.9+`), and **Unchanged for 14+ Days** stale inbox view. Concept pages embed `this.file` Base cards listing linked Reels.

---

## Prerequisites

- **Python 3.12 / 3.13** managed via [`uv`](https://docs.astral.sh/uv/) (`.python-version` pins `3.12`)
- **`ffmpeg`** on `PATH`
- **Obsidian 1.9+** baseline (`Cards`/`Table` views), **Obsidian 1.14+** for drag-and-drop **Kanban** triage
- OpenAI-compatible LLM endpoint (e.g. local **OmniRoute** at `http://127.0.0.1:20128/v1`)

## Quick Start

```powershell
git clone https://github.com/4LPH7/reel-mind.git
cd reel-mind

uv sync --extra dev
uv run reel-mind init
uv run reel-mind doctor
```

> [!TIP]
> For large Instagram backlogs, export cookies from a burner account into `./data/ig_cookies.txt` and set `fetcher.cookies_file: "./data/ig_cookies.txt"` in `config.yaml`.

---

## CLI Reference

```powershell
# Setup, diagnostics & background autostart
uv run reel-mind init
uv run reel-mind doctor [--probe-ig]
uv run reel-mind autostart install        # install | uninstall | status

# Capture & batch processing
uv run reel-mind import-export path\to\saved_posts.json
uv run reel-mind add "https://www.instagram.com/reel/C9SEsmYCx_M/" --note "homelab"
uv run reel-mind process [--limit 10] [--retry-failed]

# Always-on service (webhook + dashboard + Telegram + drop watcher + worker)
uv run reel-mind run --host 127.0.0.1 --port 8787
uv run reel-mind serve --host 100.x.y.z --port 8787
uv run reel-mind tray --host 127.0.0.1 --port 8787
# Open http://127.0.0.1:8787/dashboard for keyboard triage & queue monitor

# Drop-folder watcher & backups (supports Instagram, YouTube/Shorts, and Web Articles)
uv run reel-mind watch-drop --once        # Imports .txt/.md/.url drops
uv run reel-mind backup                   # Secret-free SQLite-safe zip in data/backups/
uv run reel-mind restore <zip> --force

# Recovery, maintenance, knowledge graph, retrieval & feedback
uv run reel-mind auth status             # status | resume (after refreshing cookies)
uv run reel-mind search "reverse proxy"  # hybrid (FTS5+vector+graph) or --mode fts
uv run reel-mind embed                   # Index/refresh local or OmniRoute embeddings
uv run reel-mind related C9SEsmYCx_M     # Find semantically/graph-related Reels
uv run reel-mind ask "How do I isolate local Docker services?"
uv run reel-mind concepts list           # list | dedup | merge | rename | refresh | graph
uv run reel-mind feedback sync           # sync | list | approve <id> | undo <id>
uv run reel-mind review-low-signal       # Non-destructive low-quality inbox suggestions
uv run reel-mind prune --dry-run         # Deletes status: trash notes + orphan thumbnails
uv run reel-mind reconcile --dry-run     # Syncs deleted notes & orphan thumbnails
uv run reel-mind stats
```

## Webhook Endpoints

All endpoints except `/health` require `X-Webhook-Secret: <REEL_MIND_WEBHOOK_SECRET>`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/dashboard` | Keyboard triage deck, queue monitor & QA UI (CSP-protected) |
| `GET` | `/health` | Queue pending/retry counts, worker active flag, `auth_paused` state |
| `POST` | `/ingest` | Enqueue `{ "url": "...", "note": "..." }`; returns `202 Accepted` |
| `POST` | `/auth/resume` | Clear persisted `auth_paused` flag after cookie refresh |
| `GET` | `/reels/{shortcode}` | Check `ingest_status`, `error_code`, `retry_count`, and `note_path` |
| `GET` | `/search?q=...&mode=hybrid` | Hybrid (FTS5 + vector + graph) or `fts` search |
| `GET` | `/related/{shortcode}` | Discover semantically & graph-related Reels |
| `GET` | `/ask?q=...&limit=6` | Synthesize cited answer across saved Reels |

## Telegram Capture Setup

1. Create a bot with `@BotFather` and copy the token into `.env` (`TELEGRAM_BOT_TOKEN=...`).
2. Get your numeric user/chat ID (e.g. via `@userinfobot`) and add it to `telegram.allowed_chat_ids` in `config.yaml` (set `telegram.enabled: true`).
3. Start `uv run reel-mind run` (or `reel-mind autostart install`).
4. Share any Reel link to your bot—add a caption in the same message, or reply directly to the bot's acknowledgement message to attach a note later.

## Android Share Sheet Setup (HTTP Shortcuts)

1. Connect phone & PC over LAN or Tailscale.
2. Create a **POST** shortcut to `http://<TAILSCALE_IP>:8787/ingest` with headers `X-Webhook-Secret` and `Content-Type: application/json`.
3. Enable **Receive from Share Sheet** (`text/plain` -> `{url}`) with body `{"url": "{url}", "note": ""}`.

---

## Development & Roadmap

- Roadmap: [docs/ROADMAP.md](docs/ROADMAP.md)
- Tests & Lint:
  ```powershell
  uv run pytest -v
  uv run ruff check .
  ```

## License

[MIT](LICENSE)
