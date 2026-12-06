"""Detect Obsidian human edits as explicit, reversible classification feedback."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import WIKILINK_RE


@dataclass(frozen=True)
class FeedbackSyncSummary:
    """Count of notes scanned and human corrections recorded."""

    scanned: int
    recorded: int


@dataclass(frozen=True)
class LowSignalRecommendation:
    """Non-destructive recommendation for low-quality inbox Reels."""

    shortcode: str
    title: str
    quality_score: int
    note_path: str
    core_takeaway: str


def _parse_frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end == -1:
        return {}
    try:
        parsed = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _extract_connected_concepts(text: str) -> list[str]:
    match = re.search(
        r"### Connected Concepts\s*\n([^\n]+)",
        text,
        flags=re.MULTILINE,
    )
    if not match:
        return []
    return sorted({c.strip() for c in WIKILINK_RE.findall(match.group(1)) if c.strip()})


def _resolve_note_path(item: dict[str, Any], vault_dir: Path, shortcode: str) -> Path:
    return (
        Path(item["note_path"])
        if item["note_path"]
        else (vault_dir / "reels" / f"{shortcode}.md")
    )


def sync_feedback_from_vault(
    vault_dir: Path,
    db: ReelDatabase,
    *,
    auto_activate: bool = True,
) -> FeedbackSyncSummary:
    """Compare Obsidian note edits against AI initial_metadata snapshots."""
    items = db.list_all_knowledge_with_meta()
    scanned = 0
    recorded = 0

    for item in items:
        init_meta = item.get("initial_metadata") or {}
        if not init_meta:
            continue
        sc = item["shortcode"]
        note_path = _resolve_note_path(item, vault_dir, sc)
        if not note_path.exists():
            continue

        scanned += 1
        text = note_path.read_text(encoding="utf-8")
        fm = _parse_frontmatter(text)
        if not fm:
            continue
        snippet = f"{item['title']}: {item['core_takeaway']}"[:200]

        for scalar_field in ("category", "content_type", "quality_score"):
            if scalar_field not in init_meta or scalar_field not in fm:
                continue
            ai_val = str(init_meta[scalar_field]).strip()
            human_val = str(fm[scalar_field]).strip()
            if ai_val and human_val and ai_val != human_val:
                db.record_feedback(
                    shortcode=sc,
                    field=scalar_field,
                    context_snippet=snippet,
                    ai_value=ai_val,
                    human_value=human_val,
                    active=auto_activate,
                )
                recorded += 1

        if "concepts" in init_meta:
            ai_concepts = sorted({str(c).strip() for c in init_meta["concepts"] if str(c).strip()})
            human_concepts = _extract_connected_concepts(text)
            if human_concepts and ai_concepts != human_concepts:
                db.record_feedback(
                    shortcode=sc,
                    field="concepts",
                    context_snippet=snippet,
                    ai_value=", ".join(ai_concepts),
                    human_value=", ".join(human_concepts),
                    active=auto_activate,
                )
                recorded += 1

    return FeedbackSyncSummary(scanned=scanned, recorded=recorded)


def format_feedback_examples(db: ReelDatabase, *, limit: int = 8) -> str:
    """Format active human corrections into concise prompt guidance."""
    rows = db.list_feedback(active_only=True, limit=limit)
    if not rows:
        return ""
    lines = [
        f"- [{r['field']}] {r['context_snippet']} -> prefer '{r['human_value']}' "
        f"(over '{r['ai_value']}')"
        for r in rows
    ]
    return "\n".join(lines)


def find_low_signal_recommendations(
    vault_dir: Path,
    db: ReelDatabase,
    *,
    max_score: int = 2,
) -> list[LowSignalRecommendation]:
    """Recommend low-quality inbox Reels without modifying or trashing any file."""
    recs: list[LowSignalRecommendation] = []
    for item in db.list_all_knowledge_with_meta():
        sc = item["shortcode"]
        note_path = _resolve_note_path(item, vault_dir, sc)
        if not note_path.exists():
            continue
        fm = _parse_frontmatter(note_path.read_text(encoding="utf-8"))
        status = str(fm.get("status", "inbox")).strip().lower()
        try:
            score = int(fm.get("quality_score", item.get("quality_score", 3)))
        except (TypeError, ValueError):
            score = int(item.get("quality_score", 3))
        if status == "inbox" and score <= max_score:
            recs.append(
                LowSignalRecommendation(
                    shortcode=sc,
                    title=str(fm.get("title") or item["title"] or sc),
                    quality_score=score,
                    note_path=str(note_path),
                    core_takeaway=item["core_takeaway"],
                )
            )
    return sorted(recs, key=lambda r: (r.quality_score, r.shortcode))
