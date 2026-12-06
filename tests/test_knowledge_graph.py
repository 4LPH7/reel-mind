"""Tests for Phase 3 Knowledge Graph Evolution."""

import json
from pathlib import Path
from types import SimpleNamespace

import yaml

from reel_mind.config import AppConfig
from reel_mind.knowledge.concepts import (
    find_duplicate_concepts,
    merge_concepts,
    refresh_concept_dashboards,
    rename_concept,
)
from reel_mind.knowledge.graph import get_concept_neighborhood, list_concept_summaries
from reel_mind.pipeline.classifier import ReelClassifier
from reel_mind.pipeline.transcriber import TranscriptResult, TranscriptSegment
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import write_reel_note


def test_timestamped_transcript_and_structured_classifier() -> None:
    tr = TranscriptResult(
        text="Caddy replaces Nginx for simple reverse proxies.",
        language="en",
        duration_sec=35.0,
        segments=[
            TranscriptSegment(start=5.0, end=14.0, text="Caddy replaces Nginx"),
            TranscriptSegment(start=14.0, end=25.0, text="for simple reverse proxies."),
        ],
    )
    formatted = tr.format_timestamped()
    assert "[5s-14s] Caddy replaces Nginx" in formatted

    payload = json.dumps(
        {
            "title": "Caddy Reverse Proxy",
            "content_type": "tutorial",
            "category": "DevTools",
            "quality_score": 5,
            "confidence": 0.92,
            "core_takeaway": "Use Caddy for automatic HTTPS.",
            "facts": ["Caddy issues TLS certificates automatically."],
            "techniques": ["Define reverse_proxy in a 3-line Caddyfile."],
            "action_steps": ["Replace nginx.conf on staging"],
            "tools": ["Caddy", "Docker"],
            "tags": ["caddy", "self-hosting"],
            "concepts": ["Reverse Proxies", "Self-Hosting"],
            "relationships": [
                {
                    "source": "Caddy",
                    "relation": "replaces",
                    "target": "nginx-proxy",
                    "evidence": "Replaces 50 lines of nginx config",
                }
            ],
            "evidence": [
                {"claim": "Caddy replaces Nginx", "start_seconds": 5, "end_seconds": 14}
            ],
        }
    )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kw: SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=payload))]
                )
            )
        )
    )
    cfg = AppConfig(taxonomy={"concept_aliases": {"nginx-proxy": "Nginx"}})
    res = ReelClassifier(cfg, client=fake_client).classify(
        caption="",
        transcript=formatted,
        vision_text="",
        user_note="",
        canonical_concepts=["Self-Hosting"],
    )

    assert res.content_type == "tutorial"
    assert res.quality_score == 5
    assert res.facts == ["Caddy issues TLS certificates automatically."]
    assert res.tools == ["Caddy", "Docker"]
    assert res.relationships[0].target == "Nginx"
    assert res.evidence[0].start_seconds == 5


def test_concept_dedup_merge_rename_and_dashboard_preserve_notes(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump({"taxonomy": {"concept_aliases": {}}}),
        encoding="utf-8",
    )
    db = ReelDatabase(tmp_path / "state.db")

    db.enqueue_reel("R1", "https://www.instagram.com/reel/R1/", source="cli")
    note1 = write_reel_note(
        vault,
        shortcode="R1",
        url="https://www.instagram.com/reel/R1/",
        creator="@a",
        saved_at="2026-12-06",
        title="Proxy One",
        category="DevTools",
        core_takeaway="Caddy tip",
        action_steps=[],
        tags=["caddy"],
        concepts=["Reverse Proxy", "Self-Hosting"],
        transcript="Caddy tip",
        caption="",
        signal="speech",
        facts=["Caddy automates HTTPS"],
        techniques=["3-line Caddyfile"],
        tools=["Caddy"],
        relationships=[{"source": "Reverse Proxy", "relation": "uses", "target": "Caddy"}],
        evidence=[{"claim": "Caddy automates HTTPS", "start_seconds": 2, "end_seconds": 8}],
    )
    db.save_reel_knowledge(
        "R1",
        content_type="tutorial",
        quality_score=5,
        confidence=0.9,
        facts=["Caddy automates HTTPS"],
        techniques=["3-line Caddyfile"],
        tools=["Caddy"],
        relationships=[{"source": "Reverse Proxy", "relation": "uses", "target": "Caddy"}],
        evidence=[{"claim": "Caddy automates HTTPS", "start_seconds": 2, "end_seconds": 8}],
    )
    db.mark_done("R1", note_path=str(note1), title="Proxy One")

    db.enqueue_reel("R2", "https://www.instagram.com/reel/R2/", source="cli")
    note2 = write_reel_note(
        vault,
        shortcode="R2",
        url="https://www.instagram.com/reel/R2/",
        creator="@b",
        saved_at="2026-12-06",
        title="Proxy Two",
        category="DevTools",
        core_takeaway="Traefik tip",
        action_steps=[],
        tags=["traefik"],
        concepts=["Reverse Proxies", "Self Hosting"],
        transcript="Traefik tip",
        caption="",
        signal="speech",
    )
    db.mark_done("R2", note_path=str(note2), title="Proxy Two")

    # Add human note inside Reverse Proxy concept page before refresh/merge
    rp_file = vault / "concepts" / "Reverse Proxy.md"
    rp_file.write_text(
        rp_file.read_text(encoding="utf-8") + "\n## My Notes\nKeep this section.\n",
        encoding="utf-8",
    )

    groups = find_duplicate_concepts(vault)
    targets = {g.target: set(g.duplicates) for g in groups}
    assert "Reverse Proxy" in targets
    assert "Reverse Proxies" in targets["Reverse Proxy"]
    assert "Self-Hosting" in targets or "Self Hosting" in targets

    merge_res = merge_concepts(
        vault,
        db,
        source="Reverse Proxies",
        target="Reverse Proxy",
        config_path=cfg_path,
    )
    assert merge_res.notes_updated == 1
    assert merge_res.source_deleted is True
    assert "[[Reverse Proxy]]" in note2.read_text(encoding="utf-8")
    assert not (vault / "concepts" / "Reverse Proxies.md").exists()

    # Alias should be persisted to config.yaml
    updated_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert updated_cfg["taxonomy"]["concept_aliases"]["reverse proxies"] == "Reverse Proxy"

    refreshed = refresh_concept_dashboards(vault, db)
    assert refreshed >= 1
    rp_text = rp_file.read_text(encoding="utf-8")
    assert "Caddy automates HTTPS" in rp_text
    assert "`Caddy`" in rp_text
    assert "## My Notes\nKeep this section." in rp_text
    assert "file.hasLink(this.file)" in rp_text

    # Rename concept & check graph neighborhood
    ren_res = rename_concept(vault, db, old_name="Reverse Proxy", new_name="Reverse Proxying")
    assert ren_res.notes_updated == 2
    hood = get_concept_neighborhood(vault, db, "Reverse Proxying")
    assert set(hood.linked_reels) == {"R1", "R2"}
    assert len(hood.edges) == 1
    assert hood.edges[0]["source_concept"] == "Reverse Proxying"
    assert hood.tools == ["Caddy"]

    summaries = list_concept_summaries(vault, db)
    assert summaries[0].name == "Reverse Proxying"
    assert summaries[0].reel_count == 2
