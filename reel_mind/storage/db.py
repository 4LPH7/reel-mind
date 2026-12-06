"""SQLite state store and FTS5 search index for Reel Mind."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reels (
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

CREATE INDEX IF NOT EXISTS idx_reels_status_created
ON reels (ingest_status, created_at);

CREATE VIRTUAL TABLE IF NOT EXISTS reels_fts USING fts5(
    shortcode UNINDEXED,
    title,
    core_takeaway,
    transcript,
    tags
);
"""


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(UTC).isoformat(timespec="seconds")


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
    """Thread-safe short-lived SQLite helper using WAL mode."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def enqueue_reel(
        self,
        shortcode: str,
        url: str,
        *,
        source: str,
        creator: str = "",
        saved_at: str = "",
        user_note: str = "",
    ) -> bool:
        """Insert a pending reel if absent; returns True when newly inserted."""
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO reels (
                    shortcode, url, creator, saved_at, user_note,
                    source, ingest_status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (shortcode, url, creator, saved_at, user_note, source, now, now),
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

    def recover_stuck_processing(self, stale_after_sec: int = 600) -> int:
        """Reset crashed 'processing' rows older than stale_after_sec to 'pending'."""
        cutoff = (datetime.now(UTC) - timedelta(seconds=stale_after_sec)).isoformat(
            timespec="seconds"
        )
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE reels
                SET ingest_status = 'pending', updated_at = ?
                WHERE ingest_status = 'processing' AND updated_at <= ?
                """,
                (now, cutoff),
            )
            return cur.rowcount

    def claim_next_pending(self) -> ReelRecord | None:
        """Atomically transition the oldest pending reel to 'processing'."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    """
                    SELECT * FROM reels
                    WHERE ingest_status = 'pending'
                    ORDER BY created_at ASC
                    LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT;")
                    return None
                conn.execute(
                    """
                    UPDATE reels
                    SET ingest_status = 'processing', updated_at = ?
                    WHERE shortcode = ?
                    """,
                    (now, row["shortcode"]),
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
        """Mark reel done and refresh its FTS5 entry."""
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

    def mark_failed(self, shortcode: str, *, error_code: str, reason: str) -> None:
        """Record a processing failure without crashing the batch."""
        self._set_terminal_error(
            shortcode, status="failed", error_code=error_code, reason=reason, increment_retry=True
        )

    def mark_skipped(self, shortcode: str, *, error_code: str, reason: str) -> None:
        """Mark an unsupported item (e.g., image carousel) as skipped."""
        self._set_terminal_error(
            shortcode, status="skipped", error_code=error_code, reason=reason, increment_retry=False
        )

    def _set_terminal_error(
        self,
        shortcode: str,
        *,
        status: str,
        error_code: str,
        reason: str,
        increment_retry: bool,
    ) -> None:
        now = utc_now_iso()
        retry_expr = "retry_count + 1" if increment_retry else "retry_count"
        with self._connect() as conn:
            conn.execute(
                f"""
                UPDATE reels
                SET ingest_status = ?,
                    error_code = ?,
                    error_reason = ?,
                    retry_count = {retry_expr},
                    updated_at = ?
                WHERE shortcode = ?
                """,
                (status, error_code, reason[:500], now, shortcode),
            )

    def requeue_as_pending(self, shortcode: str) -> None:
        """Return a reel to pending (e.g., when halting batch on auth_expired)."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE reels
                SET ingest_status = 'pending', updated_at = ?
                WHERE shortcode = ?
                """,
                (now, shortcode),
            )

    def reset_failed(self, error_code: str | None = None) -> int:
        """Reset failed rows back to pending for retry."""
        now = utc_now_iso()
        with self._connect() as conn:
            if error_code:
                cur = conn.execute(
                    """
                    UPDATE reels
                    SET ingest_status = 'pending', updated_at = ?
                    WHERE ingest_status = 'failed' AND error_code = ?
                    """,
                    (now, error_code),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE reels
                    SET ingest_status = 'pending', updated_at = ?
                    WHERE ingest_status = 'failed'
                    """,
                    (now,),
                )
            return cur.rowcount

    def get_reel(self, shortcode: str) -> ReelRecord | None:
        """Fetch a single reel by shortcode."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM reels WHERE shortcode = ?",
                (shortcode,),
            ).fetchone()
            return ReelRecord.from_row(row) if row else None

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
        counts = {"pending": 0, "processing": 0, "done": 0, "failed": 0, "skipped": 0, "total": 0}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ingest_status, COUNT(*) AS c FROM reels GROUP BY ingest_status"
            ).fetchall()
        for row in rows:
            status = row["ingest_status"]
            counts[status] = row["c"]
            counts["total"] += row["c"]
        return counts
