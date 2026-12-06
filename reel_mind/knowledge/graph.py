"""Knowledge graph inspection and cross-Reel provenance queries."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reel_mind.knowledge.concepts import collect_concept_backlinks
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import WIKILINK_RE


@dataclass(frozen=True)
class ConceptSummary:
    """Overview metrics for a single concept node."""

    name: str
    reel_count: int
    edge_count: int


@dataclass(frozen=True)
class ConceptNeighborhood:
    """Connected Reels, graph edges, facts, tools, and evidence for a concept."""

    concept: str
    linked_reels: list[str]
    edges: list[dict[str, Any]]
    tools: list[str]
    facts: list[tuple[str, str]]
    evidence: list[tuple[str, dict[str, Any]]]


def list_concept_summaries(vault_dir: Path, db: ReelDatabase) -> list[ConceptSummary]:
    """List concepts sorted by reel backlinks and edge count."""
    counts = collect_concept_backlinks(vault_dir)
    all_edges = db.list_concept_edges()
    edge_counts: dict[str, int] = {}
    for edge in all_edges:
        for col in ("source_concept", "target_concept"):
            name = str(edge[col]).strip()
            if name:
                edge_counts[name] = edge_counts.get(name, 0) + 1
                counts.setdefault(name, 0)

    summaries = [
        ConceptSummary(
            name=name,
            reel_count=counts[name],
            edge_count=edge_counts.get(name, 0),
        )
        for name in counts
    ]
    return sorted(summaries, key=lambda s: (-s.reel_count, -s.edge_count, s.name.lower()))


def get_concept_neighborhood(
    vault_dir: Path,
    db: ReelDatabase,
    concept: str,
) -> ConceptNeighborhood:
    """Inspect all Reels, edges, facts, tools, and timestamped evidence for a concept."""
    reels_dir = vault_dir / "reels"
    linked_reels: list[str] = []
    if reels_dir.exists():
        for md in sorted(reels_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8")
            links = {lnk.strip().lower() for lnk in WIKILINK_RE.findall(text)}
            if concept.strip().lower() in links:
                linked_reels.append(md.stem)

    edges = db.list_concept_edges(concept)
    for edge in edges:
        sc = str(edge["shortcode"])
        if sc and sc not in linked_reels:
            linked_reels.append(sc)

    facts: list[tuple[str, str]] = []
    tools: list[str] = []
    seen_tools: set[str] = set()
    evidence: list[tuple[str, dict[str, Any]]] = []

    for sc in linked_reels:
        k = db.get_reel_knowledge(sc)
        if not k:
            continue
        for f in k.get("facts", []):
            facts.append((sc, str(f)))
        for t in k.get("tools", []):
            ts = str(t).strip()
            if ts and ts.lower() not in seen_tools:
                seen_tools.add(ts.lower())
                tools.append(ts)
        for ev in k.get("evidence", []):
            if isinstance(ev, dict):
                evidence.append((sc, ev))

    return ConceptNeighborhood(
        concept=concept,
        linked_reels=linked_reels,
        edges=edges,
        tools=tools,
        facts=facts,
        evidence=evidence,
    )
