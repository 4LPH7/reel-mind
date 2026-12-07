"""Unit tests for yt-dlp fetcher taxonomy and end-to-end CLI command coverage."""

import json
from pathlib import Path

import pytest
from yt_dlp.utils import DownloadError

from reel_mind.cli import app as cli_app
from reel_mind.config import AppConfig
from reel_mind.pipeline.fetcher import (
    FetchError,
    _format_creator,
    classify_ytdlp_error,
    fetch_reel,
)


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ({"uploader_id": "25538396100", "channel": "dev_creator", "uploader": "D"}, "@dev_creator"),
        ({"uploader_id": "25538396100", "uploader": "Dev Creator"}, "@Dev Creator"),
        ({"uploader_id": "MrBeast6000", "channel": "MrBeast"}, "@MrBeast"),
        ({"uploader_id": "25538396100"}, ""),
        ({}, ""),
    ],
)
def test_format_creator_prefers_handle_over_numeric_id(info: dict, expected: str) -> None:
    assert _format_creator(info) == expected


@pytest.mark.parametrize(
    ("msg", "expected_code", "expected_retry"),
    [
        ("ERROR: Login required to view this video", "auth_expired", True),
        ("HTTP Error 429: Too Many Requests", "rate_limited", True),
        ("ERROR: No video formats found", "image_carousel", False),
        ("ERROR: Video unavailable / private", "deleted", False),
        ("ERROR: Unexpected socket glitch", "unknown", True),
    ],
)
def test_classify_ytdlp_error(msg: str, expected_code: str, expected_retry: bool) -> None:
    err = classify_ytdlp_error(msg)
    assert err.error_code == expected_code
    assert err.retryable is expected_retry


def test_fetch_reel_retries_429_and_saves_thumbnail(tmp_path: Path, monkeypatch) -> None:
    cfg = AppConfig(base_dir=tmp_path, vault_dir=Path("vault"), keep_thumbnails=True)
    work_dir = tmp_path / "work"
    attempts = {"count": 0}

    class FakeYDL:
        def __init__(self, opts) -> None:
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, _url: str, download: bool = True):
            assert download is True
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise DownloadError("HTTP Error 429: Too Many Requests")
            work_dir.mkdir(parents=True, exist_ok=True)
            (work_dir / "SC777.m4a").write_bytes(b"m4a-data")
            (work_dir / "SC777.jpg").write_bytes(b"\xff\xd8\xff\xe0thumb")
            return {
                "uploader_id": "demo_user",
                "description": "Docker tip",
                "title": "Demo",
                "upload_date": "20261206",
                "duration": 18.5,
            }

    monkeypatch.setattr("reel_mind.pipeline.fetcher.YoutubeDL", FakeYDL)
    monkeypatch.setattr("reel_mind.pipeline.fetcher.time.sleep", lambda _s: None)

    fetched = fetch_reel("https://www.instagram.com/reel/SC777/", "SC777", work_dir, cfg)
    assert attempts["count"] == 2
    assert fetched.creator == "@demo_user"
    assert fetched.upload_date == "2026-12-06"
    assert fetched.has_thumbnail is True
    assert (cfg.resolved_vault_dir / "assets" / "SC777.jpg").exists()

    with pytest.raises(FetchError):
        raise classify_ytdlp_error("404 Not Found")


def test_cli_end_to_end_lifecycle(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr("reel_mind.ops.init_wizard.detect_ffmpeg", lambda: True)
    monkeypatch.setattr("reel_mind.ops.init_wizard.probe_omniroute_models", lambda *_a: [])

    cfg_path = tmp_path / "config.yaml"
    assert (
        cli_app(
            [
                "--config",
                str(cfg_path),
                "init",
                "--non-interactive",
                "--vault-dir",
                "./vault",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        cli_app(
            [
                "--config",
                str(cfg_path),
                "add",
                "https://www.instagram.com/reel/CLI0001/",
                "--note",
                "check later",
            ]
        )
        == 0
    )
    assert (
        cli_app(
            [
                "--config",
                str(cfg_path),
                "add",
                "https://youtube.com/shorts/dQw4w9WgXcQ",
            ]
        )
        == 0
    )
    assert (
        cli_app(
            [
                "--config",
                str(cfg_path),
                "add",
                "https://docs.example.com/guide",
            ]
        )
        == 0
    )

    drop_file = tmp_path / "data" / "drop" / "links.txt"
    drop_file.write_text("https://youtu.be/abcDEF12345\n", encoding="utf-8")
    assert cli_app(["--config", str(cfg_path), "watch-drop", "--once"]) == 0

    capsys.readouterr()
    assert cli_app(["--config", str(cfg_path), "stats"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["pending"] == 4

    assert cli_app(["--config", str(cfg_path), "auth", "status"]) == 0
    assert cli_app(["--config", str(cfg_path), "auth", "resume"]) == 0
    assert cli_app(["--config", str(cfg_path), "embed"]) == 0
    assert cli_app(["--config", str(cfg_path), "concepts", "list"]) == 0
    assert cli_app(["--config", str(cfg_path), "concepts", "refresh"]) == 0
    assert cli_app(["--config", str(cfg_path), "feedback", "list"]) == 0
    assert cli_app(["--config", str(cfg_path), "review-low-signal"]) == 0
    assert cli_app(["--config", str(cfg_path), "reconcile", "--dry-run"]) == 0
    assert cli_app(["--config", str(cfg_path), "prune", "--dry-run"]) == 0

    backup_zip = tmp_path / "out.zip"
    assert cli_app(["--config", str(cfg_path), "backup", "--output", str(backup_zip)]) == 0
    assert backup_zip.exists()
    assert cli_app(["--config", str(cfg_path), "restore", str(backup_zip), "--force"]) == 0
