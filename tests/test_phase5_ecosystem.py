"""Tests for Phase 5 source adapters, drop watcher, backup/restore, and dashboard."""

import zipfile
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from reel_mind.capture.adapters import DEFAULT_SOURCE_REGISTRY
from reel_mind.capture.drop_watcher import scan_drop_folder
from reel_mind.config import AppConfig, EnvSecrets
from reel_mind.ingest.webhook import create_app
from reel_mind.ops.backup import create_backup, restore_backup
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import write_reel_note


def test_source_registry_instagram_and_youtube() -> None:
    ig = DEFAULT_SOURCE_REGISTRY.parse_url("https://www.instagram.com/reel/C9SEsmYCx_M/?igsh=1")
    assert ig.source_type == "instagram"
    assert ig.item_id == "C9SEsmYCx_M"

    yt_short = DEFAULT_SOURCE_REGISTRY.parse_url("https://youtube.com/shorts/dQw4w9WgXcQ?si=abc")
    assert yt_short.source_type == "youtube"
    assert yt_short.kind == "short"
    assert yt_short.item_id == "yt_dQw4w9WgXcQ"
    assert yt_short.canonical_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    yt_share = DEFAULT_SOURCE_REGISTRY.parse_url("https://youtu.be/dQw4w9WgXcQ")
    assert yt_share.item_id == "yt_dQw4w9WgXcQ"

    with pytest.raises(ValueError):
        DEFAULT_SOURCE_REGISTRY.parse_url("https://example.com/random")


def test_drop_folder_watcher_enqueues_and_archives(tmp_path: Path) -> None:
    db = ReelDatabase(tmp_path / "state.db")
    drop_dir = tmp_path / "drop"
    drop_dir.mkdir()
    (drop_dir / "links.txt").write_text(
        "Watch later\nhttps://youtube.com/shorts/dQw4w9WgXcQ\nhttps://www.instagram.com/reel/ABCDE12345/\n",
        encoding="utf-8",
    )
    (drop_dir / "ignore.txt").write_text("just a plain text note", encoding="utf-8")

    res = scan_drop_folder(drop_dir, db)
    assert res.files_processed == 1
    assert res.urls_enqueued == 2
    assert (drop_dir / "processed" / "links.txt").exists()
    assert (drop_dir / "ignore.txt").exists()
    assert db.get_reel("yt_dQw4w9WgXcQ").user_note == "Watch later"


def test_backup_and_restore_excludes_secrets_and_blocks_traversal(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        vault_dir=Path("vault"),
        db_path=Path("data/state.db"),
        secrets=EnvSecrets(_env_file=None),
    )
    (tmp_path / ".env").write_text("OMNIROUTE_API_KEY=secret123\n", encoding="utf-8")
    (tmp_path / "config.yaml").write_text("vault_dir: './vault'\n", encoding="utf-8")
    db = ReelDatabase(cfg.resolved_db_path)
    db.enqueue_reel("BK100", "https://www.instagram.com/reel/BK100/", source="cli")
    write_reel_note(
        cfg.resolved_vault_dir,
        shortcode="BK100",
        url="https://www.instagram.com/reel/BK100/",
        creator="@demo",
        saved_at="2026-12-06",
        title="Backup Test",
        category="DevTools",
        core_takeaway="Backup works.",
        action_steps=[],
        tags=[],
        concepts=[],
        transcript="",
        caption="",
        signal="caption_only",
    )

    backup = create_backup(cfg)
    assert backup.archive_path.exists()
    with zipfile.ZipFile(backup.archive_path, "r") as zf:
        names = set(zf.namelist())
        assert "data/state.db" in names
        assert "vault/reels/BK100.md" in names
        assert ".env" not in names

    # Wipe and restore
    cfg.resolved_db_path.unlink()
    (cfg.resolved_vault_dir / "reels" / "BK100.md").unlink()
    restored = restore_backup(cfg, backup.archive_path, force=True)
    assert restored.restored_files >= 3
    assert ReelDatabase(cfg.resolved_db_path).get_reel("BK100") is not None
    assert (cfg.resolved_vault_dir / "reels" / "BK100.md").exists()

    # Path traversal archive must be rejected
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    with pytest.raises(ValueError):
        restore_backup(cfg, evil_zip, force=True)


def test_dashboard_html_csp_and_keyboard_triage_api(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        vault_dir=Path("vault"),
        db_path=Path("data/state.db"),
        secrets=EnvSecrets(_env_file=None, reel_mind_webhook_secret="dash-sec"),
    )
    db = ReelDatabase(cfg.resolved_db_path)
    db.enqueue_reel("DASH1", "https://www.instagram.com/reel/DASH1/", source="cli")
    (cfg.resolved_vault_dir / "assets").mkdir(parents=True, exist_ok=True)
    (cfg.resolved_vault_dir / "assets" / "DASH1.jpg").write_bytes(b"\xff\xd8\xff\xe0jpg")
    note = write_reel_note(
        cfg.resolved_vault_dir,
        shortcode="DASH1",
        url="https://www.instagram.com/reel/DASH1/",
        creator="@demo",
        saved_at="2026-12-06",
        title="Dashboard Item",
        category="DevTools",
        core_takeaway="Triage me",
        action_steps=[],
        tags=[],
        concepts=[],
        transcript="",
        caption="",
        signal="caption_only",
        has_thumbnail=True,
    )
    db.mark_done("DASH1", note_path=str(note), title="Dashboard Item")

    class NoOpRunner:
        def process_next(self):
            return None

    app = create_app(cfg, db=db, runner=NoOpRunner())
    with TestClient(app) as client:
        page = client.get("/dashboard")
        assert page.status_code == 200
        assert "Content-Security-Policy" in page.headers
        assert "X-Frame-Options" in page.headers
        assert page.headers["X-Frame-Options"] == "DENY"
        assert 'style="' not in page.text
        assert "dash-sec" not in page.text

        asset = client.get(
            "/api/dashboard/assets/DASH1", headers={"X-Webhook-Secret": "dash-sec"}
        )
        assert asset.status_code == 200
        assert asset.headers["X-Content-Type-Options"] == "nosniff"

        ov = client.get("/api/dashboard/overview", headers={"X-Webhook-Secret": "dash-sec"})
        assert ov.status_code == 200
        assert ov.json()["inbox"][0]["shortcode"] == "DASH1"
        assert ov.json()["auth"] == {"paused": False, "reason": ""}

        tri = client.post(
            "/api/dashboard/triage/DASH1",
            headers={"X-Webhook-Secret": "dash-sec"},
            json={"status": "trash"},
        )
        assert tri.status_code == 200
        fm = yaml.safe_load(note.read_text(encoding="utf-8").split("---\n", 2)[1])
        assert fm["status"] == "trash"

        pruned = client.post("/api/dashboard/prune", headers={"X-Webhook-Secret": "dash-sec"})
        assert pruned.status_code == 200
        assert pruned.json()["deleted_notes"] == 1

        retried = client.post(
            "/api/dashboard/retry-failed", headers={"X-Webhook-Secret": "dash-sec"}
        )
        assert retried.status_code == 200
