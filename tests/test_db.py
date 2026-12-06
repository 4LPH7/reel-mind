"""Tests for SQLite state tracking, crash recovery, and FTS5 search."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from reel_mind.storage.db import ReelDatabase


def test_claim_mark_done_and_fts_search(tmp_path: Path) -> None:
    db = ReelDatabase(tmp_path / "state.db")
    assert db.enqueue_reel("SC001", "https://www.instagram.com/reel/SC001/", source="cli")
    assert not db.enqueue_reel(
        "SC001", "https://www.instagram.com/reel/SC001/", source="cli", user_note="homelab proxy"
    )

    claimed = db.claim_next_pending()
    assert claimed is not None
    assert claimed.shortcode == "SC001"
    assert claimed.ingest_status == "processing"
    assert claimed.user_note == "homelab proxy"
    assert db.claim_next_pending() is None

    db.mark_done(
        "SC001",
        note_path="vault/reels/SC001.md",
        creator="@caddy",
        title="Zero-Config Caddy Proxy",
        core_takeaway="Replace nginx with 3-line Caddyfile",
        transcript="Use reverse_proxy localhost:8080 for automatic HTTPS",
        tags=["docker", "self-hosting"],
    )

    hits = db.search_fts("Caddyfile HTTPS")
    assert len(hits) == 1
    assert hits[0].shortcode == "SC001"
    assert hits[0].note_path == "vault/reels/SC001.md"

    db.remove_fts("SC001")
    assert db.search_fts("Caddyfile") == []


def test_recover_stuck_processing_and_reset_failed(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    db = ReelDatabase(db_path)
    db.enqueue_reel("STUCK1", "https://www.instagram.com/reel/STUCK1/", source="cli")
    db.claim_next_pending()

    stale_ts = (datetime.now(UTC) - timedelta(minutes=20)).isoformat(timespec="seconds")
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE reels SET updated_at = ? WHERE shortcode = 'STUCK1'", (stale_ts,))

    recovered = db.recover_stuck_processing(stale_after_sec=600)
    assert recovered == 1
    assert db.get_reel("STUCK1").ingest_status == "pending"

    db.claim_next_pending()
    db.mark_failed("STUCK1", error_code="rate_limited", reason="429")
    assert db.reset_failed(error_code="deleted") == 0
    assert db.reset_failed(error_code="rate_limited") == 1
    assert db.get_reel("STUCK1").ingest_status == "pending"
