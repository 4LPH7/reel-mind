"""Versioned SQLite schema migrations for Reel Mind."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

MIGRATION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _migrate_0001_initial(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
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
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_reels_status_created
        ON reels (ingest_status, created_at);
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS reels_fts USING fts5(
            shortcode UNINDEXED,
            title,
            core_takeaway,
            transcript,
            tags
        );
        """
    )


def _add_column_if_missing(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_0002_leases_retries_and_state(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(conn, "reels", "lease_owner", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "reels", "lease_expires_at", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "reels", "next_retry_at", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "reels", "max_retries", "INTEGER NOT NULL DEFAULT 3")
    _add_column_if_missing(conn, "reels", "retryable", "INTEGER NOT NULL DEFAULT 1")

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_reels_claimable
        ON reels (ingest_status, next_retry_at, created_at);
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS telegram_updates (
            update_id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            bot_ack_message_id INTEGER,
            shortcode TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_tg_ack_msg
        ON telegram_updates (bot_ack_message_id);
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shortcode TEXT NOT NULL,
            event TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            duration_ms INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        """
    )


def _migrate_0003_knowledge_graph(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reel_knowledge (
            shortcode TEXT PRIMARY KEY,
            content_type TEXT NOT NULL DEFAULT 'tip',
            quality_score INTEGER NOT NULL DEFAULT 3,
            confidence REAL NOT NULL DEFAULT 0.8,
            facts_json TEXT NOT NULL DEFAULT '[]',
            techniques_json TEXT NOT NULL DEFAULT '[]',
            tools_json TEXT NOT NULL DEFAULT '[]',
            relationships_json TEXT NOT NULL DEFAULT '[]',
            evidence_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS concept_edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shortcode TEXT NOT NULL,
            source_concept TEXT NOT NULL,
            relation TEXT NOT NULL,
            target_concept TEXT NOT NULL,
            evidence TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_concept_edges_src
        ON concept_edges (source_concept);
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_concept_edges_tgt
        ON concept_edges (target_concept);
        """
    )


def _migrate_0004_retrieval_and_feedback(conn: sqlite3.Connection) -> None:
    _add_column_if_missing(
        conn, "reel_knowledge", "initial_metadata_json", "TEXT NOT NULL DEFAULT '{}'"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reel_embeddings (
            shortcode TEXT PRIMARY KEY,
            model TEXT NOT NULL,
            dims INTEGER NOT NULL,
            vector BLOB NOT NULL,
            content_hash TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feedback_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shortcode TEXT NOT NULL,
            field TEXT NOT NULL,
            context_snippet TEXT NOT NULL DEFAULT '',
            ai_value TEXT NOT NULL,
            human_value TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            UNIQUE(shortcode, field, human_value)
        );
        """
    )


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "initial", _migrate_0001_initial),
    (2, "leases_retries_and_state", _migrate_0002_leases_retries_and_state),
    (3, "knowledge_graph", _migrate_0003_knowledge_graph),
    (4, "retrieval_and_feedback", _migrate_0004_retrieval_and_feedback),
]


def apply_migrations(conn: sqlite3.Connection) -> int:
    """Apply pending SQLite migrations atomically and return current schema version."""
    conn.execute(MIGRATION_TABLE_SQL)
    applied = {
        row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    for version, name, fn in MIGRATIONS:
        if version in applied:
            continue
        conn.execute("BEGIN IMMEDIATE;")
        try:
            fn(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, _now_iso()),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(row[0]) if row else 0
