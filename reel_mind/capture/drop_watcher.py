"""Drop-folder watcher importing .txt, .md, and .url link drops."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from reel_mind.capture.adapters import parse_source_url
from reel_mind.storage.db import ReelDatabase

logger = logging.getLogger(__name__)
URL_FINDER_RE = re.compile(r"https?://[^\s<>\]\)]+")
SUPPORTED_EXTS = {".txt", ".md", ".url"}


@dataclass(frozen=True)
class DropScanResult:
    """Counts from scanning a drop folder."""

    files_processed: int
    urls_enqueued: int
    duplicates: int


def _extract_drop_file(
    text: str,
    *,
    allow_articles: bool = False,
) -> tuple[list[tuple[str, str]], str]:
    """Return ([(item_id, canonical_url)], remaining_note)."""
    found: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    remaining = text
    for match in URL_FINDER_RE.finditer(text):
        raw = match.group(0).rstrip(".,!?:;\"'")
        try:
            ref = parse_source_url(raw, allow_articles=allow_articles)
        except ValueError:
            continue
        if ref.item_id not in seen_ids:
            seen_ids.add(ref.item_id)
            found.append((ref.item_id, ref.canonical_url))
        remaining = remaining.replace(match.group(0), " ")
    # Strip INI [InternetShortcut] / URL= noise from .url files
    cleaned_lines = [
        ln.strip()
        for ln in remaining.splitlines()
        if ln.strip() and not ln.strip().startswith(("[InternetShortcut]", "URL="))
    ]
    note = re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()[:500]
    return found, note


def scan_drop_folder(
    drop_dir: Path,
    db: ReelDatabase,
    *,
    archive_processed: bool = True,
    max_retries: int = 3,
    allow_articles: bool = False,
) -> DropScanResult:
    """Scan drop_dir once, enqueue supported URLs, and move handled files to processed/."""
    drop_dir.mkdir(parents=True, exist_ok=True)
    processed_dir = drop_dir / "processed"
    files_processed = 0
    urls_enqueued = 0
    duplicates = 0

    for path in sorted(drop_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTS:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        refs, note = _extract_drop_file(content, allow_articles=allow_articles)
        if not refs:
            continue
        files_processed += 1
        for item_id, canonical_url in refs:
            inserted = db.enqueue_reel(
                item_id,
                canonical_url,
                source="drop_folder",
                user_note=note,
                max_retries=max_retries,
            )
            if inserted:
                urls_enqueued += 1
            else:
                duplicates += 1

        if archive_processed:
            processed_dir.mkdir(parents=True, exist_ok=True)
            dest = processed_dir / path.name
            if dest.exists():
                dest = processed_dir / f"{path.stem}_{int(time.time())}{path.suffix}"
            path.replace(dest)

    return DropScanResult(
        files_processed=files_processed,
        urls_enqueued=urls_enqueued,
        duplicates=duplicates,
    )


def watch_drop_loop(
    drop_dir: Path,
    db: ReelDatabase,
    *,
    interval_sec: float = 5.0,
    max_retries: int = 3,
    allow_articles: bool = False,
) -> None:
    """Poll drop_dir continuously until KeyboardInterrupt."""
    logger.info("Watching drop folder %s (interval=%.1fs)", drop_dir, interval_sec)
    while True:
        res = scan_drop_folder(
            drop_dir,
            db,
            max_retries=max_retries,
            allow_articles=allow_articles,
        )
        if res.urls_enqueued:
            logger.info("Drop folder queued %d items", res.urls_enqueued)
        time.sleep(interval_sec)
