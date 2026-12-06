"""SQLite state store, processing leases, rate limiting, and FTS5 search index."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from reel_mind.storage.migrations import apply_migrations


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def utc_future_iso(seconds: float) -> str:
    """Return UTC ISO-8601 timestamp offset by seconds."""
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


@dataclass(frozen=True)
class ReelRecord:
    """Immutable snapshot of a row in the reels table."""

    shortcode: str
    url: str
    creator: str
    saved_at: str
    user_note: str
    source: str
    ingest_status: str
    error_code: str
    error_reason: str
    retry_count: int
    note_path: str
    created_at: str
    updated_at: str
    lease_owner: str = ""
    lease_expires_at: str = ""
    next_retry_at: str = ""
    max_retries: int = 3
    retryable: bool = True

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ReelRecord:
        return cls(
            shortcode=row["shortcode"],
            url=row["url"],
            creator=row["creator"],
            saved_at=row["saved_at"],
            user_note=row["user_note"],
            source=row["source"],
            ingest_status=row["ingest_status"],
            error_code=row["error_code"],
            error_reason=row["error_reason"],
            retry_count=row["retry_count"],
            note_path=row["note_path"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            next_retry_at=row["next_retry_at"],
            max_retries=row["max_retries"],
            retryable=bool(row["retryable"]),
        )


@dataclass(frozen=True)
class SearchHit:
    """Single FTS5 search result."""

    shortcode: str
    title: str
    core_takeaway: str
    tags: str
    note_path: str
    url: str


class ReelDatabase:
    """Thread-safe short-lived SQLite helper using WAL mode and migrations."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            self.schema_version = apply_migrations(conn)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
        finally:
            conn.close()

    def get_schema_version(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
            return int(row[0]) if row else 0

    def integrity_check(self) -> str:
        with self._connect() as conn:
            row = conn.execute("PRAGMA integrity_check;").fetchone()
            return str(row[0]) if row else "unknown"

    def _get_state(self, conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute("SELECT value FROM system_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def _set_state(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            """
            INSERT INTO system_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, utc_now_iso()),
        )

    def set_auth_paused(self, paused: bool, reason: str = "") -> None:
        """Persist authentication-paused state across restarts and processes."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                self._set_state(conn, "auth_paused", "1" if paused else "0")
                self._set_state(conn, "auth_paused_reason", reason[:500] if paused else "")
                if not paused:
                    self._set_state(conn, "auth_alert_sent", "0")
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_auth_state(self) -> tuple[bool, str]:
        """Return (is_paused, reason)."""
        with self._connect() as conn:
            paused = self._get_state(conn, "auth_paused", "0") == "1"
            reason = self._get_state(conn, "auth_paused_reason", "")
            return paused, reason

    def claim_auth_alert_once(self) -> bool:
        """Return True once per auth_paused incident so notifications aren't spammed."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                already = self._get_state(conn, "auth_alert_sent", "0") == "1"
                if already:
                    conn.execute("COMMIT;")
                    return False
                self._set_state(conn, "auth_alert_sent", "1")
                conn.execute("COMMIT;")
                return True
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def reserve_fetch_slot(self, min_delay_sec: float, max_delay_sec: float) -> float:
        """Reserve next shared Instagram fetch slot across CLI & webhook; return wait seconds."""
        lo = max(0.0, min_delay_sec)
        hi = max(lo, max_delay_sec)
        jitter = random.uniform(lo, hi) if hi > 0 else 0.0
        now_epoch = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                raw = self._get_state(conn, "next_fetch_allowed_epoch", "0")
                try:
                    allowed_at = float(raw)
                except ValueError:
                    allowed_at = 0.0
                start_at = max(now_epoch, allowed_at)
                wait_sec = max(0.0, start_at - now_epoch)
                self._set_state(conn, "next_fetch_allowed_epoch", f"{start_at + jitter:.3f}")
                conn.execute("COMMIT;")
                return wait_sec
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def enqueue_reel(
        self,
        shortcode: str,
        url: str,
        *,
        source: str,
        creator: str = "",
        saved_at: str = "",
        user_note: str = "",
        max_retries: int = 3,
    ) -> bool:
        """Insert a pending reel if absent; returns True when newly inserted."""
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO reels (
                    shortcode, url, creator, saved_at, user_note,
                    source, ingest_status, max_retries, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (shortcode, url, creator, saved_at, user_note, source, max_retries, now, now),
            )
            inserted = cur.rowcount == 1
            if not inserted and user_note:
                conn.execute(
                    """
                    UPDATE reels
                    SET user_note = ?, updated_at = ?
                    WHERE shortcode = ? AND user_note = ''
                    """,
                    (user_note, now, shortcode),
                )
            return inserted

    def update_user_note(self, shortcode: str, note: str) -> bool:
        """Attach or update user_note on an existing reel."""
        clean = note.strip()[:500]
        if not clean:
            return False
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE reels
                SET user_note = ?, updated_at = ?
                WHERE shortcode = ?
                """,
                (clean, utc_now_iso(), shortcode),
            )
            return cur.rowcount == 1

    def recover_stuck_processing(self, stale_after_sec: int = 600) -> int:
        """Reset expired leases or stale 'processing' rows back to 'pending'."""
        now = utc_now_iso()
        cutoff = (datetime.now(UTC) - timedelta(seconds=stale_after_sec)).isoformat(
            timespec="seconds"
        )
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE reels
                SET ingest_status = 'pending',
                    lease_owner = '',
                    lease_expires_at = '',
                    updated_at = ?
                WHERE ingest_status = 'processing'
                  AND (
                    (lease_expires_at != '' AND lease_expires_at <= ?)
                    OR updated_at <= ?
                  )
                """,
                (now, now, cutoff),
            )
            return cur.rowcount

    def has_claimable_work(self) -> bool:
        """Check whether any pending or due retry_wait item exists."""
        now = utc_now_iso()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM reels
                WHERE (
                    ingest_status = 'pending'
                    OR (ingest_status = 'retry_wait' AND (next_retry_at = '' OR next_retry_at <= ?))
                )
                AND (lease_expires_at = '' OR lease_expires_at <= ?)
                LIMIT 1
                """,
                (now, now),
            ).fetchone()
            return row is not None

    def next_retry_delay_sec(self) -> float | None:
        """Return seconds until the next retry_wait item becomes eligible, if any."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT MIN(next_retry_at) AS next_at
                FROM reels
                WHERE ingest_status = 'retry_wait' AND next_retry_at != ''
                """
            ).fetchone()
            if not row or not row["next_at"]:
                return None
            target = datetime.fromisoformat(row["next_at"])
            delta = (target - datetime.now(UTC)).total_seconds()
            return max(0.0, delta)

    def claim_next_pending(
        self,
        worker_id: str = "default",
        lease_sec: int = 300,
    ) -> ReelRecord | None:
        """Atomically claim the oldest eligible pending or due retry_wait reel."""
        now = utc_now_iso()
        lease_until = utc_future_iso(lease_sec)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    """
                    SELECT * FROM reels
                    WHERE (
                        ingest_status = 'pending'
                        OR (
                            ingest_status = 'retry_wait'
                            AND (next_retry_at = '' OR next_retry_at <= ?)
                        )
                    )
                    AND (lease_expires_at = '' OR lease_expires_at <= ?)
                    ORDER BY created_at ASC
                    LIMIT 1
                    """,
                    (now, now),
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT;")
                    return None
                conn.execute(
                    """
                    UPDATE reels
                    SET ingest_status = 'processing',
                        lease_owner = ?,
                        lease_expires_at = ?,
                        updated_at = ?
                    WHERE shortcode = ?
                    """,
                    (worker_id, lease_until, now, row["shortcode"]),
                )
                updated = conn.execute(
                    "SELECT * FROM reels WHERE shortcode = ?",
                    (row["shortcode"],),
                ).fetchone()
                conn.execute("COMMIT;")
                return ReelRecord.from_row(updated)
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def renew_lease(self, shortcode: str, worker_id: str, lease_sec: int = 300) -> bool:
        """Extend processing lease if still owned by worker_id."""
        now = utc_now_iso()
        lease_until = utc_future_iso(lease_sec)
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE reels
                SET lease_expires_at = ?, updated_at = ?
                WHERE shortcode = ? AND ingest_status = 'processing' AND lease_owner = ?
                """,
                (lease_until, now, shortcode, worker_id),
            )
            return cur.rowcount == 1

    def mark_done(
        self,
        shortcode: str,
        *,
        note_path: str,
        creator: str = "",
        title: str = "",
        core_takeaway: str = "",
        transcript: str = "",
        tags: list[str] | None = None,
    ) -> None:
        """Mark reel done, release lease, and refresh its FTS5 entry."""
        now = utc_now_iso()
        tags_text = " ".join(tags or [])
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    UPDATE reels
                    SET ingest_status = 'done',
                        note_path = ?,
                        creator = CASE WHEN ? != '' THEN ? ELSE creator END,
                        error_code = '',
                        error_reason = '',
                        lease_owner = '',
                        lease_expires_at = '',
                        next_retry_at = '',
                        updated_at = ?
                    WHERE shortcode = ?
                    """,
                    (note_path, creator, creator, now, shortcode),
                )
                conn.execute("DELETE FROM reels_fts WHERE shortcode = ?", (shortcode,))
                conn.execute(
                    """
                    INSERT INTO reels_fts (shortcode, title, core_takeaway, transcript, tags)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (shortcode, title, core_takeaway, transcript, tags_text),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def mark_failed(
        self,
        shortcode: str,
        *,
        error_code: str,
        reason: str,
        retryable: bool = False,
        base_backoff_sec: int = 30,
        max_backoff_sec: int = 3600,
    ) -> str:
        """Record failure; schedule exponential backoff retry or dead-letter."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    "SELECT retry_count, max_retries FROM reels WHERE shortcode = ?",
                    (shortcode,),
                ).fetchone()
                current_retries = int(row["retry_count"]) if row else 0
                max_retries = int(row["max_retries"]) if row else 3
                next_count = current_retries + 1

                if retryable and next_count < max_retries:
                    delay = min(max_backoff_sec, base_backoff_sec * (2**current_retries))
                    status = "retry_wait"
                    next_retry_at = utc_future_iso(delay)
                elif retryable:
                    status = "dead_letter"
                    next_retry_at = ""
                else:
                    status = "failed"
                    next_retry_at = ""

                conn.execute(
                    """
                    UPDATE reels
                    SET ingest_status = ?,
                        error_code = ?,
                        error_reason = ?,
                        retry_count = ?,
                        retryable = ?,
                        next_retry_at = ?,
                        lease_owner = '',
                        lease_expires_at = '',
                        updated_at = ?
                    WHERE shortcode = ?
                    """,
                    (
                        status,
                        error_code,
                        reason[:500],
                        next_count,
                        1 if retryable else 0,
                        next_retry_at,
                        now,
                        shortcode,
                    ),
                )
                conn.execute("COMMIT;")
                return status
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def mark_skipped(self, shortcode: str, *, error_code: str, reason: str) -> None:
        """Mark an unsupported item (e.g., image carousel) as skipped."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE reels
                SET ingest_status = 'skipped',
                    error_code = ?,
                    error_reason = ?,
                    retryable = 0,
                    lease_owner = '',
                    lease_expires_at = '',
                    next_retry_at = '',
                    updated_at = ?
                WHERE shortcode = ?
                """,
                (error_code, reason[:500], now, shortcode),
            )

    def requeue_as_pending(self, shortcode: str) -> None:
        """Return a reel to pending and release its lease."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE reels
                SET ingest_status = 'pending',
                    lease_owner = '',
                    lease_expires_at = '',
                    updated_at = ?
                WHERE shortcode = ?
                """,
                (now, shortcode),
            )

    def reset_failed(self, error_code: str | None = None) -> int:
        """Reset failed, retry_wait, and dead_letter rows back to pending."""
        now = utc_now_iso()
        statuses = "('failed', 'retry_wait', 'dead_letter')"
        with self._connect() as conn:
            if error_code:
                cur = conn.execute(
                    f"""
                    UPDATE reels
                    SET ingest_status = 'pending',
                        next_retry_at = '',
                        lease_owner = '',
                        lease_expires_at = '',
                        updated_at = ?
                    WHERE ingest_status IN {statuses} AND error_code = ?
                    """,
                    (now, error_code),
                )
            else:
                cur = conn.execute(
                    f"""
                    UPDATE reels
                    SET ingest_status = 'pending',
                        next_retry_at = '',
                        lease_owner = '',
                        lease_expires_at = '',
                        updated_at = ?
                    WHERE ingest_status IN {statuses}
                    """,
                    (now,),
                )
            return cur.rowcount

    def mark_pruned(self, shortcodes: list[str]) -> int:
        """Mark trashed reels as 'pruned' and delete their FTS5 entries."""
        if not shortcodes:
            return 0
        now = utc_now_iso()
        updated = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                for sc in shortcodes:
                    cur = conn.execute(
                        """
                        UPDATE reels
                        SET ingest_status = 'pruned',
                            note_path = '',
                            updated_at = ?
                        WHERE shortcode = ?
                        """,
                        (now, sc),
                    )
                    updated += cur.rowcount
                    conn.execute("DELETE FROM reels_fts WHERE shortcode = ?", (sc,))
                conn.execute("COMMIT;")
                return updated
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_done_notes(self) -> list[tuple[str, str]]:
        """Return (shortcode, note_path) for all reels marked done."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT shortcode, note_path FROM reels WHERE ingest_status = 'done'"
            ).fetchall()
            return [(str(r["shortcode"]), str(r["note_path"])) for r in rows]

    def mark_missing_notes(self, shortcodes: list[str]) -> int:
        """Mark done rows whose Obsidian note was deleted manually as 'missing_note'."""
        if not shortcodes:
            return 0
        now = utc_now_iso()
        updated = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                for sc in shortcodes:
                    cur = conn.execute(
                        """
                        UPDATE reels
                        SET ingest_status = 'missing_note', updated_at = ?
                        WHERE shortcode = ? AND ingest_status = 'done'
                        """,
                        (now, sc),
                    )
                    updated += cur.rowcount
                    conn.execute("DELETE FROM reels_fts WHERE shortcode = ?", (sc,))
                conn.execute("COMMIT;")
                return updated
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def record_job_event(
        self,
        shortcode: str,
        event: str,
        *,
        detail: str = "",
        duration_ms: int = 0,
    ) -> None:
        """Record structured job lifecycle telemetry."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO job_events (shortcode, event, detail, duration_ms, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (shortcode, event, detail[:500], duration_ms, utc_now_iso()),
            )

    def get_telegram_offset(self) -> int:
        """Return the last persisted Telegram update_id (0 if none)."""
        with self._connect() as conn:
            raw = self._get_state(conn, "telegram_update_offset", "0")
            try:
                return int(raw)
            except ValueError:
                return 0

    def is_telegram_update_seen(self, update_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM telegram_updates WHERE update_id = ?",
                (update_id,),
            ).fetchone()
            return row is not None

    def record_telegram_update(
        self,
        *,
        update_id: int,
        chat_id: int,
        message_id: int,
        shortcode: str = "",
        status: str,
        bot_ack_message_id: int | None = None,
    ) -> None:
        """Persist processed Telegram update_id and advance durable offset atomically."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO telegram_updates (
                        update_id, chat_id, message_id, bot_ack_message_id,
                        shortcode, status, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (update_id, chat_id, message_id, bot_ack_message_id, shortcode, status, now),
                )
                current = int(self._get_state(conn, "telegram_update_offset", "0") or "0")
                if update_id > current:
                    self._set_state(conn, "telegram_update_offset", str(update_id))
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def lookup_shortcode_by_ack(self, bot_ack_message_id: int) -> str | None:
        """Find the shortcode associated with a bot acknowledgement message ID."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT shortcode FROM telegram_updates
                WHERE bot_ack_message_id = ? AND shortcode != ''
                LIMIT 1
                """,
                (bot_ack_message_id,),
            ).fetchone()
            return str(row["shortcode"]) if row else None

    def save_reel_knowledge(
        self,
        shortcode: str,
        *,
        content_type: str,
        quality_score: int,
        confidence: float,
        facts: list[str],
        techniques: list[str],
        tools: list[str],
        relationships: list[dict[str, Any]],
        evidence: list[dict[str, Any]],
        initial_metadata: dict[str, Any] | None = None,
    ) -> None:
        """Persist structured knowledge and cross-concept edges for one Reel."""
        now = utc_now_iso()
        init_json = json.dumps(initial_metadata or {})
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT INTO reel_knowledge (
                        shortcode, content_type, quality_score, confidence,
                        facts_json, techniques_json, tools_json,
                        relationships_json, evidence_json, initial_metadata_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(shortcode) DO UPDATE SET
                        content_type = excluded.content_type,
                        quality_score = excluded.quality_score,
                        confidence = excluded.confidence,
                        facts_json = excluded.facts_json,
                        techniques_json = excluded.techniques_json,
                        tools_json = excluded.tools_json,
                        relationships_json = excluded.relationships_json,
                        evidence_json = excluded.evidence_json,
                        initial_metadata_json = CASE
                            WHEN reel_knowledge.initial_metadata_json = '{}'
                            THEN excluded.initial_metadata_json
                            ELSE reel_knowledge.initial_metadata_json
                        END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        shortcode,
                        content_type,
                        quality_score,
                        confidence,
                        json.dumps(facts),
                        json.dumps(techniques),
                        json.dumps(tools),
                        json.dumps(relationships),
                        json.dumps(evidence),
                        init_json,
                        now,
                    ),
                )
                conn.execute("DELETE FROM concept_edges WHERE shortcode = ?", (shortcode,))
                for rel in relationships:
                    src = str(rel.get("source") or "").strip()
                    relation = str(rel.get("relation") or "").strip()
                    tgt = str(rel.get("target") or "").strip()
                    ev = str(rel.get("evidence") or "").strip()
                    if src and relation and tgt:
                        conn.execute(
                            """
                            INSERT INTO concept_edges (
                                shortcode, source_concept, relation, target_concept,
                                evidence, created_at
                            )
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (shortcode, src, relation, tgt, ev, now),
                        )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_reel_knowledge(self, shortcode: str) -> dict[str, Any] | None:
        """Fetch structured knowledge payload for a shortcode."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reel_knowledge WHERE shortcode = ?",
                (shortcode,),
            ).fetchone()
            if row is None:
                return None
            return {
                "shortcode": row["shortcode"],
                "content_type": row["content_type"],
                "quality_score": row["quality_score"],
                "confidence": row["confidence"],
                "facts": json.loads(row["facts_json"]),
                "techniques": json.loads(row["techniques_json"]),
                "tools": json.loads(row["tools_json"]),
                "relationships": json.loads(row["relationships_json"]),
                "evidence": json.loads(row["evidence_json"]),
                "initial_metadata": json.loads(row["initial_metadata_json"]),
                "updated_at": row["updated_at"],
            }

    def list_all_knowledge_with_meta(self) -> list[dict[str, Any]]:
        """Join done reels with FTS text and structured knowledge for indexing/retrieval."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    r.shortcode,
                    r.url,
                    r.creator,
                    r.saved_at,
                    r.note_path,
                    COALESCE(f.title, '') AS title,
                    COALESCE(f.core_takeaway, '') AS core_takeaway,
                    COALESCE(f.transcript, '') AS transcript,
                    COALESCE(f.tags, '') AS tags,
                    COALESCE(k.content_type, 'tip') AS content_type,
                    COALESCE(k.quality_score, 3) AS quality_score,
                    COALESCE(k.facts_json, '[]') AS facts_json,
                    COALESCE(k.techniques_json, '[]') AS techniques_json,
                    COALESCE(k.tools_json, '[]') AS tools_json,
                    COALESCE(k.evidence_json, '[]') AS evidence_json,
                    COALESCE(k.initial_metadata_json, '{}') AS initial_metadata_json
                FROM reels AS r
                LEFT JOIN reels_fts AS f ON f.shortcode = r.shortcode
                LEFT JOIN reel_knowledge AS k ON k.shortcode = r.shortcode
                WHERE r.ingest_status = 'done'
                ORDER BY r.created_at DESC
                """
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            results.append(
                {
                    "shortcode": row["shortcode"],
                    "url": row["url"],
                    "creator": row["creator"],
                    "saved_at": row["saved_at"],
                    "note_path": row["note_path"],
                    "title": row["title"],
                    "core_takeaway": row["core_takeaway"],
                    "transcript": row["transcript"],
                    "tags": row["tags"],
                    "content_type": row["content_type"],
                    "quality_score": row["quality_score"],
                    "facts": json.loads(row["facts_json"]),
                    "techniques": json.loads(row["techniques_json"]),
                    "tools": json.loads(row["tools_json"]),
                    "evidence": json.loads(row["evidence_json"]),
                    "initial_metadata": json.loads(row["initial_metadata_json"]),
                }
            )
        return results

    def save_embedding(
        self,
        shortcode: str,
        *,
        model: str,
        dims: int,
        vector_bytes: bytes,
        content_hash: str,
    ) -> None:
        """Persist packed float32 embedding vector for a Reel."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO reel_embeddings (
                    shortcode, model, dims, vector, content_hash, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(shortcode) DO UPDATE SET
                    model = excluded.model,
                    dims = excluded.dims,
                    vector = excluded.vector,
                    content_hash = excluded.content_hash,
                    updated_at = excluded.updated_at
                """,
                (shortcode, model, dims, vector_bytes, content_hash, utc_now_iso()),
            )

    def get_embedding_hash(self, shortcode: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT content_hash FROM reel_embeddings WHERE shortcode = ?",
                (shortcode,),
            ).fetchone()
            return str(row["content_hash"]) if row else None

    def list_embeddings(self, model: str | None = None) -> list[tuple[str, str, int, bytes]]:
        """Return (shortcode, model, dims, vector_bytes) for stored embeddings."""
        with self._connect() as conn:
            if model:
                rows = conn.execute(
                    "SELECT shortcode, model, dims, vector FROM reel_embeddings WHERE model = ?",
                    (model,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT shortcode, model, dims, vector FROM reel_embeddings"
                ).fetchall()
        return [
            (str(r["shortcode"]), str(r["model"]), int(r["dims"]), bytes(r["vector"]))
            for r in rows
        ]

    def record_feedback(
        self,
        *,
        shortcode: str,
        field: str,
        context_snippet: str,
        ai_value: str,
        human_value: str,
        active: bool = True,
    ) -> int:
        """Store an explicit human correction record; returns row id."""
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO feedback_records (
                    shortcode, field, context_snippet, ai_value, human_value, active, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(shortcode, field, human_value) DO UPDATE SET
                    ai_value = excluded.ai_value,
                    context_snippet = excluded.context_snippet,
                    active = excluded.active
                """,
                (
                    shortcode,
                    field,
                    context_snippet[:240],
                    ai_value[:240],
                    human_value[:240],
                    1 if active else 0,
                    now,
                ),
            )
            if cur.lastrowid:
                return int(cur.lastrowid)
            row = conn.execute(
                """
                SELECT id FROM feedback_records
                WHERE shortcode = ? AND field = ? AND human_value = ?
                """,
                (shortcode, field, human_value[:240]),
            ).fetchone()
            return int(row["id"]) if row else 0

    def list_feedback(self, *, active_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        """List recorded human feedback corrections."""
        with self._connect() as conn:
            where = "WHERE active = 1" if active_only else ""
            rows = conn.execute(
                f"""
                SELECT * FROM feedback_records
                {where}
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_feedback_active(self, feedback_id: int, *, active: bool) -> bool:
        """Approve (active=True) or undo/disable (active=False) a feedback preference."""
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE feedback_records SET active = ? WHERE id = ?",
                (1 if active else 0, feedback_id),
            )
            return cur.rowcount == 1

    def list_concept_edges(self, concept: str | None = None) -> list[dict[str, Any]]:
        """List concept edges, optionally filtered case-insensitively by concept."""
        with self._connect() as conn:
            if concept:
                rows = conn.execute(
                    """
                    SELECT e.*, COALESCE(r.url, '') AS url
                    FROM concept_edges AS e
                    LEFT JOIN reels AS r ON r.shortcode = e.shortcode
                    WHERE LOWER(e.source_concept) = LOWER(?)
                       OR LOWER(e.target_concept) = LOWER(?)
                    ORDER BY e.id ASC
                    """,
                    (concept, concept),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT e.*, COALESCE(r.url, '') AS url
                    FROM concept_edges AS e
                    LEFT JOIN reels AS r ON r.shortcode = e.shortcode
                    ORDER BY e.id ASC
                    """
                ).fetchall()
        return [dict(r) for r in rows]

    def rename_concept_in_edges(self, old_name: str, new_name: str) -> int:
        """Update concept_edges references when merging or renaming a concept."""
        updated = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                cur1 = conn.execute(
                    """
                    UPDATE concept_edges
                    SET source_concept = ?
                    WHERE LOWER(source_concept) = LOWER(?)
                    """,
                    (new_name, old_name),
                )
                cur2 = conn.execute(
                    """
                    UPDATE concept_edges
                    SET target_concept = ?
                    WHERE LOWER(target_concept) = LOWER(?)
                    """,
                    (new_name, old_name),
                )
                updated = cur1.rowcount + cur2.rowcount
                conn.execute("COMMIT;")
                return updated
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_reel(self, shortcode: str) -> ReelRecord | None:
        """Fetch a single reel by shortcode."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reels WHERE shortcode = ?",
                (shortcode,),
            ).fetchone()
            return ReelRecord.from_row(row) if row else None

    def list_recent_reels(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent reels ordered by updated_at DESC for queue monitoring."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT shortcode, url, source, ingest_status, error_code, retry_count, updated_at
                FROM reels
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def remove_fts(self, shortcode: str) -> None:
        """Remove a pruned note's FTS entry."""
        with self._connect() as conn:
            conn.execute("DELETE FROM reels_fts WHERE shortcode = ?", (shortcode,))

    def search_fts(self, query: str, limit: int = 10) -> list[SearchHit]:
        """Full-text search across titles, takeaways, transcripts, and tags."""
        tokens = [tok.replace('"', '""') for tok in query.strip().split() if tok.strip()]
        if not tokens:
            return []
        match_expr = " ".join(f'"{tok}"' for tok in tokens)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    f.shortcode,
                    f.title,
                    f.core_takeaway,
                    f.tags,
                    COALESCE(r.note_path, '') AS note_path,
                    COALESCE(r.url, '') AS url
                FROM reels_fts AS f
                LEFT JOIN reels AS r ON r.shortcode = f.shortcode
                WHERE reels_fts MATCH ?
                ORDER BY bm25(reels_fts)
                LIMIT ?
                """,
                (match_expr, limit),
            ).fetchall()
        return [
            SearchHit(
                shortcode=r["shortcode"],
                title=r["title"],
                core_takeaway=r["core_takeaway"],
                tags=r["tags"],
                note_path=r["note_path"],
                url=r["url"],
            )
            for r in rows
        ]

    def get_stats(self) -> dict[str, int]:
        """Return counts grouped by ingest_status plus total."""
        counts = {
            "pending": 0,
            "retry_wait": 0,
            "processing": 0,
            "done": 0,
            "failed": 0,
            "dead_letter": 0,
            "skipped": 0,
            "pruned": 0,
            "missing_note": 0,
            "total": 0,
        }
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ingest_status, COUNT(*) AS c FROM reels GROUP BY ingest_status"
            ).fetchall()
        for row in rows:
            status = row["ingest_status"]
            counts[status] = row["c"]
            counts["total"] += row["c"]
        return counts
