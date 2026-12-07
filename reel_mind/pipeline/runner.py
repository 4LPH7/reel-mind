"""End-to-end crash-safe Reel processing runner with leases and shared rate limiting."""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

from reel_mind.config import AppConfig
from reel_mind.intelligence.feedback import format_feedback_examples
from reel_mind.knowledge.concepts import refresh_concept_dashboards
from reel_mind.notifications import Notifier
from reel_mind.pipeline.article_fetcher import fetch_article
from reel_mind.pipeline.classifier import ReelClassifier
from reel_mind.pipeline.fetcher import (
    FetchError,
    download_video_for_vision,
    fetch_reel,
)
from reel_mind.pipeline.transcriber import ReelTranscriber
from reel_mind.pipeline.vision import VisionExtractor, extract_keyframes
from reel_mind.retrieval.embeddings import (
    EmbeddingProvider,
    build_reel_embedding_text,
    index_reel_embedding,
)
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import collect_canonical_concepts, write_reel_note

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessOutcome:
    """Result of processing a single queued Reel."""

    shortcode: str
    status: str
    error_code: str = ""
    auth_expired: bool = False
    note_path: str = ""
    duration_ms: int = 0


@dataclass(frozen=True)
class BatchSummary:
    """Summary of a batch processing run."""

    processed: int
    succeeded: int
    failed: int
    skipped: int
    halted_for_auth: bool


class PipelineRunner:
    """Coordinates fetch -> transcribe -> optional vision -> classify -> vault write."""

    def __init__(
        self,
        cfg: AppConfig,
        *,
        db: ReelDatabase | None = None,
        transcriber: ReelTranscriber | None = None,
        vision: VisionExtractor | None = None,
        classifier: ReelClassifier | None = None,
        notifier: Notifier | None = None,
        embeddings: EmbeddingProvider | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db or ReelDatabase(cfg.resolved_db_path)
        self.transcriber = transcriber or ReelTranscriber(cfg.whisper)
        self.vision = vision or VisionExtractor(cfg)
        self.classifier = classifier or ReelClassifier(cfg)
        self.notifier = notifier or Notifier(cfg, self.db)
        self.embeddings = embeddings or EmbeddingProvider(cfg)
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:6]}"

    def _cleanup_work_dir(self, work_dir: Path) -> None:
        rmtree(work_dir, ignore_errors=True)

    def _start_heartbeat(self, shortcode: str) -> tuple[threading.Event, threading.Thread]:
        stop_event = threading.Event()
        lease_sec = self.cfg.worker.lease_sec
        interval = max(5.0, lease_sec / 3.0)

        def _beat() -> None:
            while not stop_event.wait(interval):
                renewed = self.db.renew_lease(shortcode, self.worker_id, lease_sec=lease_sec)
                if not renewed:
                    break

        thread = threading.Thread(
            target=_beat,
            name=f"lease-heartbeat-{shortcode}",
            daemon=True,
        )
        thread.start()
        return stop_event, thread

    def process_next(self, *, respect_rate_limit: bool = True) -> ProcessOutcome | None:
        """Claim and process the next eligible Reel; returns None if paused or empty."""
        auth_paused, reason = self.db.get_auth_state()
        if auth_paused:
            logger.warning("Skipping claim; auth_paused=True (%s)", reason)
            return None

        record = self.db.claim_next_pending(
            worker_id=self.worker_id,
            lease_sec=self.cfg.worker.lease_sec,
        )
        if record is None:
            return None

        shortcode = record.shortcode
        work_dir = self.cfg.resolved_temp_dir / shortcode
        started = time.monotonic()
        stop_hb, hb_thread = self._start_heartbeat(shortcode)

        try:
            if shortcode.startswith("art_"):
                article = fetch_article(record.url, shortcode)
                caption_text = article.description or article.title
                prompt_transcript = article.text
                combined_transcript = article.text
                vision_text = ""
                signal = "article"
                creator = article.domain
                saved_at = record.saved_at
                has_thumbnail = False
            else:
                if respect_rate_limit:
                    wait_sec = self.db.reserve_fetch_slot(
                        self.cfg.fetcher.min_delay_sec,
                        self.cfg.fetcher.max_delay_sec,
                    )
                    if wait_sec > 0:
                        time.sleep(wait_sec)

                fetched = fetch_reel(record.url, shortcode, work_dir, self.cfg)
                transcript = self.transcriber.transcribe(fetched.audio_path)

                vision_text = ""
                signal = "speech" if transcript.text else "caption_only"
                if (
                    self.cfg.vision_fallback.enabled
                    and len(transcript.text) < self.cfg.vision_fallback.min_transcript_chars
                ):
                    video_path = download_video_for_vision(
                        record.url, shortcode, work_dir, self.cfg
                    )
                    if video_path is not None:
                        frames = extract_keyframes(
                            video_path,
                            work_dir / "frames",
                            duration_sec=fetched.duration_sec,
                            positions=self.cfg.vision_fallback.frame_positions,
                        )
                        if frames:
                            vision_text = self.vision.describe_frames(frames)
                            if vision_text:
                                signal = "vision" if not transcript.text else "speech+vision"

                caption_text = fetched.caption
                prompt_transcript = (
                    transcript.format_timestamped()
                    if hasattr(transcript, "format_timestamped")
                    else transcript.text
                )
                combined_transcript = "\n\n".join(
                    part for part in (transcript.text, vision_text) if part.strip()
                )
                saved_at = record.saved_at or fetched.upload_date
                creator = record.creator or fetched.creator  # export username wins
                has_thumbnail = fetched.has_thumbnail

            vault_dir = self.cfg.resolved_vault_dir
            canonical = collect_canonical_concepts(
                vault_dir,
                seed_concepts=self.cfg.taxonomy.seed_concepts,
                max_concepts=self.cfg.llm.max_injected_concepts,
            )
            feedback_examples = format_feedback_examples(self.db, limit=8)
            classified = self.classifier.classify(
                caption=caption_text,
                transcript=prompt_transcript,
                vision_text=vision_text,
                user_note=record.user_note,
                canonical_concepts=canonical,
                feedback_examples=feedback_examples,
            )

            rel_dicts = [r.model_dump() for r in getattr(classified, "relationships", [])]
            ev_dicts = [e.model_dump() for e in getattr(classified, "evidence", [])]
            facts = list(getattr(classified, "facts", []))
            techniques = list(getattr(classified, "techniques", []))
            tools = list(getattr(classified, "tools", []))
            content_type = str(getattr(classified, "content_type", "tip"))
            quality_score = int(getattr(classified, "quality_score", 3))
            confidence = float(getattr(classified, "confidence", 0.8))

            note_path = write_reel_note(
                vault_dir,
                shortcode=shortcode,
                url=record.url,
                creator=creator,
                saved_at=saved_at,
                title=classified.title,
                category=classified.category,
                core_takeaway=classified.core_takeaway,
                action_steps=classified.action_steps,
                tags=classified.tags,
                concepts=classified.concepts,
                transcript=combined_transcript,
                caption=caption_text,
                signal=signal,
                user_note=record.user_note,
                has_thumbnail=has_thumbnail,
                concept_aliases=self.cfg.taxonomy.concept_aliases,
                content_type=content_type,
                quality_score=quality_score,
                confidence=confidence,
                facts=facts,
                techniques=techniques,
                tools=tools,
                relationships=rel_dicts,
                evidence=ev_dicts,
            )

            initial_snapshot = {
                "category": classified.category,
                "content_type": content_type,
                "quality_score": quality_score,
                "tags": classified.tags,
                "concepts": classified.concepts,
            }
            self.db.save_reel_knowledge(
                shortcode,
                content_type=content_type,
                quality_score=quality_score,
                confidence=confidence,
                facts=facts,
                techniques=techniques,
                tools=tools,
                relationships=rel_dicts,
                evidence=ev_dicts,
                initial_metadata=initial_snapshot,
            )
            full_transcript = f"{caption_text}\n{combined_transcript}".strip()
            self.db.mark_done(
                shortcode,
                note_path=str(note_path),
                creator=creator,
                title=classified.title,
                core_takeaway=classified.core_takeaway,
                transcript=full_transcript,
                tags=classified.tags,
            )
            embed_text = build_reel_embedding_text(
                {
                    "title": classified.title,
                    "core_takeaway": classified.core_takeaway,
                    "facts": facts,
                    "techniques": techniques,
                    "tools": tools,
                    "tags": " ".join(classified.tags),
                    "transcript": full_transcript,
                }
            )
            index_reel_embedding(self.db, self.embeddings, shortcode, embed_text)
            touched = set(classified.concepts)
            for rel in rel_dicts:
                if rel.get("source"):
                    touched.add(str(rel["source"]))
                if rel.get("target"):
                    touched.add(str(rel["target"]))
            if touched:
                refresh_concept_dashboards(vault_dir, self.db, target_concepts=touched)
            duration_ms = int((time.monotonic() - started) * 1000)
            self.db.record_job_event(shortcode, "done", detail=signal, duration_ms=duration_ms)
            self.notifier.notify_reel_done(
                shortcode=shortcode,
                title=classified.title,
                category=classified.category,
                tags=classified.tags,
                signal=signal,
            )
            return ProcessOutcome(
                shortcode=shortcode,
                status="done",
                note_path=str(note_path),
                duration_ms=duration_ms,
            )

        except FetchError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            if exc.error_code == "auth_expired":
                self.db.requeue_as_pending(shortcode)
                self.db.set_auth_paused(True, exc.reason)
                self.db.record_job_event(
                    shortcode, "auth_expired", detail=exc.reason, duration_ms=duration_ms
                )
                self.notifier.notify_auth_expired(exc.reason)
                return ProcessOutcome(
                    shortcode=shortcode,
                    status="pending",
                    error_code="auth_expired",
                    auth_expired=True,
                    duration_ms=duration_ms,
                )
            if exc.error_code == "image_carousel":
                self.db.mark_skipped(shortcode, error_code=exc.error_code, reason=exc.reason)
                self.db.record_job_event(
                    shortcode, "skipped", detail=exc.error_code, duration_ms=duration_ms
                )
                return ProcessOutcome(
                    shortcode=shortcode,
                    status="skipped",
                    error_code=exc.error_code,
                    duration_ms=duration_ms,
                )
            next_status = self.db.mark_failed(
                shortcode,
                error_code=exc.error_code,
                reason=exc.reason,
                retryable=exc.retryable,
                base_backoff_sec=self.cfg.worker.base_backoff_sec,
                max_backoff_sec=self.cfg.worker.max_backoff_sec,
            )
            self.db.record_job_event(
                shortcode,
                next_status,
                detail=f"{exc.error_code}: {exc.reason}",
                duration_ms=duration_ms,
            )
            return ProcessOutcome(
                shortcode=shortcode,
                status=next_status,
                error_code=exc.error_code,
                duration_ms=duration_ms,
            )

        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            retryable = isinstance(exc, (TimeoutError, ConnectionError, OSError))
            logger.exception("Processing failed for %s (retryable=%s)", shortcode, retryable)
            next_status = self.db.mark_failed(
                shortcode,
                error_code="unknown",
                reason=str(exc),
                retryable=retryable,
                base_backoff_sec=self.cfg.worker.base_backoff_sec,
                max_backoff_sec=self.cfg.worker.max_backoff_sec,
            )
            self.db.record_job_event(
                shortcode, next_status, detail=str(exc), duration_ms=duration_ms
            )
            return ProcessOutcome(
                shortcode=shortcode,
                status=next_status,
                error_code="unknown",
                duration_ms=duration_ms,
            )

        finally:
            stop_hb.set()
            hb_thread.join(timeout=1.0)
            self._cleanup_work_dir(work_dir)

    def process_batch(
        self,
        *,
        limit: int | None = None,
        sleep_between: bool = True,
    ) -> BatchSummary:
        """Process queued items sequentially with crash recovery and shared rate limit."""
        recovered = self.db.recover_stuck_processing()
        if recovered:
            logger.info("Recovered %d expired/stale processing rows", recovered)

        auth_paused, _ = self.db.get_auth_state()
        if auth_paused:
            return BatchSummary(
                processed=0,
                succeeded=0,
                failed=0,
                skipped=0,
                halted_for_auth=True,
            )

        processed = 0
        succeeded = 0
        failed = 0
        skipped = 0

        while limit is None or processed < limit:
            outcome = self.process_next(respect_rate_limit=sleep_between)
            if outcome is None:
                break
            if outcome.auth_expired:
                return BatchSummary(
                    processed=processed,
                    succeeded=succeeded,
                    failed=failed,
                    skipped=skipped,
                    halted_for_auth=True,
                )
            processed += 1
            if outcome.status == "done":
                succeeded += 1
            elif outcome.status == "skipped":
                skipped += 1
            else:
                failed += 1

        return BatchSummary(
            processed=processed,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            halted_for_auth=False,
        )
