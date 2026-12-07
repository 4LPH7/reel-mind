"""Parser for Meta Accounts Center saved_posts.json exports."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reel_mind.ingest.url_utils import parse_instagram_url
from reel_mind.storage.db import ReelDatabase


@dataclass(frozen=True)
class ImportSummary:
    """Counts produced by importing an Instagram JSON export."""

    total: int
    inserted: int
    skipped_duplicates: int
    invalid: int


def fix_meta_mojibake(text: str) -> str:
    """Repair Meta JSON exports where UTF-8 bytes were encoded as latin-1 escapes."""
    if not text:
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _timestamp_to_iso_date(ts: Any) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
    return ""


def _owner_username(label_values: list[Any]) -> str:
    """Find Owner > Username in the 2026 label_values layout."""
    for group in label_values:
        if not (isinstance(group, dict) and group.get("title") == "Owner"):
            continue
        for block in group.get("dict") or []:
            for item in (block or {}).get("dict") or []:
                if isinstance(item, dict) and item.get("label") == "Username":
                    return fix_meta_mojibake(str(item.get("value") or "").strip())
    return ""


def _extract_label_values_fields(entry: dict[str, Any]) -> tuple[str, str, str] | None:
    """Return (href, saved_at, creator) from a 2026-style entry with label_values."""
    label_values = entry.get("label_values")
    if not isinstance(label_values, list):
        return None
    href = ""
    for item in label_values:
        if isinstance(item, dict) and item.get("label") == "URL":
            href = str(item.get("href") or item.get("value") or "").strip()
            break
    if not href:
        return None
    username = _owner_username(label_values)
    creator = f"@{username.lstrip('@')}" if username else ""
    return href, _timestamp_to_iso_date(entry.get("timestamp")), creator


def _extract_entry_fields(entry: dict[str, Any]) -> tuple[str, str, str] | None:
    """Return (href, saved_at, creator_hint) from one saved entry (old or 2026 layout)."""
    if "label_values" in entry:
        return _extract_label_values_fields(entry)
    string_map = entry.get("string_map_data")
    if not isinstance(string_map, dict):
        return None

    saved_node = string_map.get("Saved on")
    if not isinstance(saved_node, dict):
        for value in string_map.values():
            if isinstance(value, dict) and "href" in value:
                saved_node = value
                break
    if not isinstance(saved_node, dict):
        return None

    href = str(saved_node.get("href") or "").strip()
    if not href:
        return None

    saved_at = _timestamp_to_iso_date(saved_node.get("timestamp"))
    raw_title = fix_meta_mojibake(str(entry.get("title") or "").strip())
    creator = ""
    if raw_title and " " not in raw_title and len(raw_title) <= 40:
        creator = raw_title if raw_title.startswith("@") else f"@{raw_title}"
    return href, saved_at, creator


def import_saved_posts_json(json_path: Path | str, db: ReelDatabase) -> ImportSummary:
    """Read Meta's saved_posts.json and enqueue deduplicated URLs into state.db."""
    path = Path(json_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        entries = payload.get("saved_saved_media", [])
    elif isinstance(payload, list):
        entries = payload
    else:
        raise ValueError("Unsupported saved_posts.json top-level format")

    if not isinstance(entries, list):
        raise ValueError("saved_saved_media must be a list")

    total = len(entries)
    inserted = 0
    skipped_duplicates = 0
    invalid = 0

    for entry in entries:
        if not isinstance(entry, dict):
            invalid += 1
            continue
        fields = _extract_entry_fields(entry)
        if fields is None:
            invalid += 1
            continue
        href, saved_at, creator = fields
        try:
            parsed = parse_instagram_url(href)
        except ValueError:
            invalid += 1
            continue

        was_inserted = db.enqueue_reel(
            parsed.shortcode,
            parsed.canonical_url,
            source="export",
            creator=creator,
            saved_at=saved_at,
        )
        if was_inserted:
            inserted += 1
        else:
            skipped_duplicates += 1

    return ImportSummary(
        total=total,
        inserted=inserted,
        skipped_duplicates=skipped_duplicates,
        invalid=invalid,
    )
