# Reel Mind

**Turn your Instagram Saved graveyard into a searchable Obsidian knowledge graph—locally, privately, and with zero subscriptions.**

Reel Mind ingests your official Instagram `saved_posts.json` backlog and live Android Share Sheet shares, extracts audio/captions/thumbnails via `yt-dlp`, transcribes speech locally with `faster-whisper`, falls back to keyframe vision extraction on music-only Reels, classifies notes via an OpenAI-compatible LLM gateway (OmniRoute), and writes clean Markdown notes with `[[Concept]]` wikilinks and an Obsidian Bases triage dashboard.

---

## Architecture

```mermaid
flowchart LR
    A[Instagram saved_posts.json] --> C[SQLite state.db + FTS5]
    B[Android Share Sheet -> POST /ingest] --> C
    C -->|ThreadPoolExecutor| D[yt-dlp audio + thumb + caption]
    D --> E[faster-whisper small int8]
    E -->|transcript < 60 chars| V[ffmpeg 4 keyframes -> Vision LLM]
    E -->|transcript >= 60 chars| F[LLM JSON Classifier]
    V --> F
    G[Top-60 vault/concepts/*.md] --> F
    F -->|atomic os.replace| H[vault/reels/<shortcode>.md]
    F --> I[vault/concepts/<Concept>.md]
    H --> J[Obsidian Graph + triage.base]
```

## Key Features

- **Zero scraping / ban risk for backlogs**: Imports Meta's official Accounts Center `saved_posts.json` export, repairing Meta's UTF-8-as-latin1 mojibake and deduplicating by shortcode.
- **Non-blocking Share Sheet webhook**: FastAPI `POST /ingest` (`202 Accepted`) verified with `X-Webhook-Secret` (`hmac.compare_digest`) and executed on a single-worker `ThreadPoolExecutor` so Whisper/yt-dlp never freeze HTTP health/status endpoints.
- **Music-only Reel coverage**: When `faster-whisper` (`small`, `int8`, VAD enabled) returns fewer than 60 characters, `ffmpeg` extracts up to 4 keyframes (`<=768px`) for vision OCR/summarization.
- **Cookie-aware & crash-safe**: Supports `fetcher.cookies_file` (burner IG account), halts batch runs cleanly on `auth_expired` without burning the queue, recovers stale `processing` rows on startup, deletes temp media in `finally:`, and writes notes atomically via `os.replace()`.
- **Graph anti-fragmentation**: Injects the top 60 most-linked concepts from `vault/concepts/` (plus `seed_concepts` and `concept_aliases`) into the classifier prompt.
- **Single source of truth for triage**: Obsidian frontmatter (`inbox | actionable | reference | archived | trash`) owns triage; `vault/triage.base` renders visual Cards & grouped views, and `reel-mind prune` cleans up trashed notes and thumbnails.
- **Instant local search**: SQLite FTS5 (`reels_fts`) indexes titles, takeaways, captions, transcripts, and tags for `reel-mind search` and `GET /search`.

---

## Prerequisites

- **Python 3.12 / 3.13** managed automatically via [`uv`](https://docs.astral.sh/uv/) (`.python-version` pins `3.12`)
- **`ffmpeg`** on `PATH`
- An OpenAI-compatible LLM endpoint (configured for local **OmniRoute** at `http://127.0.0.1:20128/v1`, or any OpenAI-compatible `/v1` endpoint)

## Quick Start

```powershell
git clone https://github.com/4LPH7/reel-mind.git
cd reel-mind

uv sync --extra dev
Copy-Item .env.example .env
```

Edit `.env`:

```dotenv
OMNIROUTE_BASE_URL=http://127.0.0.1:20128/v1
OMNIROUTE_API_KEY=your-api-key
OMNIROUTE_MODEL=hive-fast
OMNIROUTE_VISION_MODEL=
REEL_MIND_WEBHOOK_SECRET=generate-a-long-random-secret
```

> [!TIP]
> Instagram aggressively gates unauthenticated `yt-dlp` requests. Export `cookies.txt` from a secondary/burner Instagram account to `./data/ig_cookies.txt` and set `fetcher.cookies_file: "./data/ig_cookies.txt"` in `config.yaml`.

---

## CLI Reference

```powershell
# 1. Import Meta Accounts Center saved_posts.json
uv run reel-mind import-export path\to\saved_posts.json

# 2. Queue a single Reel or Post manually
uv run reel-mind add "https://www.instagram.com/reel/C9SEsmYCx_M/" --note "try for homelab"

# 3. Process queued Reels (crash-safe, jittered 3.5-6.5s delay)
uv run reel-mind process --limit 10
uv run reel-mind process --retry-failed --error-code rate_limited

# 4. Full-text search across transcripts and takeaways
uv run reel-mind search "reverse proxy"

# 5. Start FastAPI webhook (bind to your Tailscale IP for mobile sharing)
uv run reel-mind serve --host 100.x.y.z --port 8787

# 6. Prune notes marked `status: trash` in Obsidian (and their thumbnails)
uv run reel-mind prune --dry-run
uv run reel-mind prune

# 7. Inspect queue counts
uv run reel-mind stats
```

## Webhook Endpoints

All endpoints except `/health` require `X-Webhook-Secret: <REEL_MIND_WEBHOOK_SECRET>`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health` | Queue pending count, worker active flag, auth-paused status |
| `POST` | `/ingest` | Enqueue `{ "url": "...", "note": "..." }`; returns `202 Accepted` |
| `GET` | `/reels/{shortcode}` | Check `ingest_status`, `error_code`, and generated `note_path` |
| `GET` | `/search?q=...&limit=10` | Query SQLite FTS5 index |

## Android Share Sheet Setup (HTTP Shortcuts)

1. Install **HTTP Shortcuts** on Android and connect your phone & PC over LAN or Tailscale.
2. Create a **POST** shortcut targeting `http://<TAILSCALE_IP>:8787/ingest`.
3. Add headers:
   - `X-Webhook-Secret: <REEL_MIND_WEBHOOK_SECRET>`
   - `Content-Type: application/json`
4. Enable **Receive from Share Sheet** (`text/plain` -> variable `{url}`) and set the JSON body:
   ```json
   {"url": "{url}", "note": ""}
   ```
5. In Instagram, tap **Share -> HTTP Shortcuts -> Save to Reel Mind**.

## Obsidian Vault & Triage Workflow

Open `./vault` as a vault in **Obsidian** (1.9+ with core **Bases** enabled) and open `triage.base`:

- **Inbox (Visual Triage)**: Cards view with Reel thumbnails (`status == "inbox"`).
- **Triage Board (Grouped)**: Cards grouped by `status` (`inbox`, `actionable`, `reference`, `archived`, `trash`).
- **Actionable / Reference**: Filtered table views for keepers.
- Change `status` to `trash` on junk notes, then run `uv run reel-mind prune`.

---

## Project Structure

```text
reel-mind/
├── config.yaml                  # Paths, Whisper, vision fallback, LLM & taxonomy config
├── pyproject.toml               # uv / hatchling package & dependencies
├── reel_mind/
│   ├── cli.py                   # CLI entrypoint (`reel-mind`)
│   ├── config.py                # Typed Pydantic settings + .env overrides
│   ├── ingest/
│   │   ├── url_utils.py         # Instagram URL canonicalizer (/reel/, /p/, /tv/)
│   │   ├── import_export.py     # Meta saved_posts.json parser + mojibake repair
│   │   └── webhook.py           # FastAPI server + ThreadPoolExecutor worker
│   ├── pipeline/
│   │   ├── fetcher.py           # yt-dlp audio/thumbnail wrapper + error taxonomy
│   │   ├── transcriber.py       # faster-whisper lazy STT wrapper
│   │   ├── vision.py            # ffmpeg keyframe extractor + Vision LLM client
│   │   ├── classifier.py        # JSON-mode LLM classifier + canonical concept reuse
│   │   └── runner.py            # Crash-safe batch orchestrator
│   └── storage/
│       ├── db.py                # SQLite WAL state store + FTS5 index
│       └── vault_writer.py      # Atomic Markdown notes, concept stubs & prune
├── tests/                       # Offline unit & integration test suite
└── vault/
    └── triage.base              # Obsidian Bases Cards + Table triage dashboard
```

## Development & Tests

```powershell
uv run pytest -v
uv run ruff check .
```

## License

[MIT](LICENSE)
