"""Tests for Meta saved_posts.json importer."""

import json
from pathlib import Path

from reel_mind.ingest.import_export import fix_meta_mojibake, import_saved_posts_json
from reel_mind.storage.db import ReelDatabase


def test_fix_meta_mojibake() -> None:
    meta_style = "Café Dev".encode().decode("latin-1")
    assert fix_meta_mojibake(meta_style) == "Café Dev"
    assert fix_meta_mojibake("plain_ascii") == "plain_ascii"


def test_import_saved_posts_json_deduplicates(tmp_path: Path) -> None:
    payload = {
        "saved_saved_media": [
            {
                "title": "dev_creator",
                "string_map_data": {
                    "Saved on": {
                        "href": "https://www.instagram.com/reel/C9SEsmYCx_M/?igsh=123",
                        "timestamp": 1733443200,
                    }
                },
            },
            {
                "title": "dev_creator",
                "string_map_data": {
                    "Saved on": {
                        "href": "https://instagram.com/reels/C9SEsmYCx_M/",
                        "timestamp": 1733443200,
                    }
                },
            },
            {
                "title": "Invalid Entry",
                "string_map_data": {
                    "Saved on": {"href": "https://example.com/bad", "timestamp": 1733443200}
                },
            },
        ]
    }
    json_file = tmp_path / "saved_posts.json"
    json_file.write_text(json.dumps(payload), encoding="utf-8")

    db = ReelDatabase(tmp_path / "state.db")
    summary = import_saved_posts_json(json_file, db)

    assert summary.total == 3
    assert summary.inserted == 1
    assert summary.skipped_duplicates == 1
    assert summary.invalid == 1

    rec = db.get_reel("C9SEsmYCx_M")
    assert rec is not None
    assert rec.creator == "@dev_creator"
    assert rec.saved_at == "2024-12-06"
    assert rec.source == "export"


def _label_values_entry(url: str, username: str) -> dict:
    """One entry in the 2026 export layout (top-level list, label_values)."""
    return {
        "timestamp": 1733443200,
        "media": [],
        "label_values": [
            {"label": "URL", "value": url, "href": url},
            {
                "title": "Owner",
                "dict": [
                    {
                        "dict": [
                            {"label": "URL", "value": f"https://www.instagram.com/{username}"},
                            {"label": "Name", "value": "Some Name"},
                            {"label": "Username", "value": username},
                        ],
                        "title": "",
                    }
                ],
            },
            {"label": "Caption", "value": "Docker tip"},
        ],
    }


def test_import_label_values_layout(tmp_path: Path) -> None:
    payload = [
        _label_values_entry("https://www.instagram.com/reel/C9SEsmYCx_M/", "dev_creator"),
        _label_values_entry("https://www.instagram.com/p/DAbCdEfGh12/", "other"),
        {"timestamp": 1, "media": [], "label_values": [{"label": "Caption", "value": "x"}]},
    ]
    json_file = tmp_path / "saved_posts.json"
    json_file.write_text(json.dumps(payload), encoding="utf-8")

    db = ReelDatabase(tmp_path / "state.db")
    summary = import_saved_posts_json(json_file, db)

    assert (summary.total, summary.inserted, summary.invalid) == (3, 2, 1)
    rec = db.get_reel("C9SEsmYCx_M")
    assert rec is not None
    assert rec.creator == "@dev_creator"
    assert rec.saved_at == "2024-12-06"
