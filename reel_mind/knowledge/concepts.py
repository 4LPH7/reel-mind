"""Canonical concept deduplication, merging, renaming, and dashboard synthesis."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import (
    CONCEPT_EMBED_BASE,
    WIKILINK_RE,
    atomic_write_text,
    safe_child_path,
    sanitize_filename_stem,
)

AUTO_START = "<!-- reel-mind:auto:start -->"
AUTO_END = "<!-- reel-mind:auto:end -->"


@dataclass(frozen=True)
class DuplicateGroup:
    """Suggested canonical target and duplicate concept names to merge into it."""

    target: str
    duplicates: list[str]
    reason: str


@dataclass(frozen=True)
class ConceptOpResult:
    """Result of merging or renaming a concept across the vault and DB."""

    source: str
    target: str
    notes_updated: int
    edges_updated: int
    source_deleted: bool


def _canonical_key(name: str) -> str:
    """Normalize casing, punctuation, and simple English plurals for matching."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    tokens = cleaned.split()
    norm_tokens: list[str] = []
    for tok in tokens:
        if len(tok) > 4 and tok.endswith("ies"):
            tok = tok[:-3] + "y"
        elif len(tok) > 4 and tok.endswith("ses"):
            tok = tok[:-2]
        elif len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        norm_tokens.append(tok)
    return "".join(norm_tokens)


def collect_concept_backlinks(vault_dir: Path) -> Counter[str]:
    """Count [[Concept]] backlinks across vault/reels/*.md plus concept stubs."""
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
    return counts


def find_duplicate_concepts(
    vault_dir: Path,
    *,
    concept_aliases: dict[str, str] | None = None,
    similarity_threshold: float = 0.88,
) -> list[DuplicateGroup]:
    """Detect duplicate/near-duplicate concepts for deduplication."""
    counts = collect_concept_backlinks(vault_dir)
    if not counts:
        return []
    aliases = {k.strip().lower(): v.strip() for k, v in (concept_aliases or {}).items()}

    buckets: dict[str, list[str]] = defaultdict(list)
    for name in sorted(counts):
        aliased = aliases.get(name.lower(), name)
        key = _canonical_key(aliased)
        if key:
            buckets[key].append(name)

    groups: list[DuplicateGroup] = []
    claimed: set[str] = set()
    for _key, members in sorted(buckets.items()):
        if len(members) < 2:
            continue
        ranked = sorted(members, key=lambda n: (-counts[n], len(n), n.lower()))
        target = aliases.get(ranked[0].lower(), ranked[0])
        dups = [m for m in ranked if m != target]
        if dups:
            groups.append(DuplicateGroup(target=target, duplicates=dups, reason="normalized_match"))
            claimed.update(members)

    remaining = [n for n in sorted(counts) if n not in claimed]
    for i, a in enumerate(remaining):
        if a in claimed:
            continue
        close: list[str] = []
        for b in remaining[i + 1 :]:
            if b in claimed:
                continue
            ratio = SequenceMatcher(None, a.lower(), b.lower()).ratio()
            if ratio >= similarity_threshold:
                close.append(b)
        if close:
            cluster = [a, *close]
            ranked = sorted(cluster, key=lambda n: (-counts[n], len(n), n.lower()))
            target = ranked[0]
            dups = [m for m in ranked if m != target]
            groups.append(DuplicateGroup(target=target, duplicates=dups, reason="fuzzy_similarity"))
            claimed.update(cluster)

    return groups


def _rewrite_wikilinks(text: str, source: str, target: str) -> tuple[str, bool]:
    """Replace [[source]] or [[source|label]] case-insensitively with [[target...]]."""
    pattern = re.compile(rf"\[\[{re.escape(source)}(\|[^\[\]]+)?\]\]", re.IGNORECASE)

    def _sub(match: re.Match[str]) -> str:
        suffix = match.group(1) or ""
        return f"[[{target}{suffix}]]"

    updated, count = pattern.subn(_sub, text)
    return updated, count > 0


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text
    try:
        fm = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        return {}, text
    body = text[end + 4 :].lstrip("\n")
    return (fm if isinstance(fm, dict) else {}), body


def _render_frontmatter_and_body(fm: dict[str, Any], body: str) -> str:
    yaml_block = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{yaml_block}\n---\n\n{body.strip()}\n"


def _persist_alias_in_config(config_path: Path, source: str, target: str) -> None:
    if not config_path.exists():
        return
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return
    tax = loaded.setdefault("taxonomy", {})
    aliases = tax.setdefault("concept_aliases", {})
    if isinstance(aliases, dict):
        aliases[source.lower()] = target
        atomic_write_text(config_path, yaml.safe_dump(loaded, sort_keys=False, allow_unicode=True))


def merge_concepts(
    vault_dir: Path,
    db: ReelDatabase,
    *,
    source: str,
    target: str,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> ConceptOpResult:
    """Merge source concept into target across vault links, concept files, and DB edges."""
    clean_src = sanitize_filename_stem(source)
    clean_tgt = sanitize_filename_stem(target)
    if clean_src.lower() == clean_tgt.lower():
        return ConceptOpResult(
            source=clean_src,
            target=clean_tgt,
            notes_updated=0,
            edges_updated=0,
            source_deleted=False,
        )

    notes_updated = 0
    for folder in ("reels", "concepts"):
        directory = vault_dir / folder
        if not directory.exists():
            continue
        for md in sorted(directory.glob("*.md")):
            if folder == "concepts" and md.stem.lower() == clean_src.lower():
                continue
            content = md.read_text(encoding="utf-8")
            updated, changed = _rewrite_wikilinks(content, clean_src, clean_tgt)
            if changed:
                notes_updated += 1
                if not dry_run:
                    atomic_write_text(md, updated)

    concepts_dir = vault_dir / "concepts"
    src_path = safe_child_path(concepts_dir, f"{clean_src}.md")
    tgt_path = safe_child_path(concepts_dir, f"{clean_tgt}.md")

    edges_updated = 0
    source_deleted = False

    if not dry_run:
        edges_updated = db.rename_concept_in_edges(clean_src, clean_tgt)
        if tgt_path.exists():
            tgt_fm, tgt_body = _split_frontmatter(tgt_path.read_text(encoding="utf-8"))
        else:
            tgt_fm = {"type": "concept", "title": clean_tgt}
            tgt_body = f"# {clean_tgt}\n\n## Related Reels\n\n{CONCEPT_EMBED_BASE}"

        aliases = list(tgt_fm.get("aliases") or [])
        if clean_src not in aliases:
            aliases.append(clean_src)
        tgt_fm["aliases"] = aliases
        tgt_fm["type"] = "concept"
        tgt_fm["title"] = clean_tgt
        atomic_write_text(tgt_path, _render_frontmatter_and_body(tgt_fm, tgt_body))

        if src_path.exists():
            src_path.unlink(missing_ok=True)
            source_deleted = True

        if config_path is not None:
            _persist_alias_in_config(config_path, clean_src, clean_tgt)

    return ConceptOpResult(
        source=clean_src,
        target=clean_tgt,
        notes_updated=notes_updated,
        edges_updated=edges_updated,
        source_deleted=source_deleted,
    )


def rename_concept(
    vault_dir: Path,
    db: ReelDatabase,
    *,
    old_name: str,
    new_name: str,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> ConceptOpResult:
    """Rename a concept across all Markdown wikilinks, concept note, and DB edges."""
    return merge_concepts(
        vault_dir,
        db,
        source=old_name,
        target=new_name,
        config_path=config_path,
        dry_run=dry_run,
    )


def build_concept_dashboard_section(
    concept: str,
    *,
    facts: list[tuple[str, str]],
    techniques: list[tuple[str, str]],
    tools: list[str],
    edges: list[dict[str, Any]],
) -> str:
    """Render auto-managed knowledge dashboard + embedded Related Reels Base."""
    lines: list[str] = [AUTO_START]

    if facts:
        lines.extend(["## Key Facts", ""])
        for sc, fact in facts[:12]:
            lines.append(f"- {fact} ([[{sc}]])")
        lines.append("")

    if techniques:
        lines.extend(["## Techniques", ""])
        for sc, tech in techniques[:12]:
            lines.append(f"- {tech} ([[{sc}]])")
        lines.append("")

    if tools:
        lines.extend(["## Tools", "", ", ".join(f"`{t}`" for t in tools[:15]), ""])

    if edges:
        lines.extend(["## Graph Connections", ""])
        seen_edge: set[tuple[str, str, str]] = set()
        for edge in edges[:15]:
            key = (
                str(edge["source_concept"]),
                str(edge["relation"]),
                str(edge["target_concept"]),
            )
            if key in seen_edge:
                continue
            seen_edge.add(key)
            lines.append(
                f"- [[{key[0]}]] —*{key[1]}*→ [[{key[2]}]] ([[{edge['shortcode']}]])"
            )
        lines.append("")

    lines.extend(["## Related Reels", "", CONCEPT_EMBED_BASE, AUTO_END])
    return "\n".join(lines)


def refresh_concept_dashboards(
    vault_dir: Path,
    db: ReelDatabase,
    *,
    target_concepts: set[str] | None = None,
) -> int:
    """Update auto-managed dashboard sections in concept notes while keeping user notes."""
    concepts_dir = vault_dir / "concepts"
    reels_dir = vault_dir / "reels"
    if not concepts_dir.exists():
        return 0

    concept_reels: dict[str, list[str]] = defaultdict(list)
    if reels_dir.exists():
        for md in sorted(reels_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8")
            for link in WIKILINK_RE.findall(text):
                target = link.strip()
                if target and not target.startswith("assets/"):
                    if md.stem not in concept_reels[target]:
                        concept_reels[target].append(md.stem)

    target_lower = {c.lower() for c in target_concepts} if target_concepts else None
    refreshed = 0
    for concept_file in sorted(concepts_dir.glob("*.md")):
        concept = concept_file.stem
        if target_lower is not None and concept.lower() not in target_lower:
            continue
        shortcodes = concept_reels.get(concept, [])
        facts: list[tuple[str, str]] = []
        techniques: list[tuple[str, str]] = []
        tools: list[str] = []
        seen_tools: set[str] = set()

        for sc in shortcodes:
            k = db.get_reel_knowledge(sc)
            if not k:
                continue
            for f in k.get("facts", []):
                facts.append((sc, str(f)))
            for tech in k.get("techniques", []):
                techniques.append((sc, str(tech)))
            for tool in k.get("tools", []):
                t_str = str(tool).strip()
                if t_str and t_str.lower() not in seen_tools:
                    seen_tools.add(t_str.lower())
                    tools.append(t_str)

        edges = db.list_concept_edges(concept)
        auto_block = build_concept_dashboard_section(
            concept,
            facts=facts,
            techniques=techniques,
            tools=tools,
            edges=edges,
        )

        existing = concept_file.read_text(encoding="utf-8")
        fm, body = _split_frontmatter(existing)
        fm["type"] = "concept"
        fm["title"] = concept

        if AUTO_START in body and AUTO_END in body:
            new_body = re.sub(
                rf"{re.escape(AUTO_START)}.*?{re.escape(AUTO_END)}",
                auto_block,
                body,
                flags=re.DOTALL,
            )
        else:
            # Preserve any custom user notes above/below default ## Related Reels
            if "## Related Reels" in body:
                prefix = body.split("## Related Reels", 1)[0].strip()
                new_body = f"{prefix}\n\n{auto_block}" if prefix else f"# {concept}\n\n{auto_block}"
            else:
                new_body = f"{body.strip()}\n\n{auto_block}"

        atomic_write_text(concept_file, _render_frontmatter_and_body(fm, new_body))
        refreshed += 1

    return refreshed
