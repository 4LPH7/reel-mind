"""Tests for SQLite migrations, leases, retries, dead-letter, and shared rate limit."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from reel_mind.storage.db import ReelDatabase


def test_migrations_upgrade_legacy_v1_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE reels (
                shortcode TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                creator TEXT NOT NULL DEFAULT '',
                saved_at TEXT NOT NULL DEFAULT '',
                user_note TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL,
                ingest_status TEXT NOT NULL,
                error_code TEXT NOT NULL DEFAULT '',
                error_reason TEXT NOT NULL DEFAULT '',
                retry_count INTEGER NOT NULL DEFAULT 0,
                note_path TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO reels (shortcode, url, source, ingest_status, created_at, updated_at)
            VALUES (
                'LEG1', 'https://www.instagram.com/reel/LEG1/',
                'cli', 'pending', '2026-01-01', '2026-01-01'
            );
            """
        )

    db = ReelDatabase(db_path)
    assert db.get_schema_version() == 3
    assert db.integrity_check() == "ok"
    rec = db.get_reel("LEG1")
    assert rec is not None
    assert rec.max_retries == 3


def test_leases_heartbeat_and_backoff_dead_letter(tmp_path: Path) -> None:
    db = ReelDatabase(tmp_path / "state.db")
    db.enqueue_reel("JOB1", "https://www.instagram.com/reel/JOB1/", source="cli", max_retries=2)

    claimed = db.claim_next_pending(worker_id="w1", lease_sec=60)
    assert claimed is not None
    assert claimed.lease_owner == "w1"
    assert db.claim_next_pending(worker_id="w2", lease_sec=60) is None

    assert db.renew_lease("JOB1", "w1", lease_sec=120) is True
    assert db.renew_lease("JOB1", "w2", lease_sec=120) is False

    # First retryable failure -> retry_wait
    status1 = db.mark_failed(
        "JOB1",
        error_code="rate_limited",
        reason="429",
        retryable=True,
        base_backoff_sec=1,
        max_backoff_sec=10,
    )
    assert status1 == "retry_wait"

    # Simulate backoff elapsed so w2 can claim
    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat(timespec="seconds")
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("UPDATE reels SET next_retry_at = ? WHERE shortcode = 'JOB1'", (past,))

    reclaimed = db.claim_next_pending(worker_id="w2", lease_sec=60)
    assert reclaimed is not None

    # Second retryable failure hits max_retries=2 -> dead_letter
    status2 = db.mark_failed(
        "JOB1",
        error_code="rate_limited",
        reason="429 again",
        retryable=True,
        base_backoff_sec=1,
        max_backoff_sec=10,
    )
    assert status2 == "dead_letter"
    assert db.get_stats()["dead_letter"] == 1


def test_auth_paused_alert_once_and_shared_rate_limit(tmp_path: Path) -> None:
    db = ReelDatabase(tmp_path / "state.db")
    db.set_auth_paused(True, "cookies expired")
    assert db.get_auth_state() == (True, "cookies expired")
    assert db.claim_auth_alert_once() is True
    assert db.claim_auth_alert_once() is False

    db.set_auth_paused(False)
    assert db.get_auth_state() == (False, "")
    assert db.claim_auth_alert_once() is True

    wait1 = db.reserve_fetch_slot(0.5, 0.5)
    wait2 = db.reserve_fetch_slot(0.5, 0.5)
    assert wait1 == 0.0
    assert wait2 > 0.1
