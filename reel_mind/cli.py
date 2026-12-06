"""Command-line interface for Reel Mind."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import uvicorn

from reel_mind.config import load_config
from reel_mind.ingest.import_export import import_saved_posts_json
from reel_mind.ingest.url_utils import parse_instagram_url
from reel_mind.ingest.webhook import create_app
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import prune_trashed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reel-mind",
        description="Instagram Reel knowledge pipeline",
    )
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import-export", help="Import Instagram saved_posts.json")
    imp.add_argument("json_path", type=Path, help="Path to saved_posts.json")

    add = sub.add_parser("add", help="Queue a single Instagram URL")
    add.add_argument("url", help="Instagram Reel or Post URL")
    add.add_argument("--note", default="", help="Optional context on why you saved it")

    proc = sub.add_parser("process", help="Process queued Reels into the Obsidian vault")
    proc.add_argument("--limit", type=int, default=None, help="Max items to process")
    proc.add_argument("--retry-failed", action="store_true", help="Requeue failed items first")
    proc.add_argument("--error-code", default=None, help="Filter --retry-failed by error_code")

    serve = sub.add_parser("serve", help="Run FastAPI webhook server for Android Share Sheet")
    serve.add_argument("--host", default="127.0.0.1", help="Bind address (e.g. Tailscale IP)")
    serve.add_argument("--port", type=int, default=8787, help="Port to listen on")

    search = sub.add_parser("search", help="Full-text search across processed Reels")
    search.add_argument("query", help="Search keywords")
    search.add_argument("--limit", type=int, default=10, help="Max results")

    prune = sub.add_parser("prune", help="Delete notes marked status: trash and their assets")
    prune.add_argument(
        "--dry-run",
        action="store_true",
        help="List matching notes without deleting",
    )

    sub.add_parser("stats", help="Show queue counts from state.db")
    return parser


def app(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    cfg = load_config(args.config)
    db = ReelDatabase(cfg.resolved_db_path)

    if args.command == "import-export":
        summary = import_saved_posts_json(args.json_path, db)
        print(json.dumps(summary.__dict__, indent=2))
        return 0

    if args.command == "add":
        try:
            parsed = parse_instagram_url(args.url)
        except ValueError as exc:
            print(f"Invalid URL: {exc}", file=sys.stderr)
            return 2
        inserted = db.enqueue_reel(
            parsed.shortcode,
            parsed.canonical_url,
            source="cli",
            user_note=args.note.strip(),
        )
        status_msg = "queued" if inserted else "already exists"
        print(f"{parsed.shortcode}: {status_msg} ({parsed.canonical_url})")
        return 0

    if args.command == "process":
        if args.retry_failed:
            reset_count = db.reset_failed(error_code=args.error_code)
            print(f"Reset {reset_count} failed reels to pending.")
        runner = PipelineRunner(cfg, db=db)
        batch = runner.process_batch(limit=args.limit)
        print(json.dumps(batch.__dict__, indent=2))
        return 1 if batch.halted_for_auth else 0

    if args.command == "serve":
        web_app = create_app(cfg)
        uvicorn.run(web_app, host=args.host, port=args.port)
        return 0

    if args.command == "search":
        hits = db.search_fts(args.query, limit=args.limit)
        if not hits:
            print("No matching Reels found.")
            return 0
        for hit in hits:
            print(f"[{hit.shortcode}] {hit.title}")
            print(f"  {hit.core_takeaway}")
            print(f"  {hit.note_path or hit.url}")
        return 0

    if args.command == "prune":
        result = prune_trashed(cfg.resolved_vault_dir, db=db, dry_run=args.dry_run)
        print(json.dumps(result.__dict__, indent=2))
        return 0

    if args.command == "stats":
        print(json.dumps(db.get_stats(), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(app())
