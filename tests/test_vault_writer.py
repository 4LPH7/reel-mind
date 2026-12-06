"""Tests for atomic Obsidian note writing, concept ranking, and pruning."""

from pathlib import Path

import pytest
import yaml

from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import (
    collect_canonical_concepts,
    prune_trashed,
    safe_child_path,
    sanitize_filename_stem,
    write_reel_note,
)


def test_write_reel_note_yaml_escaping_and_concepts(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    note_path = write_reel_note(
        vault,
        shortcode="C9SEsmYCx_M",
        url="https://www.instagram.com/reel/C9SEsmYCx_M/",
        creator="@example",
        saved_at="2026-12-06",
        title='Caddy: "Zero-Config" Reverse Proxy',
        category="DevTools",
        core_takeaway="Use a 3-line Caddyfile for automatic HTTPS.",
        action_steps=["Test Caddyfile locally"],
        tags=["docker", "self-hosting"],
        concepts=["infosec", "Self-Hosting", "Docker: Basics?"],
        transcript="Caddy handles TLS automatically.",
        caption="Link in bio",
        signal="speech",
        user_note="Check for homelab",
        has_thumbnail=True,
        concept_aliases={"infosec": "Cybersecurity"},
    )

    text = note_path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    fm_block = text.split("---\n", 2)[1]
    fm = yaml.safe_load(fm_block)
    assert fm["title"] == 'Caddy: "Zero-Config" Reverse Proxy'
    assert fm["status"] == "inbox"
    assert fm["cover"] == "[[assets/C9SEsmYCx_M.jpg]]"
    assert "[[Cybersecurity]]" in text
    assert "[[Self-Hosting]]" in text
    assert "[[Docker Basics]]" in text
    assert (vault / "concepts" / "Cybersecurity.md").exists()
    assert (vault / "concepts" / "Docker Basics.md").exists()


def test_collect_canonical_concepts_ranks_and_caps(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "reels").mkdir(parents=True)
    (vault / "reels" / "R1.md").write_text("[[Python]] [[Docker]]", encoding="utf-8")
    (vault / "reels" / "R2.md").write_text("[[Python]] [[assets/R2.jpg]]", encoding="utf-8")

    concepts = collect_canonical_concepts(
        vault,
        seed_concepts=["Linux", "Obsidian"],
        max_concepts=3,
    )
    assert concepts[0] == "Python"
    assert len(concepts) == 3
    assert "assets/R2.jpg" not in concepts


def test_sanitize_and_traversal_guard(tmp_path: Path) -> None:
    assert sanitize_filename_stem("CON") == "Note"
    assert sanitize_filename_stem('a<b>c:d/e\\f|g?h*i.') == "abcdefghi"
    with pytest.raises(ValueError):
        safe_child_path(tmp_path, "../escape.md")


def test_prune_trashed(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    db = ReelDatabase(tmp_path / "state.db")
    db.enqueue_reel("TRASH1", "https://www.instagram.com/reel/TRASH1/", source="cli")
    db.mark_done("TRASH1", note_path="vault/reels/TRASH1.md", title="Junk", tags=[])

    (vault / "assets").mkdir(parents=True)
    thumb = vault / "assets" / "TRASH1.jpg"
    thumb.write_bytes(b"jpg")

    note = write_reel_note(
        vault,
        shortcode="TRASH1",
        url="https://www.instagram.com/reel/TRASH1/",
        creator="@x",
        saved_at="2026-12-06",
        title="Junk",
        category="Other",
        core_takeaway="Nothing",
        action_steps=[],
        tags=[],
        concepts=[],
        transcript="",
        caption="",
        signal="caption_only",
        has_thumbnail=True,
    )
    note.write_text(note.read_text(encoding="utf-8").replace("status: inbox", "status: trash"))

    dry = prune_trashed(vault, db=db, dry_run=True)
    assert dry.matched == ["TRASH1"]
    assert dry.deleted_notes == 0
    assert note.exists() and thumb.exists()

    real = prune_trashed(vault, db=db, dry_run=False)
    assert real.deleted_notes == 1
    assert real.deleted_assets == 1
    assert not note.exists() and not thumb.exists()
    assert db.search_fts("Junk") == []
