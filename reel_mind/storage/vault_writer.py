"""Atomic Obsidian Markdown writer, concept canonicalizer, reconcile, and prune."""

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

CONCEPT_EMBED_BASE = """```base
filters:
  and:
    - file.inFolder("reels")
    - file.hasLink(this.file)

views:
  - type: cards
    name: Related Reels
    image: note.cover
    order:
      - note.title
      - note.status
      - note.saved_at
```"""


@dataclass(frozen=True)
class PruneResult:
    """Summary of trashed notes and orphaned assets inspected or deleted."""

    matched: list[str]
    deleted_notes: int
    deleted_assets: int
    deleted_orphan_assets: int = 0


@dataclass(frozen=True)
class ReconcileResult:
    """Summary of DB <-> vault reconciliation."""

    missing_notes: list[str]
    orphan_assets_removed: int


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
            seen_in_file: set[str] = set()
            for link in WIKILINK_RE.findall(text):
                target = link.strip()
                if target and not target.startswith("assets/") and target not in seen_in_file:
                    seen_in_file.add(target)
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


def build_concept_note_content(concept: str) -> str:
    """Build concept note with embedded Obsidian Base showing related Reels."""
    stub_fm = yaml.safe_dump({"type": "concept", "title": concept}, sort_keys=False).strip()
    return (
        f"---\n{stub_fm}\n---\n\n# {concept}\n\n"
        f"<!-- reel-mind:auto:start -->\n## Related Reels\n\n{CONCEPT_EMBED_BASE}\n"
        f"<!-- reel-mind:auto:end -->\n"
    )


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
    content_type: str = "tip",
    quality_score: int = 3,
    confidence: float = 0.8,
    facts: list[str] | None = None,
    techniques: list[str] | None = None,
    tools: list[str] | None = None,
    relationships: list[dict[str, Any]] | None = None,
    evidence: list[dict[str, Any]] | None = None,
) -> Path:
    """Atomically write a Reel Markdown note and missing concept Base stubs."""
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
        "content_type": content_type,
        "quality_score": quality_score,
        "confidence": confidence,
        "tags": tags,
        "status": "inbox",
        "signal": signal,
    }
    if tools:
        frontmatter["tools"] = tools
    if has_thumbnail:
        frontmatter["cover"] = f"[[assets/{clean_shortcode}.jpg]]"

    yaml_block = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    lines = ["---", yaml_block, "---", "", f"# {frontmatter['title']}", ""]

    if has_thumbnail:
        lines.extend([f"![[assets/{clean_shortcode}.jpg|280]]", ""])

    lines.append(f"**Core Takeaway:** {core_takeaway.strip()}")
    if user_note.strip():
        lines.extend(["", f"> **My Note:** {user_note.strip()}"])

    if facts:
        lines.extend(["", "### Key Facts", *(f"- {f}" for f in facts if f.strip())])

    if techniques:
        lines.extend(["", "### Techniques", *(f"- {t}" for t in techniques if t.strip())])

    if action_steps:
        lines.extend(["", "### Action Steps"])
        for step in action_steps:
            if step.strip():
                lines.append(f"- [ ] {step.strip()}")

    if tools:
        lines.extend(["", "### Tools", ", ".join(f"`{t}`" for t in tools if t.strip())])

    if relationships:
        lines.extend(["", "### Knowledge Graph Relationships"])
        for rel in relationships:
            src = normalize_concept(str(rel.get("source") or ""), aliases)
            tgt = normalize_concept(str(rel.get("target") or ""), aliases)
            relation = str(rel.get("relation") or "").strip()
            if src and tgt and relation:
                lines.append(f"- [[{src}]] —*{relation}*→ [[{tgt}]]")

    if norm_concepts:
        links = " · ".join(f"[[{c}]]" for c in norm_concepts)
        lines.extend(["", "### Connected Concepts", links])

    if evidence:
        lines.extend(["", "### Evidence & Timestamps"])
        for ev in evidence:
            claim = str(ev.get("claim") or "").strip()
            s = ev.get("start_seconds")
            e = ev.get("end_seconds")
            ts = f" `[{int(s)}s-{int(e)}s]`" if s is not None and e is not None else ""
            if claim:
                lines.append(f"- {claim}{ts}")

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
            atomic_write_text(concept_path, build_concept_note_content(concept))

    return note_path


def patch_note_user_note(note_path: Path, user_note: str) -> bool:
    """Attach or update '> **My Note:**' inside an existing Reel note atomically."""
    clean = user_note.strip()
    if not clean or not note_path.exists():
        return False
    text = note_path.read_text(encoding="utf-8")
    note_line = f"> **My Note:** {clean}"
    if re.search(r"^> \*\*My Note:\*\* .*$", text, flags=re.MULTILINE):
        updated = re.sub(
            r"^> \*\*My Note:\*\* .*$",
            note_line,
            text,
            count=1,
            flags=re.MULTILINE,
        )
    elif "**Core Takeaway:**" in text:
        updated = re.sub(
            r"(\*\*Core Takeaway:\*\* [^\n]+)",
            rf"\1\n\n{note_line}",
            text,
            count=1,
        )
    else:
        updated = f"{text.rstrip()}\n\n{note_line}\n"
    atomic_write_text(note_path, updated)
    return True


def _sweep_orphan_assets(vault_dir: Path, *, dry_run: bool) -> int:
    reels_dir = vault_dir / "reels"
    assets_dir = vault_dir / "assets"
    if not assets_dir.exists():
        return 0
    active_stems = {p.stem for p in reels_dir.glob("*.md")} if reels_dir.exists() else set()
    removed = 0
    for asset in sorted(assets_dir.glob("*")):
        if not asset.is_file() or asset.name.startswith("."):
            continue
        if asset.stem not in active_stems:
            if not dry_run:
                asset.unlink(missing_ok=True)
            removed += 1
    return removed


def prune_trashed(
    vault_dir: Path,
    *,
    db: ReelDatabase | None = None,
    dry_run: bool = True,
) -> PruneResult:
    """Delete notes with status == 'trash', mark DB rows pruned, and sweep orphan assets."""
    reels_dir = vault_dir / "reels"
    assets_dir = vault_dir / "assets"
    matched: list[str] = []
    deleted_notes = 0
    deleted_assets = 0

    if reels_dir.exists():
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

    if not dry_run and db is not None and matched:
        db.mark_pruned(matched)

    orphan_removed = _sweep_orphan_assets(vault_dir, dry_run=dry_run)
    return PruneResult(
        matched=matched,
        deleted_notes=deleted_notes,
        deleted_assets=deleted_assets,
        deleted_orphan_assets=orphan_removed,
    )


def reconcile_vault(
    vault_dir: Path,
    db: ReelDatabase,
    *,
    dry_run: bool = False,
) -> ReconcileResult:
    """Reconcile done DB rows against vault/reels/*.md and remove orphaned thumbnails."""
    missing: list[str] = []
    for shortcode, note_path in db.list_done_notes():
        expected = Path(note_path) if note_path else (vault_dir / "reels" / f"{shortcode}.md")
        if not expected.exists():
            missing.append(shortcode)

    if not dry_run and missing:
        db.mark_missing_notes(missing)

    orphan_assets = _sweep_orphan_assets(vault_dir, dry_run=dry_run)
    return ReconcileResult(missing_notes=missing, orphan_assets_removed=orphan_assets)


VALID_TRIAGE_STATUSES = {"inbox", "actionable", "reference", "archived", "trash"}


def list_inbox_notes(vault_dir: Path, *, limit: int = 50) -> list[dict[str, Any]]:
    """Read inbox Reel notes from Obsidian frontmatter for keyboard triage."""
    reels_dir = vault_dir / "reels"
    assets_dir = vault_dir / "assets"
    if not reels_dir.exists():
        return []

    items: list[dict[str, Any]] = []
    for md in sorted(reels_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        fm = _parse_frontmatter(text)
        if str(fm.get("status", "")).strip().lower() != "inbox":
            continue
        shortcode = str(fm.get("id") or md.stem)
        takeaway_match = re.search(r"\*\*Core Takeaway:\*\*\s*([^\n]+)", text)
        takeaway = takeaway_match.group(1).strip() if takeaway_match else ""
        cover_name = f"{sanitize_filename_stem(shortcode, fallback=md.stem)}.jpg"
        has_cover = (assets_dir / cover_name).exists()
        items.append(
            {
                "shortcode": shortcode,
                "title": str(fm.get("title") or shortcode),
                "category": str(fm.get("category") or "Other"),
                "creator": str(fm.get("creator") or ""),
                "saved_at": str(fm.get("saved_at") or ""),
                "quality_score": fm.get("quality_score", 3),
                "url": str(fm.get("url") or ""),
                "tags": list(fm.get("tags") or []),
                "core_takeaway": takeaway,
                "has_cover": has_cover,
            }
        )
        if len(items) >= limit:
            break
    return items


def set_note_triage_status(vault_dir: Path, shortcode: str, new_status: str) -> bool:
    """Atomically update a Reel note's frontmatter status in Obsidian."""
    clean_status = new_status.strip().lower()
    if clean_status not in VALID_TRIAGE_STATUSES:
        raise ValueError(f"Invalid triage status: {new_status!r}")
    clean_sc = sanitize_filename_stem(shortcode, fallback="reel")
    note_path = safe_child_path(vault_dir / "reels", f"{clean_sc}.md")
    if not note_path.exists():
        return False
    text = note_path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return False
    end = text.find("\n---", 4)
    if end == -1:
        return False
    fm = yaml.safe_load(text[4:end])
    if not isinstance(fm, dict):
        return False
    fm["status"] = clean_status
    yaml_block = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
    body = text[end + 4 :].lstrip("\n")
    atomic_write_text(note_path, f"---\n{yaml_block}\n---\n\n{body}")
    return True
