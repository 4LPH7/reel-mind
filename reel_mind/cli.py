"""Command-line interface for Reel Mind."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import uvicorn

from reel_mind.config import load_config
from reel_mind.ingest.import_export import import_saved_posts_json
from reel_mind.ingest.url_utils import parse_instagram_url
from reel_mind.ingest.webhook import create_app
from reel_mind.knowledge.concepts import (
    find_duplicate_concepts,
    merge_concepts,
    refresh_concept_dashboards,
    rename_concept,
)
from reel_mind.knowledge.graph import get_concept_neighborhood, list_concept_summaries
from reel_mind.logging_utils import configure_logging
from reel_mind.ops.autostart import autostart_status, install_autostart, uninstall_autostart
from reel_mind.ops.doctor import run_doctor
from reel_mind.ops.init_wizard import run_init
from reel_mind.ops.lock import InstanceAlreadyRunningError, SingleInstanceLock
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import prune_trashed, reconcile_vault


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reel-mind",
        description="Instagram Reel knowledge pipeline",
    )
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", required=True)

    init_cmd = sub.add_parser("init", help="Interactive setup wizard")
    init_cmd.add_argument("--non-interactive", action="store_true", help="Accept defaults/flags")
    init_cmd.add_argument("--vault-dir", default=None, help="Target Obsidian vault folder")
    init_cmd.add_argument("--omniroute-url", default=None, help="OmniRoute /v1 base URL")
    init_cmd.add_argument("--model", default=None, help="Default LLM model or combo")

    doc_cmd = sub.add_parser("doctor", help="Check dependencies, DB, vault, and services")
    doc_cmd.add_argument("--probe-ig", action="store_true", help="Dry-probe Instagram cookies")

    auto_cmd = sub.add_parser("autostart", help="Manage Windows Task Scheduler worker")
    auto_cmd.add_argument("action", choices=["install", "uninstall", "status"])

    auth_cmd = sub.add_parser("auth", help="Inspect or resume paused Instagram auth state")
    auth_cmd.add_argument("action", choices=["status", "resume"])

    imp = sub.add_parser("import-export", help="Import Instagram saved_posts.json")
    imp.add_argument("json_path", type=Path, help="Path to saved_posts.json")

    add = sub.add_parser("add", help="Queue a single Instagram URL")
    add.add_argument("url", help="Instagram Reel or Post URL")
    add.add_argument("--note", default="", help="Optional context on why you saved it")

    proc = sub.add_parser("process", help="Process queued Reels into the Obsidian vault")
    proc.add_argument("--limit", type=int, default=None, help="Max items to process")
    proc.add_argument("--retry-failed", action="store_true", help="Requeue failed/dead items")
    proc.add_argument("--error-code", default=None, help="Filter --retry-failed by error_code")

    serve = sub.add_parser("serve", help="Run FastAPI webhook server")
    serve.add_argument("--host", default="127.0.0.1", help="Bind address (e.g. Tailscale IP)")
    serve.add_argument("--port", type=int, default=8787, help="Port to listen on")

    run_cmd = sub.add_parser("run", help="Run background service (webhook + Telegram + worker)")
    run_cmd.add_argument("--host", default="127.0.0.1", help="Bind address")
    run_cmd.add_argument("--port", type=int, default=8787, help="Webhook port")

    search = sub.add_parser("search", help="Full-text search across processed Reels")
    search.add_argument("query", help="Search keywords")
    search.add_argument("--limit", type=int, default=10, help="Max results")

    prune = sub.add_parser("prune", help="Delete notes marked status: trash and orphan assets")
    prune.add_argument(
        "--dry-run",
        action="store_true",
        help="List matching notes without deleting",
    )

    rec = sub.add_parser("reconcile", help="Sync DB with missing Obsidian notes and orphan assets")
    rec.add_argument("--dry-run", action="store_true", help="Report drift without mutating")

    concepts_cmd = sub.add_parser("concepts", help="Inspect, deduplicate, and evolve concept graph")
    csub = concepts_cmd.add_subparsers(dest="concepts_action", required=True)
    csub.add_parser("list", help="List concepts by Reel count and graph edges")

    cdedup = csub.add_parser("dedup", help="Find or merge duplicate concepts")
    cdedup.add_argument("--apply", action="store_true", help="Apply suggested merges")
    cdedup.add_argument("--dry-run", action="store_true", help="Preview merges only")

    cmerge = csub.add_parser("merge", help="Merge source concept into target concept")
    cmerge.add_argument("source")
    cmerge.add_argument("target")
    cmerge.add_argument("--dry-run", action="store_true")

    crename = csub.add_parser("rename", help="Rename a concept across vault and DB")
    crename.add_argument("old_name")
    crename.add_argument("new_name")
    crename.add_argument("--dry-run", action="store_true")

    csub.add_parser("refresh", help="Refresh knowledge dashboards in concept notes")

    cgraph = csub.add_parser("graph", help="Show connections, facts, and evidence for a concept")
    cgraph.add_argument("concept")

    sub.add_parser("stats", help="Show queue counts from state.db")
    return parser


def app(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        res = run_init(
            args.config,
            non_interactive=args.non_interactive,
            vault_dir=args.vault_dir,
            omniroute_url=args.omniroute_url,
            model=args.model,
        )
        print(
            json.dumps(
                {
                    "config": str(res.config_path),
                    "env": str(res.env_path),
                    "vault": str(res.vault_dir),
                    "ffmpeg": res.ffmpeg_found,
                    "omniroute_models": res.omniroute_models,
                },
                indent=2,
            )
        )
        return 0

    cfg = load_config(args.config)
    configure_logging(cfg.resolved_logs_dir, verbose=args.verbose)
    db = ReelDatabase(cfg.resolved_db_path)

    if args.command == "doctor":
        checks = run_doctor(cfg, db, probe_ig=args.probe_ig)
        has_fail = False
        for chk in checks:
            print(f"[{chk.status.upper():4s}] {chk.name:10s} {chk.detail}")
            if chk.status == "fail":
                has_fail = True
        return 1 if has_fail else 0

    if args.command == "autostart":
        cfg_path = Path(args.config).resolve()
        if args.action == "install":
            ok, detail = install_autostart(cfg.base_dir, cfg_path)
        elif args.action == "uninstall":
            ok, detail = uninstall_autostart()
        else:
            ok, detail = autostart_status()
        print(detail)
        return 0 if ok else 1

    if args.command == "auth":
        if args.action == "resume":
            db.set_auth_paused(False, "")
            print("auth_paused cleared.")
            return 0
        paused, reason = db.get_auth_state()
        print(json.dumps({"auth_paused": paused, "reason": reason}, indent=2))
        return 0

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
            max_retries=cfg.worker.max_job_retries,
        )
        status_msg = "queued" if inserted else "already exists"
        print(f"{parsed.shortcode}: {status_msg} ({parsed.canonical_url})")
        return 0

    if args.command == "process":
        if args.retry_failed:
            reset_count = db.reset_failed(error_code=args.error_code)
            print(f"Reset {reset_count} failed/dead reels to pending.")
        runner = PipelineRunner(cfg, db=db)
        batch = runner.process_batch(limit=args.limit)
        print(json.dumps(batch.__dict__, indent=2))
        return 1 if batch.halted_for_auth else 0

    if args.command in {"serve", "run"}:
        enable_tg = args.command == "run" or cfg.telegram.enabled
        try:
            with SingleInstanceLock(cfg.resolved_lock_path):
                web_app = create_app(cfg, db=db, enable_telegram=enable_tg)
                uvicorn.run(web_app, host=args.host, port=args.port)
        except InstanceAlreadyRunningError as exc:
            print(str(exc), file=sys.stderr)
            return 1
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

    if args.command == "reconcile":
        result = reconcile_vault(cfg.resolved_vault_dir, db, dry_run=args.dry_run)
        print(json.dumps(result.__dict__, indent=2))
        return 0

    if args.command == "concepts":
        vault_dir = cfg.resolved_vault_dir
        cfg_path = Path(args.config).resolve()
        if args.concepts_action == "list":
            summaries = list_concept_summaries(vault_dir, db)
            print(json.dumps([s.__dict__ for s in summaries], indent=2))
            return 0
        if args.concepts_action == "dedup":
            groups = find_duplicate_concepts(
                vault_dir, concept_aliases=cfg.taxonomy.concept_aliases
            )
            if args.apply and not args.dry_run:
                results = []
                for g in groups:
                    for dup in g.duplicates:
                        results.append(
                            merge_concepts(
                                vault_dir,
                                db,
                                source=dup,
                                target=g.target,
                                config_path=cfg_path,
                            ).__dict__
                        )
                refresh_concept_dashboards(vault_dir, db)
                print(json.dumps({"merged": results}, indent=2))
                return 0
            print(json.dumps([g.__dict__ for g in groups], indent=2))
            return 0
        if args.concepts_action == "merge":
            res = merge_concepts(
                vault_dir,
                db,
                source=args.source,
                target=args.target,
                config_path=cfg_path,
                dry_run=args.dry_run,
            )
            if not args.dry_run:
                refresh_concept_dashboards(vault_dir, db, target_concepts={res.target})
            print(json.dumps(res.__dict__, indent=2))
            return 0
        if args.concepts_action == "rename":
            res = rename_concept(
                vault_dir,
                db,
                old_name=args.old_name,
                new_name=args.new_name,
                config_path=cfg_path,
                dry_run=args.dry_run,
            )
            if not args.dry_run:
                refresh_concept_dashboards(vault_dir, db, target_concepts={res.target})
            print(json.dumps(res.__dict__, indent=2))
            return 0
        if args.concepts_action == "refresh":
            count = refresh_concept_dashboards(vault_dir, db)
            print(json.dumps({"refreshed_concepts": count}, indent=2))
            return 0
        if args.concepts_action == "graph":
            hood = get_concept_neighborhood(vault_dir, db, args.concept)
            print(json.dumps(hood.__dict__, indent=2))
            return 0

    if args.command == "stats":
        print(json.dumps(db.get_stats(), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(app())
