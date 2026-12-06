"""End-to-end crash-safe Reel processing runner."""

from __future__ import annotations

import logging
import random
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from reel_mind.config import AppConfig
from reel_mind.pipeline.classifier import ReelClassifier
from reel_mind.pipeline.fetcher import (
    FetchError,
    download_video_for_vision,
    fetch_reel,
)
from reel_mind.pipeline.transcriber import ReelTranscriber
from reel_mind.pipeline.vision import VisionExtractor, extract_keyframes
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
    ) -> None:
        self.cfg = cfg
        self.db = db or ReelDatabase(cfg.resolved_db_path)
        self.transcriber = transcriber or ReelTranscriber(cfg.whisper)
        self.vision = vision or VisionExtractor(cfg)
        self.classifier = classifier or ReelClassifier(cfg)

    def _cleanup_work_dir(self, work_dir: Path) -> None:
        shutil.rmtree(work_dir, ignore_errors=True)

    def process_next(self) -> ProcessOutcome | None:
        """Claim and process the next pending Reel; returns None if queue is empty."""
        record = self.db.claim_next_pending()
        if record is None:
            return None

        shortcode = record.shortcode
        work_dir = self.cfg.resolved_temp_dir / shortcode
        try:
            fetched = fetch_reel(record.url, shortcode, work_dir, self.cfg)
            transcript = self.transcriber.transcribe(fetched.audio_path)

            vision_text = ""
            signal = "speech" if transcript.text else "caption_only"
            if (
                self.cfg.vision_fallback.enabled
                and len(transcript.text) < self.cfg.vision_fallback.min_transcript_chars
            ):
                video_path = download_video_for_vision(record.url, shortcode, work_dir, self.cfg)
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

            vault_dir = self.cfg.resolved_vault_dir
            canonical = collect_canonical_concepts(
                vault_dir,
                seed_concepts=self.cfg.taxonomy.seed_concepts,
                max_concepts=self.cfg.llm.max_injected_concepts,
            )
            classified = self.classifier.classify(
                caption=fetched.caption,
                transcript=transcript.text,
                vision_text=vision_text,
                user_note=record.user_note,
                canonical_concepts=canonical,
            )

            saved_at = record.saved_at or fetched.upload_date
            creator = fetched.creator or record.creator
            combined_transcript = "\n\n".join(
                part for part in (transcript.text, vision_text) if part.strip()
            )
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
                caption=fetched.caption,
                signal=signal,
                user_note=record.user_note,
                has_thumbnail=fetched.has_thumbnail,
                concept_aliases=self.cfg.taxonomy.concept_aliases,
            )

            self.db.mark_done(
                shortcode,
                note_path=str(note_path),
                creator=creator,
                title=classified.title,
                core_takeaway=classified.core_takeaway,
                transcript=f"{fetched.caption}\n{combined_transcript}".strip(),
                tags=classified.tags,
            )
            return ProcessOutcome(shortcode=shortcode, status="done", note_path=str(note_path))

        except FetchError as exc:
            if exc.error_code == "auth_expired":
                self.db.requeue_as_pending(shortcode)
                logger.error("Auth expired on %s; halting batch: %s", shortcode, exc.reason)
                return ProcessOutcome(
                    shortcode=shortcode,
                    status="pending",
                    error_code="auth_expired",
                    auth_expired=True,
                )
            if exc.error_code == "image_carousel":
                self.db.mark_skipped(shortcode, error_code=exc.error_code, reason=exc.reason)
                return ProcessOutcome(
                    shortcode=shortcode, status="skipped", error_code=exc.error_code
                )
            self.db.mark_failed(shortcode, error_code=exc.error_code, reason=exc.reason)
            return ProcessOutcome(shortcode=shortcode, status="failed", error_code=exc.error_code)

        except Exception as exc:
            logger.exception("Processing failed for %s", shortcode)
            self.db.mark_failed(shortcode, error_code="unknown", reason=str(exc))
            return ProcessOutcome(shortcode=shortcode, status="failed", error_code="unknown")

        finally:
            self._cleanup_work_dir(work_dir)

    def process_batch(
        self,
        *,
        limit: int | None = None,
        sleep_between: bool = True,
    ) -> BatchSummary:
        """Process queued items sequentially with crash recovery and rate-limit jitter."""
        recovered = self.db.recover_stuck_processing()
        if recovered:
            logger.info("Recovered %d stale processing rows to pending", recovered)

        processed = 0
        succeeded = 0
        failed = 0
        skipped = 0

        while limit is None or processed < limit:
            outcome = self.process_next()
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

            if sleep_between and (limit is None or processed < limit):
                lo = self.cfg.fetcher.min_delay_sec
                hi = max(lo, self.cfg.fetcher.max_delay_sec)
                if hi > 0:
                    time.sleep(random.uniform(lo, hi))

        return BatchSummary(
            processed=processed,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            halted_for_auth=False,
        )
