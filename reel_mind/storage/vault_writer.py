"""Atomic Obsidian Markdown writer, concept canonicalizer, and prune helper."""

from __future__ import annotations

import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from reel_mind.storage.db import ReelDatabase

WIKILINK_RE = re.compile(r"\[\[([^\[\]|]+)(?:\|[^\[\]]+)?\]\]")
INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass(frozen=True)
class PruneResult:
    """Summary of trashed notes inspected or deleted."""

    matched: list[str]
    deleted_notes: int
    deleted_assets: int


def atomic_write_text(target: Path, content: str) -> None:
    """Write text atomically using a temporary file in the same directory."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".md", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def sanitize_filename_stem(name: str, fallback: str = "Note") -> str:
    """Sanitize a concept or note stem for Windows/POSIX filesystems."""
    cleaned = INVALID_WIN_CHARS_RE.sub("", name).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned or cleaned.upper() in WINDOWS_RESERVED_NAMES:
        return fallback
    return cleaned[:120]


def safe_child_path(parent: Path, filename: str) -> Path:
    """Resolve a direct child path and verify it does not escape parent."""
    base = parent.resolve()
    candidate = (base / filename).resolve()
    if not candidate.is_relative_to(base) or candidate == base:
        raise ValueError(f"Unsafe path traversal detected for {filename!r}")
    return candidate


def normalize_concept(name: str, aliases: dict[str, str]) -> str:
    """Normalize concept casing/aliases for graph deduplication."""
    raw = re.sub(r"\s+", " ", name.strip().strip("[]"))
    if not raw:
        return ""
    lowered = raw.lower()
    alias_map = {k.strip().lower(): v.strip() for k, v in aliases.items()}
    if lowered in alias_map:
        return sanitize_filename_stem(alias_map[lowered])
    return sanitize_filename_stem(raw)


def collect_canonical_concepts(
    vault_dir: Path,
    *,
    seed_concepts: list[str],
    max_concepts: int = 60,
) -> list[str]:
    """Return top-N canonical concepts ranked by backlink frequency plus seeds."""
    counts: Counter[str] = Counter()
    concepts_dir = vault_dir / "concepts"
    reels_dir = vault_dir / "reels"

    if concepts_dir.exists():
        for md in concepts_dir.glob("*.md"):
            counts[md.stem] += 0

    if reels_dir.exists():
        for md in reels_dir.glob("*.md"):
            try:
                text = md.read_text(encoding="utf-8")
            except OSError:
                continue
            for link in WIKILINK_RE.findall(text):
                target = link.strip()
                if target and not target.startswith("assets/"):
                    counts[target] += 1

    for seed in seed_concepts:
        stem = sanitize_filename_stem(seed)
        if stem:
            counts[stem] += 0

    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0].lower()))
    return [name for name, _ in ranked[:max_concepts]]


def _parse_frontmatter(markdown_text: str) -> dict[str, Any]:
    """Extract YAML frontmatter dictionary if present."""
    if not markdown_text.startswith("---\n"):
        return {}
    end = markdown_text.find("\n---", 4)
    if end == -1:
        return {}
    try:
        parsed = yaml.safe_load(markdown_text[4:end])
    except yaml.YAMLError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def write_reel_note(
    vault_dir: Path,
    *,
    shortcode: str,
    url: str,
    creator: str,
    saved_at: str,
    title: str,
    category: str,
    core_takeaway: str,
    action_steps: list[str],
    tags: list[str],
    concepts: list[str],
    transcript: str,
    caption: str,
    signal: str,
    user_note: str = "",
    has_thumbnail: bool = False,
    concept_aliases: dict[str, str] | None = None,
) -> Path:
    """Atomically write a Reel Markdown note and missing concept stubs."""
    aliases = concept_aliases or {}
    clean_shortcode = sanitize_filename_stem(shortcode, fallback="reel")
    reels_dir = vault_dir / "reels"
    concepts_dir = vault_dir / "concepts"

    norm_concepts: list[str] = []
    seen_lower: set[str] = set()
    for concept in concepts:
        normalized = normalize_concept(concept, aliases)
        if normalized and normalized.lower() not in seen_lower:
            seen_lower.add(normalized.lower())
            norm_concepts.append(normalized)

    frontmatter: dict[str, Any] = {
        "id": clean_shortcode,
        "title": title.strip() or clean_shortcode,
        "url": url,
        "creator": creator,
        "saved_at": saved_at,
        "category": category,
        "tags": tags,
        "status": "inbox",
        "signal": signal,
    }
    if has_thumbnail:
        frontmatter["cover"] = f"[[assets/{clean_shortcode}.jpg]]"

    yaml_block = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    lines = ["---", yaml_block, "---", "", f"# {frontmatter['title']}", ""]

    if has_thumbnail:
        lines.extend([f"![[assets/{clean_shortcode}.jpg|280]]", ""])

    lines.append(f"**Core Takeaway:** {core_takeaway.strip()}")
    if user_note.strip():
        lines.extend(["", f"> **My Note:** {user_note.strip()}"])

    if action_steps:
        lines.extend(["", "### Action Steps"])
        for step in action_steps:
            if step.strip():
                lines.append(f"- [ ] {step.strip()}")

    if norm_concepts:
        links = " · ".join(f"[[{c}]]" for c in norm_concepts)
        lines.extend(["", "### Connected Concepts", links])

    details_parts: list[str] = []
    if caption.strip():
        details_parts.append(f"**Caption:**\n{caption.strip()}")
    if transcript.strip():
        details_parts.append(f"**Transcript:**\n{transcript.strip()}")
    details_body = (
        "\n\n".join(details_parts)
        if details_parts
        else "_No speech or caption captured._"
    )
    lines.extend(
        [
            "",
            "<details><summary>Transcript & Caption</summary>",
            "",
            details_body,
            "",
            "</details>",
            "",
        ]
    )

    note_path = safe_child_path(reels_dir, f"{clean_shortcode}.md")
    atomic_write_text(note_path, "\n".join(lines))

    for concept in norm_concepts:
        concept_path = safe_child_path(concepts_dir, f"{concept}.md")
        if not concept_path.exists():
            stub_fm = yaml.safe_dump({"type": "concept"}, sort_keys=False).strip()
            stub = f"---\n{stub_fm}\n---\n\n# {concept}\n"
            atomic_write_text(concept_path, stub)

    return note_path


def prune_trashed(
    vault_dir: Path,
    *,
    db: ReelDatabase | None = None,
    dry_run: bool = True,
) -> PruneResult:
    """Delete notes with frontmatter status == 'trash' and their thumbnail assets."""
    reels_dir = vault_dir / "reels"
    assets_dir = vault_dir / "assets"
    matched: list[str] = []
    deleted_notes = 0
    deleted_assets = 0

    if not reels_dir.exists():
        return PruneResult(matched=[], deleted_notes=0, deleted_assets=0)

    for md in sorted(reels_dir.glob("*.md")):
        try:
            fm = _parse_frontmatter(md.read_text(encoding="utf-8"))
        except OSError:
            continue
        if str(fm.get("status", "")).strip().lower() != "trash":
            continue
        shortcode = str(fm.get("id") or md.stem)
        matched.append(shortcode)
        if dry_run:
            continue

        md.unlink(missing_ok=True)
        deleted_notes += 1

        asset = assets_dir / f"{sanitize_filename_stem(shortcode, fallback=md.stem)}.jpg"
        if asset.exists():
            asset.unlink(missing_ok=True)
            deleted_assets += 1
        if db is not None:
            db.remove_fts(shortcode)

    return PruneResult(matched=matched, deleted_notes=deleted_notes, deleted_assets=deleted_assets)
