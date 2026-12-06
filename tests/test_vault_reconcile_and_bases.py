"""Tests for vault reconciliation, pruned DB state, concept embeds, and triage.base."""

from pathlib import Path

import yaml

from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import (
    patch_note_user_note,
    prune_trashed,
    reconcile_vault,
    write_reel_note,
)


def test_concept_stub_includes_this_file_base_embed(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    write_reel_note(
        vault,
        shortcode="BASE1",
        url="https://www.instagram.com/reel/BASE1/",
        creator="@demo",
        saved_at="2026-12-06",
        title="Base Test",
        category="DevTools",
        core_takeaway="Shows Obsidian Base embeds.",
        action_steps=[],
        tags=["obsidian"],
        concepts=["Obsidian"],
        transcript="Hello world",
        caption="",
        signal="speech",
    )

    concept_text = (vault / "concepts" / "Obsidian.md").read_text(encoding="utf-8")
    assert "```base" in concept_text
    assert 'file.inFolder("reels")' in concept_text
    assert "file.hasLink(this.file)" in concept_text


def test_patch_note_user_note_and_reconcile_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    db = ReelDatabase(tmp_path / "state.db")
    db.enqueue_reel("REC1", "https://www.instagram.com/reel/REC1/", source="telegram")
    note = write_reel_note(
        vault,
        shortcode="REC1",
        url="https://www.instagram.com/reel/REC1/",
        creator="@demo",
        saved_at="2026-12-06",
        title="Reconcile",
        category="Other",
        core_takeaway="Takeaway",
        action_steps=[],
        tags=[],
        concepts=[],
        transcript="",
        caption="",
        signal="caption_only",
    )
    db.mark_done("REC1", note_path=str(note), title="Reconcile")
    assert patch_note_user_note(note, "follow up tomorrow") is True
    assert "> **My Note:** follow up tomorrow" in note.read_text(encoding="utf-8")

    # Simulate orphan asset + manually deleted note in Obsidian
    (vault / "assets").mkdir(parents=True)
    orphan = vault / "assets" / "ORPHAN9.jpg"
    orphan.write_bytes(b"jpg")
    note.unlink()

    rec = reconcile_vault(vault, db, dry_run=False)
    assert rec.missing_notes == ["REC1"]
    assert rec.orphan_assets_removed == 1
    assert not orphan.exists()
    assert db.get_reel("REC1").ingest_status == "missing_note"


def test_prune_marks_pruned_to_prevent_reimport(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    db = ReelDatabase(tmp_path / "state.db")
    db.enqueue_reel("PRN1", "https://www.instagram.com/reel/PRN1/", source="export")
    note = write_reel_note(
        vault,
        shortcode="PRN1",
        url="https://www.instagram.com/reel/PRN1/",
        creator="@demo",
        saved_at="2026-12-06",
        title="Trash",
        category="Other",
        core_takeaway="Trash",
        action_steps=[],
        tags=[],
        concepts=[],
        transcript="",
        caption="",
        signal="caption_only",
    )
    db.mark_done("PRN1", note_path=str(note), title="Trash")
    note.write_text(note.read_text(encoding="utf-8").replace("status: inbox", "status: trash"))

    res = prune_trashed(vault, db=db, dry_run=False)
    assert res.deleted_notes == 1
    assert db.get_reel("PRN1").ingest_status == "pruned"
    assert db.enqueue_reel("PRN1", "https://www.instagram.com/reel/PRN1/", source="export") is False


def test_repo_triage_base_is_valid_yaml_with_kanban_and_stale() -> None:
    base_path = Path(__file__).resolve().parent.parent / "vault" / "triage.base"
    parsed = yaml.safe_load(base_path.read_text(encoding="utf-8"))
    view_names = [v["name"] for v in parsed["views"]]
    assert "Workflow" in view_names
    assert "Unchanged for 14+ Days" in view_names
    assert parsed["views"][0]["type"] == "kanban"
