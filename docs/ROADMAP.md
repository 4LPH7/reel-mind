# Reel Mind — Product Vision & Engineering Roadmap

**Goal:** Evolve Reel Mind into an always-available, local-first personal knowledge engine that captures effortlessly, understands multimodal content, connects knowledge in Obsidian, and makes everything retrievable with provenance.

## Core Principles

- **Local-first & privacy-aware**: SQLite + Markdown vault owned on your machine.
- **Zero-friction capture**: Capture from phone even when the PC is asleep.
- **Human-controlled knowledge**: Obsidian frontmatter owns triage; AI recommends, never silently overwrites human decisions.
- **Two distinct sources of truth**:
  - **SQLite** → ingestion states, leases, retries, Telegram offsets, search indexes.
  - **Obsidian frontmatter** → user triage status (`inbox | actionable | reference | archived | trash`) & curated notes.

## Release Phases

### Phase 0 — Core Reliability (v0.2, Implemented)
- SQLite versioned migrations (`schema_migrations`, `system_state`, `telegram_updates`, `job_events`)
- Processing leases + daemon heartbeats + expired lease recovery
- `retryable`-aware exponential backoff (`retry_wait`) & `dead_letter` handling
- Persisted `auth_paused` state + shared cross-process rate limiter
- Race-free webhook wake-up & `asyncio.to_thread` non-blocking handlers
- Vault reconciliation & `pruned` state preservation + orphan thumbnail sweep

### Phase 1 — Zero-Friction Operation (v0.2, Implemented)
- `reel-mind init` wizard (detects `ffmpeg`, probes OmniRoute, scaffolds existing or local vault)
- `reel-mind doctor` diagnostic suite (`yt-dlp`, `ffmpeg`, SQLite integrity, vault, OmniRoute, Telegram, optional IG cookie probe)
- Single-instance lock (`data/worker.lock`) + `reel-mind autostart install|uninstall|status` (Windows Task Scheduler)

### Phase 2 — Capture Anywhere & Obsidian 1.14+ Upgrades (v0.2, Implemented)
- Durable `httpx` Telegram Bot API long-polling (`update_id` persistence, chat allowlist, caption + reply-to-ack notes)
- Unified notifier for `auth_expired` alerts and completion summaries
- Obsidian `1.14+` Kanban (`Workflow`) + `Unchanged for 14+ Days` stale inbox in `vault/triage.base`
- Context-aware `this.file` Base embeds inside generated `vault/concepts/*.md` notes
- GitHub Actions CI (`ruff` + `pytest`)

### Phase 3 — Knowledge Graph Evolution (Implemented)
- Structured extraction (`content_type`, `quality_score`, `confidence`, `facts`, `techniques`, `tools`, `relationships`, timestamped `evidence`)
- Context-aware concept dashboards aggregating facts, techniques, tools, graph edges, and `this.file` Base embeds while preserving user notes
- Canonical concept deduplication (`reel-mind concepts dedup`), merging (`merge`), renaming (`rename`), and graph inspection (`graph`)
- Cross-Reel relationship edges & evidence provenance stored in SQLite (`reel_knowledge`, `concept_edges`)

### Phase 4 — Intelligence & Hybrid Retrieval (Implemented)
- Local deterministic feature-hash embeddings + configurable OmniRoute `/v1/embeddings` adapter (`reel_embeddings`)
- Hybrid FTS5 + vector cosine + graph RRF retrieval (`reel-mind search --mode hybrid`)
- Semantic + shared-concept related-Reel discovery (`reel-mind related <shortcode>`, `GET /related/{shortcode}`)
- Grounded cross-source QA synthesis with citations & timestamps (`reel-mind ask`, `GET /ask`)
- Explicit, reversible human-correction learning loop (`reel-mind feedback sync|list|approve|undo`) & non-destructive `review-low-signal` recommendations

### Phase 5 — Ecosystem & UX (Implemented)
- Source-adapter architecture (`SourceRegistry` supporting Instagram + YouTube/Shorts + SSRF-guarded Web Articles + drop-folder watcher `reel-mind watch-drop`, also integrated into `reel-mind run`)
- Local web dashboard (`/dashboard`) with keyboard-driven triage (`1`/`2`/`3`/`X`/`J`/`K`), live queue monitor, hybrid search, and grounded `ask` QA (CSP + nonces + zero unsafe `innerHTML`)
- SQLite-safe backup & restore (`reel-mind backup`, `reel-mind restore`) excluding secrets and temp files
- Windows system tray companion (`reel-mind tray`)
