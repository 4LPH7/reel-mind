"""SQLite repository mixin for knowledge graph, embeddings, and feedback records."""

from __future__ import annotations

import json
import sqlite3
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class KnowledgeStoreMixin:
    """Provides structured knowledge, vector embedding, and feedback methods."""

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:  # pragma: no cover
        raise NotImplementedError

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
        now = _utc_now_iso()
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
        return [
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
            for row in rows
        ]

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
                (shortcode, model, dims, vector_bytes, content_hash, _utc_now_iso()),
            )

    def get_embedding_meta(self, shortcode: str) -> tuple[str, str] | None:
        """Return (content_hash, model) of the stored embedding, or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT content_hash, model FROM reel_embeddings WHERE shortcode = ?",
                (shortcode,),
            ).fetchone()
            return (str(row["content_hash"]), str(row["model"])) if row else None

    def embedding_counts_by_model(self) -> dict[str, int]:
        """Return stored embedding row counts keyed by model id, largest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT model, COUNT(*) AS n FROM reel_embeddings GROUP BY model ORDER BY n DESC"
            ).fetchall()
        return {str(r["model"]): int(r["n"]) for r in rows}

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
        now = _utc_now_iso()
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
