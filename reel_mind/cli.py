"""Command-line interface for Reel Mind."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import uvicorn

from reel_mind.capture.adapters import parse_source_url
from reel_mind.capture.drop_watcher import scan_drop_folder, watch_drop_loop
from reel_mind.config import load_config
from reel_mind.ingest.import_export import import_saved_posts_json
from reel_mind.ingest.webhook import create_app
from reel_mind.intelligence.feedback import (
    find_low_signal_recommendations,
    sync_feedback_from_vault,
)
from reel_mind.interfaces.tray import launch_windows_tray
from reel_mind.knowledge.concepts import (
    find_duplicate_concepts,
    merge_concepts,
    refresh_concept_dashboards,
    rename_concept,
)
from reel_mind.knowledge.graph import get_concept_neighborhood, list_concept_summaries
from reel_mind.logging_utils import configure_logging
from reel_mind.ops.autostart import autostart_status, install_autostart, uninstall_autostart
from reel_mind.ops.backup import create_backup, restore_backup
from reel_mind.ops.doctor import run_doctor
from reel_mind.ops.init_wizard import run_init
from reel_mind.ops.lock import InstanceAlreadyRunningError, SingleInstanceLock
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.retrieval.ask import KnowledgeQA
from reel_mind.retrieval.embeddings import EmbeddingProvider, reindex_all_embeddings
from reel_mind.retrieval.hybrid import HybridRetriever
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import prune_trashed, reconcile_vault


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reel-mind",
        description=(
            "Turn saved Reels, Shorts and articles into Obsidian notes.\n"
            "Just run `reel-mind`: it sets itself up on first use, then keeps running.\n"
            "Share links to your Telegram bot and notes appear in your vault."
        ),
        epilog=(
            "Advanced commands (each has its own --help): autostart, auth, import-export, "
            "watch-drop, backup, restore, process, serve, run, tray, embed, related, "
            "feedback, review-low-signal, prune, reconcile, concepts, stats"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", metavar="command")

    start_cmd = sub.add_parser(
        "start", help="Set up if needed, check everything, then run (default)"
    )
    start_cmd.add_argument("--host", default="127.0.0.1", help="Bind address")
    start_cmd.add_argument("--port", type=int, default=8787, help="Webhook port")

    init_cmd = sub.add_parser("init", help="Run the setup wizard again")
    init_cmd.add_argument("--non-interactive", action="store_true", help="Accept defaults/flags")
    init_cmd.add_argument("--vault-dir", default=None, help="Target Obsidian vault folder")
    init_cmd.add_argument("--omniroute-url", default=None, help="OmniRoute /v1 base URL")
    init_cmd.add_argument("--model", default=None, help="Default LLM model or combo")

    doc_cmd = sub.add_parser("doctor", help="Check dependencies, DB, vault, and services")
    doc_cmd.add_argument("--probe-ig", action="store_true", help="Dry-probe Instagram cookies")

    auto_cmd = sub.add_parser("autostart", description="Manage Windows Task Scheduler worker")
    auto_cmd.add_argument("action", choices=["install", "uninstall", "status"])

    auth_cmd = sub.add_parser("auth", description="Inspect or resume paused Instagram auth state")
    auth_cmd.add_argument("action", choices=["status", "resume"])

    imp = sub.add_parser("import-export", description="Import Instagram saved_posts.json")
    imp.add_argument("json_path", type=Path, help="Path to saved_posts.json")

    add = sub.add_parser("add", help="Queue an Instagram, YouTube/Shorts, or Article URL")
    add.add_argument("url", help="Instagram, YouTube/Shorts, or web article URL")
    add.add_argument("--note", default="", help="Optional context on why you saved it")

    drop = sub.add_parser(
        "watch-drop",
        description="Import links from a drop folder (.txt/.md/.url)",
    )
    drop.add_argument("--dir", type=Path, default=None, help="Drop folder (default: data/drop)")
    drop.add_argument("--once", action="store_true", help="Scan once and exit")

    bkp = sub.add_parser(
        "backup",
        description="Create secret-free zip backup of DB, config, and vault",
    )
    bkp.add_argument("--output", type=Path, default=None, help="Output zip path")

    rst = sub.add_parser("restore", description="Restore DB, config, and vault from a backup zip")
    rst.add_argument("archive", type=Path, help="Backup zip file")
    rst.add_argument("--force", action="store_true", help="Overwrite existing state.db")

    proc = sub.add_parser("process", description="Process queued Reels into the Obsidian vault")
    proc.add_argument("--limit", type=int, default=None, help="Max items to process")
    proc.add_argument("--retry-failed", action="store_true", help="Requeue failed/dead items")
    proc.add_argument("--error-code", default=None, help="Filter --retry-failed by error_code")

    serve = sub.add_parser("serve", description="Run FastAPI webhook server")
    serve.add_argument("--host", default="127.0.0.1", help="Bind address (e.g. Tailscale IP)")
    serve.add_argument("--port", type=int, default=8787, help="Port to listen on")

    run_cmd = sub.add_parser(
        "run",
        description=(
            "Run background service (webhook + dashboard + Telegram + drop watcher + worker)"
        ),
    )
    run_cmd.add_argument("--host", default="127.0.0.1", help="Bind address")
    run_cmd.add_argument("--port", type=int, default=8787, help="Webhook port")

    tray_cmd = sub.add_parser(
        "tray",
        description="Launch Windows system tray companion + background run",
    )
    tray_cmd.add_argument("--host", default="127.0.0.1", help="Bind address")
    tray_cmd.add_argument("--port", type=int, default=8787, help="Webhook port")

    search = sub.add_parser("search", help="Hybrid or FTS5 search across processed Reels")
    search.add_argument("query", help="Search keywords")
    search.add_argument("--limit", type=int, default=10, help="Max results")
    search.add_argument("--mode", choices=["hybrid", "fts"], default="hybrid")

    sub.add_parser("embed", description="Build or refresh embeddings for all processed Reels")

    rel = sub.add_parser("related", description="Find semantically and graph-related Reels")
    rel.add_argument("shortcode", help="Reel shortcode")
    rel.add_argument("--limit", type=int, default=5, help="Max related Reels")

    ask = sub.add_parser("ask", help="Synthesize grounded answers from saved Reels")
    ask.add_argument("question", help="Question to answer from your knowledge vault")
    ask.add_argument("--limit", type=int, default=6, help="Max source Reels to synthesize")

    fb = sub.add_parser("feedback", description="Manage human-correction learning loop")
    fb_sub = fb.add_subparsers(dest="feedback_action", required=True)
    fb_sync = fb_sub.add_parser("sync", help="Detect edits made in Obsidian frontmatter")
    fb_sync.add_argument("--pending", action="store_true", help="Record inactive until approved")
    fb_list = fb_sub.add_parser("list", help="List recorded feedback preferences")
    fb_list.add_argument("--active-only", action="store_true")
    fb_app = fb_sub.add_parser("approve", help="Enable a feedback preference by ID")
    fb_app.add_argument("feedback_id", type=int)
    fb_undo = fb_sub.add_parser("undo", help="Disable/undo a feedback preference by ID")
    fb_undo.add_argument("feedback_id", type=int)

    low = sub.add_parser(
        "review-low-signal",
        description="List low quality_score inbox Reels as non-destructive recommendations",
    )
    low.add_argument("--max-score", type=int, default=2, choices=[1, 2, 3, 4, 5])

    prune = sub.add_parser(
        "prune",
        description="Delete notes marked status: trash and orphan assets",
    )
    prune.add_argument(
        "--dry-run",
        action="store_true",
        help="List matching notes without deleting",
    )

    rec = sub.add_parser(
        "reconcile",
        description="Sync DB with missing Obsidian notes and orphan assets",
    )
    rec.add_argument("--dry-run", action="store_true", help="Report drift without mutating")

    concepts_cmd = sub.add_parser(
        "concepts",
        description="Inspect, deduplicate, and evolve concept graph",
    )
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

    sub.add_parser("stats", description="Show queue counts from state.db")
    return parser


def _serve(cfg, db, *, host: str, port: int, enable_tg: bool, enable_drop: bool) -> int:
    try:
        with SingleInstanceLock(cfg.resolved_lock_path):
            web_app = create_app(
                cfg,
                db=db,
                enable_telegram=enable_tg,
                enable_drop_watcher=enable_drop,
            )
            uvicorn.run(web_app, host=host, port=port)
    except InstanceAlreadyRunningError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _launch(cfg, db, config_path: Path, *, host: str, port: int) -> int:
    """Tray on Windows (runs the service in the background); plain service elsewhere."""
    if os.name == "nt":
        return launch_windows_tray(config_path, host=host, port=port)
    return _serve(cfg, db, host=host, port=port, enable_tg=True, enable_drop=True)


def _start(args: argparse.Namespace) -> int:
    """First run: guided setup. Every run: show only problems, then start."""
    config_path = Path(args.config).resolve()
    if not (config_path.parent / ".env").exists():
        print("First run: a few questions to set up Reel Mind (Enter keeps the default).")
        run_init(args.config)

    cfg = load_config(args.config)
    configure_logging(cfg.resolved_logs_dir, verbose=args.verbose)
    db = ReelDatabase(cfg.resolved_db_path)

    problems = [c for c in run_doctor(cfg, db, probe_ig=False) if c.status != "ok"]
    for chk in problems:
        print(f"[{chk.status.upper()}] {chk.name}: {chk.detail}")
    if any(c.status == "fail" for c in problems):
        print("Fix the [FAIL] items above, then run `reel-mind` again.")
        return 1

    print(f"Reel Mind is running. Dashboard: http://{args.host}:{args.port}/dashboard")
    print("Share links to your Telegram bot; notes land in your Obsidian vault.")
    return _launch(cfg, db, config_path, host=args.host, port=args.port)


def app(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command in {None, "start"}:
        if args.command is None:
            args.host, args.port = "127.0.0.1", 8787
        return _start(args)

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
            parsed = parse_source_url(args.url, allow_articles=cfg.capture.allow_articles)
        except ValueError as exc:
            print(f"Invalid URL: {exc}", file=sys.stderr)
            return 2
        inserted = db.enqueue_reel(
            parsed.item_id,
            parsed.canonical_url,
            source=f"cli:{parsed.source_type}",
            user_note=args.note.strip(),
            max_retries=cfg.worker.max_job_retries,
        )
        status_msg = "queued" if inserted else "already exists"
        print(f"{parsed.item_id}: {status_msg} ({parsed.canonical_url})")
        return 0

    if args.command == "watch-drop":
        drop_dir = args.dir or cfg.resolved_drop_dir
        if args.once:
            res = scan_drop_folder(
                drop_dir,
                db,
                max_retries=cfg.worker.max_job_retries,
                allow_articles=cfg.capture.allow_articles,
            )
            print(json.dumps(res.__dict__, indent=2))
            return 0
        try:
            watch_drop_loop(
                drop_dir,
                db,
                interval_sec=cfg.capture.drop_poll_sec,
                max_retries=cfg.worker.max_job_retries,
                allow_articles=cfg.capture.allow_articles,
            )
        except KeyboardInterrupt:
            return 0
        return 0

    if args.command == "backup":
        res = create_backup(cfg, output_path=args.output)
        print(
            json.dumps(
                {
                    "archive": str(res.archive_path),
                    "files": res.file_count,
                    "bytes": res.size_bytes,
                },
                indent=2,
            )
        )
        return 0

    if args.command == "restore":
        res = restore_backup(cfg, args.archive, force=args.force)
        print(
            json.dumps(
                {"archive": str(res.archive_path), "restored_files": res.restored_files},
                indent=2,
            )
        )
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
        return _serve(
            cfg,
            db,
            host=args.host,
            port=args.port,
            enable_tg=args.command == "run" or cfg.telegram.enabled,
            enable_drop=args.command == "run",
        )

    if args.command == "tray":
        return launch_windows_tray(Path(args.config).resolve(), host=args.host, port=args.port)

    if args.command == "search":
        if args.mode == "fts":
            hits = db.search_fts(args.query, limit=args.limit)
            if not hits:
                print("No matching Reels found.")
                return 0
            for hit in hits:
                print(f"[{hit.shortcode}] {hit.title}")
                print(f"  {hit.core_takeaway}")
                print(f"  {hit.note_path or hit.url}")
            return 0

        retriever = HybridRetriever(cfg, db)
        hhits = retriever.search(args.query, limit=args.limit)
        if not hhits:
            print("No matching Reels found.")
            return 0
        for h in hhits:
            via = "+".join(dict.fromkeys(h.reasons))
            print(f"[{h.shortcode}] {h.title} (score={h.score}, via={via})")
            print(f"  {h.core_takeaway}")
            print(f"  {h.note_path or h.url}")
        return 0

    if args.command == "embed":
        count = reindex_all_embeddings(db, EmbeddingProvider(cfg))
        print(json.dumps({"indexed": count}, indent=2))
        return 0

    if args.command == "related":
        retriever = HybridRetriever(cfg, db)
        rhits = retriever.find_related(args.shortcode, limit=args.limit)
        print(
            json.dumps(
                [
                    {
                        "shortcode": h.shortcode,
                        "title": h.title,
                        "score": h.score,
                        "reasons": h.reasons,
                        "url": h.url,
                    }
                    for h in rhits
                ],
                indent=2,
            )
        )
        return 0

    if args.command == "ask":
        res = KnowledgeQA(cfg, db).ask(args.question, limit=args.limit)
        print(res.answer)
        if res.sources:
            print("\nSources:")
            for src in res.sources:
                print(f"- [{src.shortcode}] {src.title} ({src.url})")
        return 0

    if args.command == "feedback":
        if args.feedback_action == "sync":
            summary = sync_feedback_from_vault(
                cfg.resolved_vault_dir, db, auto_activate=not args.pending
            )
            print(json.dumps(summary.__dict__, indent=2))
            return 0
        if args.feedback_action == "list":
            rows = db.list_feedback(active_only=args.active_only)
            print(json.dumps(rows, indent=2))
            return 0
        if args.feedback_action == "approve":
            ok = db.set_feedback_active(args.feedback_id, active=True)
            print(json.dumps({"id": args.feedback_id, "active": True, "updated": ok}))
            return 0 if ok else 1
        if args.feedback_action == "undo":
            ok = db.set_feedback_active(args.feedback_id, active=False)
            print(json.dumps({"id": args.feedback_id, "active": False, "updated": ok}))
            return 0 if ok else 1

    if args.command == "review-low-signal":
        recs = find_low_signal_recommendations(
            cfg.resolved_vault_dir, db, max_score=args.max_score
        )
        print(json.dumps([r.__dict__ for r in recs], indent=2))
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
