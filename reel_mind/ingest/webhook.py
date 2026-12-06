"""FastAPI webhook for non-blocking Android Share Sheet ingestion."""

from __future__ import annotations

import asyncio
import hmac
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from reel_mind.config import AppConfig
from reel_mind.ingest.url_utils import parse_instagram_url
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.storage.db import ReelDatabase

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


def create_app(cfg: AppConfig, runner: PipelineRunner | None = None) -> FastAPI:
    """Create FastAPI application with single-thread background worker."""
    db = ReelDatabase(cfg.resolved_db_path)
    active_runner = runner or PipelineRunner(cfg, db=db)

    state: dict[str, Any] = {
        "wake_event": None,
        "worker_active": False,
        "stop_requested": False,
        "auth_paused": False,
    }

    async def worker_loop(executor: ThreadPoolExecutor, wake_event: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        while not state["stop_requested"]:
            await wake_event.wait()
            wake_event.clear()
            if state["stop_requested"] or state["auth_paused"]:
                continue
            state["worker_active"] = True
            try:
                while not state["stop_requested"]:
                    outcome = await loop.run_in_executor(executor, active_runner.process_next)
                    if outcome is None:
                        break
                    if outcome.auth_expired:
                        state["auth_paused"] = True
                        logger.error("Instagram auth expired; pausing background worker")
                        break
            except Exception:
                logger.exception("Unhandled error in webhook worker loop")
            finally:
                state["worker_active"] = False

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        db.recover_stuck_processing()
        wake_event = asyncio.Event()
        state["wake_event"] = wake_event
        if db.get_stats()["pending"] > 0:
            wake_event.set()
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reel-worker")
        task = asyncio.create_task(worker_loop(executor, wake_event))
        try:
            yield
        finally:
            state["stop_requested"] = True
            wake_event.set()
            await task
            executor.shutdown(wait=True)

    app = FastAPI(title="Reel Mind Webhook", version="0.1.0", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, Any]:
        stats = db.get_stats()
        return {
            "status": "ok",
            "queue_pending": stats["pending"],
            "worker_active": bool(state["worker_active"]),
            "auth_paused": bool(state["auth_paused"]),
        }

    @app.post("/ingest", status_code=status.HTTP_202_ACCEPTED, response_model=IngestResponse)
    def ingest(
        payload: IngestRequest,
        x_webhook_secret: str | None = Header(default=None),
    ) -> IngestResponse:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        try:
            parsed = parse_instagram_url(payload.url)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        inserted = db.enqueue_reel(
            parsed.shortcode,
            parsed.canonical_url,
            source="webhook",
            user_note=payload.note.strip(),
        )
        state["auth_paused"] = False
        if state["wake_event"] is not None:
            state["wake_event"].set()
        record = db.get_reel(parsed.shortcode)
        return IngestResponse(
            shortcode=parsed.shortcode,
            url=parsed.canonical_url,
            queued=inserted,
            status=record.ingest_status if record else "pending",
        )

    @app.get("/reels/{shortcode}")
    def get_reel_status(
        shortcode: str,
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        record = db.get_reel(shortcode)
        if record is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reel not found")
        return {
            "shortcode": record.shortcode,
            "url": record.url,
            "ingest_status": record.ingest_status,
            "error_code": record.error_code,
            "error_reason": record.error_reason,
            "note_path": record.note_path,
        }

    @app.get("/search")
    def search_reels(
        q: str = Query(..., min_length=1, max_length=200),
        limit: int = Query(default=10, ge=1, le=50),
        x_webhook_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_secret(x_webhook_secret, cfg.secrets.reel_mind_webhook_secret)
        hits = db.search_fts(q, limit=limit)
        return {
            "query": q,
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

    return app
