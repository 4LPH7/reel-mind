"""Hybrid FTS5 + vector cosine + knowledge-graph retrieval and related-Reel finder."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from reel_mind.config import AppConfig
from reel_mind.retrieval.embeddings import (
    TOKEN_RE,
    EmbeddingProvider,
    build_reel_embedding_text,
    index_reel_embedding,
)
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import WIKILINK_RE


@dataclass(frozen=True)
class HybridHit:
    """Ranked retrieval result combining FTS5, vector similarity, and graph signals."""

    shortcode: str
    title: str
    core_takeaway: str
    score: float
    reasons: list[str]
    url: str
    note_path: str
    tags: str = ""
    facts: list[str] = field(default_factory=list)
    techniques: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)


class HybridRetriever:
    """Combines SQLite FTS5, vector cosine similarity, and graph links."""

    def __init__(
        self,
        cfg: AppConfig,
        db: ReelDatabase,
        *,
        provider: EmbeddingProvider | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.provider = provider or EmbeddingProvider(cfg)

    def _ensure_embeddings(self, meta_by_sc: dict[str, dict[str, Any]]) -> None:
        existing = {sc for sc, _, _, _ in self.db.list_embeddings()}
        for sc, item in meta_by_sc.items():
            if sc not in existing:
                index_reel_embedding(self.db, self.provider, sc, build_reel_embedding_text(item))

    def _vault_concepts_by_shortcode(self, vault_dir: Path) -> dict[str, set[str]]:
        mapping: dict[str, set[str]] = defaultdict(set)
        reels_dir = vault_dir / "reels"
        if not reels_dir.exists():
            return mapping
        for md in reels_dir.glob("*.md"):
            try:
                text = md.read_text(encoding="utf-8")
            except OSError:
                continue
            for link in WIKILINK_RE.findall(text):
                target = link.strip()
                if target and not target.startswith("assets/"):
                    mapping[md.stem].add(target.lower())
        return mapping

    def search(self, query: str, *, limit: int = 10) -> list[HybridHit]:
        """Hybrid search using RRF over FTS5, vector cosine, and graph concept/edge matches."""
        all_items = self.db.list_all_knowledge_with_meta()
        if not all_items:
            return []
        meta_by_sc = {item["shortcode"]: item for item in all_items}
        self._ensure_embeddings(meta_by_sc)

        rrf_scores: dict[str, float] = defaultdict(float)
        reasons: dict[str, list[str]] = defaultdict(list)

        # 1. FTS5 rank
        fts_hits = self.db.search_fts(query, limit=max(limit * 3, 15))
        for rank, hit in enumerate(fts_hits, start=1):
            if hit.shortcode in meta_by_sc:
                rrf_scores[hit.shortcode] += 1.0 / (60 + rank)
                reasons[hit.shortcode].append("fts")

        # 2. Vector cosine rank
        q_model, q_vec = self.provider.embed_text(query)
        q_dims = int(q_vec.shape[0])
        vec_scored: list[tuple[float, str]] = []
        for sc, _m_name, dims, raw_bytes in self.db.list_embeddings(model=q_model):
            if sc not in meta_by_sc or dims != q_dims:
                continue
            vec = np.frombuffer(raw_bytes, dtype=np.float32)
            sim = float(np.dot(q_vec, vec))
            if sim > 0.05:
                vec_scored.append((sim, sc))
        vec_scored.sort(key=lambda pair: -pair[0])
        for rank, (_sim, sc) in enumerate(vec_scored[: max(limit * 3, 15)], start=1):
            rrf_scores[sc] += 1.0 / (60 + rank)
            reasons[sc].append("vector")

        # 3. Graph & tools keyword expansion
        q_tokens = set(TOKEN_RE.findall(query.lower()))
        concepts_map = self._vault_concepts_by_shortcode(self.cfg.resolved_vault_dir)
        edge_map: dict[str, set[str]] = defaultdict(set)
        for edge in self.db.list_concept_edges():
            sc = str(edge["shortcode"])
            edge_map[sc].add(str(edge["source_concept"]).lower())
            edge_map[sc].add(str(edge["target_concept"]).lower())

        graph_scored: list[tuple[int, str]] = []
        for sc, item in meta_by_sc.items():
            bag = set(concepts_map.get(sc, set())) | edge_map.get(sc, set())
            bag |= {str(t).lower() for t in item.get("tools", [])}
            overlap = sum(
                1 for entry in bag if any(tok in entry for tok in q_tokens)
            )
            if overlap > 0:
                graph_scored.append((overlap, sc))
        graph_scored.sort(key=lambda pair: -pair[0])
        for rank, (_ov, sc) in enumerate(graph_scored[: max(limit * 2, 10)], start=1):
            rrf_scores[sc] += 0.9 / (60 + rank)
            reasons[sc].append("graph")

        ranked = sorted(rrf_scores.items(), key=lambda pair: -pair[1])[:limit]
        results: list[HybridHit] = []
        for sc, score in ranked:
            item = meta_by_sc[sc]
            results.append(
                HybridHit(
                    shortcode=sc,
                    title=item["title"] or sc,
                    core_takeaway=item["core_takeaway"],
                    score=round(score, 5),
                    reasons=reasons[sc],
                    url=item["url"],
                    note_path=item["note_path"],
                    tags=item["tags"],
                    facts=item["facts"],
                    techniques=item["techniques"],
                    tools=item["tools"],
                    evidence=item["evidence"],
                )
            )
        return results

    def find_related(self, shortcode: str, *, limit: int = 5) -> list[HybridHit]:
        """Discover Reels semantically or graph-connected to an existing Reel."""
        all_items = self.db.list_all_knowledge_with_meta()
        meta_by_sc = {item["shortcode"]: item for item in all_items}
        if shortcode not in meta_by_sc:
            return []
        self._ensure_embeddings(meta_by_sc)

        target_item = meta_by_sc[shortcode]
        target_vec: np.ndarray | None = None
        target_model = ""
        for sc, m_name, _dims, raw in self.db.list_embeddings():
            if sc == shortcode:
                target_model = m_name
                target_vec = np.frombuffer(raw, dtype=np.float32)
                break

        concepts_map = self._vault_concepts_by_shortcode(self.cfg.resolved_vault_dir)
        target_concepts = concepts_map.get(shortcode, set())
        target_tools = {str(t).lower() for t in target_item.get("tools", [])}

        scored: list[tuple[float, list[str], str]] = []
        vec_by_sc = {
            sc: np.frombuffer(raw, dtype=np.float32)
            for sc, m_name, _d, raw in self.db.list_embeddings(model=target_model or None)
        }

        for sc, item in meta_by_sc.items():
            if sc == shortcode:
                continue
            score = 0.0
            why: list[str] = []
            if target_vec is not None and sc in vec_by_sc:
                v2 = vec_by_sc[sc]
                if v2.shape == target_vec.shape:
                    sim = float(np.dot(target_vec, v2))
                    if sim > 0.05:
                        score += sim
                        why.append("vector")

            shared_concepts = target_concepts & concepts_map.get(sc, set())
            if shared_concepts:
                score += 0.25 * len(shared_concepts)
                why.append("shared_concepts")

            shared_tools = target_tools & {str(t).lower() for t in item.get("tools", [])}
            if shared_tools:
                score += 0.15 * len(shared_tools)
                why.append("shared_tools")

            if score > 0.0:
                scored.append((score, why, sc))

        scored.sort(key=lambda tup: -tup[0])
        return [
            HybridHit(
                shortcode=sc,
                title=meta_by_sc[sc]["title"] or sc,
                core_takeaway=meta_by_sc[sc]["core_takeaway"],
                score=round(score, 5),
                reasons=why,
                url=meta_by_sc[sc]["url"],
                note_path=meta_by_sc[sc]["note_path"],
                tags=meta_by_sc[sc]["tags"],
                facts=meta_by_sc[sc]["facts"],
                techniques=meta_by_sc[sc]["techniques"],
                tools=meta_by_sc[sc]["tools"],
                evidence=meta_by_sc[sc]["evidence"],
            )
            for score, why, sc in scored[:limit]
        ]
