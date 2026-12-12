"""FastAPI webhook for non-blocking Android Share Sheet ingestion."""

from __future__ import annotations

import asyncio
import hmac
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Response, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from reel_mind.capture.adapters import parse_source_url
from reel_mind.capture.drop_watcher import scan_drop_folder
from reel_mind.config import AppConfig
from reel_mind.ingest.url_utils import SHORTCODE_RE
from reel_mind.interfaces.dashboard import render_dashboard_html
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.retrieval.ask import KnowledgeQA
from reel_mind.retrieval.hybrid import HybridRetriever
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import (
    list_inbox_notes,
    prune_trashed,
    sanitize_filename_stem,
    set_note_triage_status,
)

logger = logging.getLogger(__name__)


class IngestRequest(BaseModel):
    """Payload sent by Android Share Sheet / HTTP Shortcuts."""

    url: str = Field(..., min_length=10, max_length=1024)
    note: str = Field(default="", max_length=500)


class IngestResponse(BaseModel):
    """Immediate 202 response for queued reels."""

    shortcode: str
    url: str
    queued: bool
    status: str


class TriageUpdateRequest(BaseModel):
    """Triage status update from the local dashboard."""

    status: str = Field(..., pattern="^(inbox|actionable|reference|archived|trash)$")


def _verify_secret(provided: str | None, expected: str) -> None:
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="REEL_MIND_WEBHOOK_SECRET is not configured",
        )
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook secret",
        )


def create_app(
    cfg: AppConfig,
    *,
    db: ReelDatabase | None = None,
    runner: PipelineRunner | None = None,
    enable_telegram: bool = False,
    enable_drop_watcher: bool = False,
) -> FastAPI:
    """Create FastAPI application with race-free single-worker ThreadPoolExecutor."""
    active_db = db or ReelDatabase(cfg.resolved_db_path)
    active_runner = runner or PipelineRunner(cfg, db=active_db)

    state: dict[str, Any] = {
        "wake_event": None,
        "worker_active": False,
        "stop_requested": False,
    }

    async def worker_loop(executor: ThreadPoolExecutor, wake_event: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        while not state["stop_requested"]:
            wake_event.clear()
            auth_paused, _ = await asyncio.to_thread(active_db.get_auth_state)
            has_work = (not auth_paused) and await asyncio.to_thread(active_db.has_claimable_work)

            if not has_work:
                retry_delay = (
                    None
                    if auth_paused
                    else await asyncio.to_thread(active_db.next_retry_delay_sec)
                )
                try:
                    if retry_delay is not None:
                        await asyncio.wait_for(wake_event.wait(), timeout=max(0.1, retry_delay))
                    else:
                        await wake_event.wait()
                except TimeoutError:
                    pass
                continue

            state["worker_active"] = True
            try:
                while not state["stop_requested"]:
                    outcome = await loop.run_in_executor(executor, active_runner.process_next)
                    if outcome is None:
                        break
                    if outcome.auth_expired:
                        logger.error("Instagram auth expired; worker paused until auth resume")
                        break
            except Exception:
                logger.exception("Unhandled error in webhook worker loop")
            finally:
                state["worker_active"] = False

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await asyncio.to_thread(active_db.recover_stuck_processing)
        wake_event = state["wake_event"] or asyncio.Event()
        state["wake_event"] = wake_event
        if await asyncio.to_thread(active_db.has_claimable_work):
            wake_event.set()
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reel-worker")
        task = asyncio.create_task(worker_loop(executor, wake_event))
        tg_task: asyncio.Task[Any] | None = None
        drop_task: asyncio.Task[Any] | None = None
        if enable_telegram:
            from reel_mind.capture.telegram import TelegramPoller

            poller = TelegramPoller(cfg, active_db, wake_event=wake_event)
            tg_task = asyncio.create_task(poller.run_forever())
        if enable_drop_watcher:

            async def _drop_loop() -> None:
                while not state["stop_requested"]:
                    try:
                        res = await asyncio.to_thread(
                            scan_drop_folder,
                            cfg.resolved_drop_dir,
                            active_db,
                            max_retries=cfg.worker.max_job_retries,
                            allow_articles=cfg.capture.allow_articles,
                        )
                        if res.urls_enqueued:
                            wake_event.set()
                    except Exception:
                        logger.exception("Drop watcher loop error")
                    await asyncio.sleep(cfg.capture.drop_poll_sec)

            drop_task = asyncio.create_task(_drop_loop())
        try:
            yield
        finally:
            state["stop_requested"] = True
            wake_event.set()
            for bg_task in (tg_task, drop_task):
                if bg_task is not None:
                    bg_task.cancel()
                    await asyncio.gather(bg_task, return_exceptions=True)
            await task
            executor.shutdown(wait=True)

    app = FastAPI(title="Reel Mind Webhook", version="0.2.0", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        stats = await asyncio.to_thread(active_db.get_stats)
        auth_paused, auth_reason = await asyncio.to_thread(active_db.get_auth_state)
        return {
            "status": "ok",
            "queue_pending": stats["pending"],
            "queue_retry_wait": stats["retry_wait"],
            "worker_active": bool(state["worker_active"]),
            "auth_paused": auth_paused,
            "auth_reason": auth_reason,
        }

    @app.post("/ingest", status_code=status.HTTP_202_ACCEPTED, response_model=IngestResponse)
    async def ingest(
        payload: IngestRequest,
        x_webhook_secret: str | None = Header(default=None),
    ) -> IngestResponse:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        try:
            parsed = parse_source_url(payload.url, allow_articles=cfg.capture.allow_articles)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        inserted = await asyncio.to_thread(
            active_db.enqueue_reel,
            parsed.item_id,
            parsed.canonical_url,
            source="webhook",
            user_note=payload.note.strip(),
            max_retries=cfg.worker.max_job_retries,
        )
        if state["wake_event"] is not None:
            state["wake_event"].set()
        record = await asyncio.to_thread(active_db.get_reel, parsed.item_id)
        return IngestResponse(
            shortcode=parsed.item_id,
            url=parsed.canonical_url,
            queued=inserted,
            status=record.ingest_status if record else "pending",
        )

    @app.post("/auth/resume")
    async def resume_auth(
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        await asyncio.to_thread(active_db.set_auth_paused, False, "")
        if state["wake_event"] is not None:
            state["wake_event"].set()
        return {"auth_paused": False}

    @app.get("/reels/{shortcode}")
    async def get_reel_status(
        shortcode: str,
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        if not SHORTCODE_RE.match(shortcode):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid shortcode format",
            )
        record = await asyncio.to_thread(active_db.get_reel, shortcode)
        if record is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reel not found")
        return {
            "shortcode": record.shortcode,
            "url": record.url,
            "ingest_status": record.ingest_status,
            "error_code": record.error_code,
            "error_reason": record.error_reason,
            "retry_count": record.retry_count,
            "note_path": record.note_path,
        }

    @app.get("/search")
    async def search_reels(
        q: str = Query(..., min_length=1, max_length=200),
        limit: int = Query(default=10, ge=1, le=50),
        mode: str = Query(default="hybrid", pattern="^(hybrid|fts)$"),
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        if mode == "fts":
            hits = await asyncio.to_thread(active_db.search_fts, q, limit=limit)
            return {
                "query": q,
                "mode": "fts",
                "results": [
                    {
                        "shortcode": h.shortcode,
                        "title": h.title,
                        "core_takeaway": h.core_takeaway,
                        "tags": h.tags,
                        "note_path": h.note_path,
                        "url": h.url,
                    }
                    for h in hits
                ],
            }
        retriever = HybridRetriever(cfg, active_db)
        hybrid_hits = await asyncio.to_thread(retriever.search, q, limit=limit)
        return {
            "query": q,
            "mode": "hybrid",
            "results": [
                {
                    "shortcode": h.shortcode,
                    "title": h.title,
                    "core_takeaway": h.core_takeaway,
                    "score": h.score,
                    "reasons": h.reasons,
                    "tags": h.tags,
                    "tools": h.tools,
                    "note_path": h.note_path,
                    "url": h.url,
                }
                for h in hybrid_hits
            ],
        }

    @app.get("/related/{shortcode}")
    async def related_reels(
        shortcode: str,
        limit: int = Query(default=5, ge=1, le=20),
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        if not SHORTCODE_RE.match(shortcode):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid shortcode format",
            )
        retriever = HybridRetriever(cfg, active_db)
        hits = await asyncio.to_thread(retriever.find_related, shortcode, limit=limit)
        return {
            "shortcode": shortcode,
            "related": [
                {
                    "shortcode": h.shortcode,
                    "title": h.title,
                    "score": h.score,
                    "reasons": h.reasons,
                    "url": h.url,
                }
                for h in hits
            ],
        }

    @app.get("/ask")
    async def ask_knowledge(
        q: str = Query(..., min_length=2, max_length=400),
        limit: int = Query(default=6, ge=1, le=15),
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        qa = KnowledgeQA(cfg, active_db)
        res = await asyncio.to_thread(qa.ask, q, limit=limit)
        return {
            "question": res.question,
            "answer": res.answer,
            "sources": [
                {
                    "shortcode": s.shortcode,
                    "title": s.title,
                    "score": s.score,
                    "url": s.url,
                    "note_path": s.note_path,
                }
                for s in res.sources
            ],
        }

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard_page() -> Response:
        html_body, nonce = render_dashboard_html()
        csp = (
            f"default-src 'self'; script-src 'nonce-{nonce}'; "
            f"style-src 'nonce-{nonce}'; img-src 'self' blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        headers = {
            "Content-Security-Policy": csp,
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
        }
        return HTMLResponse(content=html_body, headers=headers)

    @app.get("/api/dashboard/overview")
    async def dashboard_overview(
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        stats = await asyncio.to_thread(active_db.get_stats)
        recent = await asyncio.to_thread(active_db.list_recent_reels, 20)
        inbox = await asyncio.to_thread(list_inbox_notes, cfg.resolved_vault_dir, limit=50)
        auth_paused, auth_reason = await asyncio.to_thread(active_db.get_auth_state)
        return {
            "stats": stats,
            "recent": recent,
            "inbox": inbox,
            "auth": {"paused": auth_paused, "reason": auth_reason},
        }

    @app.post("/api/dashboard/triage/{shortcode}")
    async def dashboard_triage(
        shortcode: str,
        payload: TriageUpdateRequest,
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        if not SHORTCODE_RE.match(shortcode):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid shortcode format",
            )
        updated = await asyncio.to_thread(
            set_note_triage_status, cfg.resolved_vault_dir, shortcode, payload.status
        )
        if not updated:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
        return {"shortcode": shortcode, "status": payload.status}

    @app.post("/api/dashboard/retry-failed")
    async def dashboard_retry_failed(
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, int]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        reset = await asyncio.to_thread(active_db.reset_failed)
        if reset and state["wake_event"] is not None:
            state["wake_event"].set()
        return {"reset": reset}

    @app.post("/api/dashboard/prune")
    async def dashboard_prune(
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        res = await asyncio.to_thread(
            prune_trashed, cfg.resolved_vault_dir, db=active_db, dry_run=False
        )
        return res.__dict__

    @app.get("/api/dashboard/assets/{shortcode}")
    async def dashboard_asset(
        shortcode: str,
        x_webhook_secret: str | None = Header(default=None),
    ) -> FileResponse:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        if not SHORTCODE_RE.match(shortcode):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid shortcode format",
            )
        assets_dir = (cfg.resolved_vault_dir / "assets").resolve()
        candidate = (assets_dir / f"{sanitize_filename_stem(shortcode)}.jpg").resolve()
        if not candidate.is_relative_to(assets_dir) or not candidate.exists():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thumbnail not found")
        return FileResponse(
            candidate,
            media_type="image/jpeg",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
            },
        )

    return app
