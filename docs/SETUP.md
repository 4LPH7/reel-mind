# Reel Mind — Detailed Setup & Operations Guide

## 1. Prerequisites

1. **Install `uv`** (manages Python `3.12` automatically):
   ```powershell
   # Windows PowerShell
   irm https://astral.sh/uv/install.ps1 | iex
   ```
2. **Install `ffmpeg`** and ensure `ffmpeg -version` works on `PATH`:
   ```powershell
   winget install Gyan.FFmpeg
   ```
3. **LLM Endpoint (OmniRoute or OpenAI-compatible `/v1`)**:
   - If using **OmniRoute**: start `omniroute serve` (default `http://127.0.0.1:20128/v1`) and copy your API key from the OmniRoute dashboard.
   - Any OpenAI-compatible server (Ollama `/v1`, LM Studio, vLLM, or cloud gateway) also works by setting `OMNIROUTE_BASE_URL`, `OMNIROUTE_API_KEY`, and `OMNIROUTE_MODEL` in `.env`.
4. **Obsidian**:
   - **Obsidian 1.9+** for core `Bases` (`Cards` and `Table` views).
   - **Obsidian 1.14+** for native drag-and-drop `Kanban` triage in `vault/triage.base`.

---

## 2. Installation & Wizard

```powershell
git clone https://github.com/4LPH7/reel-mind.git
cd reel-mind

uv sync --extra dev
uv run reel-mind init
uv run reel-mind doctor
```

What `reel-mind init` sets up:
- Detects `ffmpeg` and probes your LLM endpoint (`/v1/models`).
- Lets you pick a project-local `./vault` or a subfolder inside an existing Obsidian vault.
- Generates `config.yaml`, creates `data/drop/`, and generates `.env` with a strong random `REEL_MIND_WEBHOOK_SECRET`.

---

## 3. Importing Your Instagram Backlog (Zero Ban Risk)

Never scrape your Saved tab with automated browser scripts. Instead:

1. In Instagram, open **Accounts Center → Your information and permissions → Export your information**.
2. Choose **Download or transfer information → Some of your information → Saved**.
3. Select **Format: JSON** and **Media quality: Low** (you only need URLs).
4. Extract the emailed ZIP and locate `saved_posts.json`.
5. Import and process in controlled batches:
   ```powershell
   uv run reel-mind import-export path\to\saved_posts.json
   uv run reel-mind process --limit 25
   ```

### Instagram Cookies (Recommended for Large Backlogs)

Instagram frequently blocks unauthenticated `yt-dlp` Reel fetches.

1. Log into a **secondary/burner** Instagram account in Chrome or Firefox.
2. Export Netscape-format cookies (e.g., via *Get cookies.txt LOCALLY*) to `./data/ig_cookies.txt`.
3. Set in `config.yaml`:
   ```yaml
   fetcher:
     cookies_file: "./data/ig_cookies.txt"
   ```
4. Verify with:
   ```powershell
   uv run reel-mind doctor --probe-ig
   ```

If cookies expire mid-run, Reel Mind persists `auth_paused`, halts cleanly without burning the queue, and notifies you. After refreshing `./data/ig_cookies.txt`, resume via:

```powershell
uv run reel-mind auth resume
```

---

## 4. Ongoing Capture Channels

### Option A — Telegram Bot (Works While PC Sleeps)

Telegram buffers incoming messages for up to **24 hours**, so shares from your phone are retrieved automatically when your PC wakes up.

1. Message `@BotFather` → `/newbot` → copy the token to `.env`:
   ```dotenv
   TELEGRAM_BOT_TOKEN=123456:ABC...
   ```
2. Find your numeric Telegram chat ID (e.g., `@userinfobot`) and add it to `config.yaml`:
   ```yaml
   telegram:
     enabled: true
     allowed_chat_ids: [123456789]
     poll_timeout_sec: 30
     notify_on_complete: true
   ```
3. Send any Instagram, YouTube/Shorts, or Web Article link to your bot. Include a note in the same message, or reply directly to the bot's acknowledgement message later to attach a note.

### Option B — Android Share Sheet (HTTP Shortcuts + Tailscale)

1. Install **Tailscale** on both your PC and Android phone so your PC has a stable private IP (`100.x.y.z`).
2. Start Reel Mind bound to your Tailscale IP:
   ```powershell
   uv run reel-mind run --host 100.x.y.z --port 8787
   ```
3. Import or model your shortcut after [android-http-shortcuts-example.json](android-http-shortcuts-example.json), replacing `<TAILSCALE_OR_LAN_IP>` and `<REEL_MIND_WEBHOOK_SECRET>` with your values from `.env`.
4. From any app on Android, tap **Share → HTTP Shortcuts → Save to Reel Mind**.

### Option C — Drop Folder (`watch-drop`)

Drop `.txt`, `.md`, or `.url` files containing links (plus optional notes) into `./data/drop/`.
- Processed automatically during `reel-mind run`, or manually via:
  ```powershell
  uv run reel-mind watch-drop --once
  ```

---

## 5. Running Always-On (Tray & Windows Autostart)

- **System Tray Companion**:
  ```powershell
  uv run reel-mind tray --host 127.0.0.1 --port 8787
  ```
  Starts `reel-mind run` and adds a Windows notification icon with *Open Dashboard*, *Check Queue Status*, and *Quit*.

- **Windows Task Scheduler Autostart (on Login)**:
  ```powershell
  uv run reel-mind autostart install
  uv run reel-mind autostart status
  # To remove:
  uv run reel-mind autostart uninstall
  ```

---

## 6. Daily Triage, Knowledge Graph, Search & Backups

### Triage (Obsidian or Web Dashboard)

- **In Obsidian**: Open `./vault` and open `triage.base`:
  - **Workflow (`1.14+`)**: Drag cards across `inbox → actionable → reference → archived → trash`.
  - **Inbox (Visual Triage)**: Card grid with Reel thumbnails.
  - **Unchanged for 14+ Days**: Automatically surfaces untouched inbox items.
- **In Browser**: Visit `http://127.0.0.1:8787/dashboard`, unlock with `REEL_MIND_WEBHOOK_SECRET`, and triage using keyboard shortcuts: `1` (Actionable), `2` (Reference), `3` (Archive), `X` (Trash), `J`/`K` (Next/Prev).
- **Clean up Trash**:
  ```powershell
  uv run reel-mind prune --dry-run
  uv run reel-mind prune
  ```

### Evolve Your Knowledge Graph

```powershell
uv run reel-mind concepts list
uv run reel-mind concepts dedup               # Preview near-duplicate concepts
uv run reel-mind concepts dedup --apply       # Merge duplicates & save aliases
uv run reel-mind concepts merge "AI Agent" "AI Agents"
uv run reel-mind concepts rename "Old" "New"
uv run reel-mind concepts graph "Self-Hosting"
uv run reel-mind concepts refresh
```

### Hybrid Search, Related Notes, QA & Feedback

```powershell
uv run reel-mind search "docker reverse proxy"
uv run reel-mind related C9SEsmYCx_M
uv run reel-mind ask "What did I save about securing local Docker containers?"

# Learn from your Obsidian frontmatter/concept edits:
uv run reel-mind feedback sync
uv run reel-mind feedback list
uv run reel-mind feedback undo <id>

# Non-destructive low quality_score inbox suggestions:
uv run reel-mind review-low-signal --max-score 2
```

### Backups & Restore

```powershell
uv run reel-mind backup                      # Writes secret-free zip to data/backups/
uv run reel-mind restore data\backups\reel-mind-backup-YYYYMMDD-HHMMSS.zip --force
```

---

## 7. Troubleshooting

| Symptom | Cause & Fix |
| --- | --- |
| `omniroute` returns `401` in `doctor` | Add your OmniRoute API key to `OMNIROUTE_API_KEY` in `.env`. |
| `yt-dlp` pauses with `auth_expired` | Refresh `./data/ig_cookies.txt` from a burner account, then run `uv run reel-mind auth resume`. |
| `ffmpeg` not found | Install FFmpeg and restart terminal so `PATH` refreshes (`ffmpeg -version`). |
| Whisper uses too much RAM | Lower `whisper.model_size` in `config.yaml` from `"small"` to `"base"` or `"tiny"`. |
| `Another Reel Mind worker is already running` | Stop the existing `serve`/`run`/`tray` process holding `data/worker.lock`. |
