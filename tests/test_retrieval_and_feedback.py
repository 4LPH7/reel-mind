"""Tests for Phase 4 embeddings, hybrid retrieval, ask synthesis, and feedback loop."""

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from reel_mind.config import AppConfig, EmbeddingsConfig, EnvSecrets
from reel_mind.ingest.webhook import create_app
from reel_mind.intelligence.feedback import (
    find_low_signal_recommendations,
    format_feedback_examples,
    sync_feedback_from_vault,
)
from reel_mind.retrieval.ask import KnowledgeQA
from reel_mind.retrieval.embeddings import (
    EmbeddingProvider,
    local_hash_embed,
    reindex_all_embeddings,
)
from reel_mind.retrieval.hybrid import HybridRetriever
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import write_reel_note


def _seed_sample_vault(tmp_path: Path) -> tuple[AppConfig, ReelDatabase]:
    cfg = AppConfig(
        base_dir=tmp_path,
        vault_dir=Path("vault"),
        db_path=Path("data/state.db"),
        embeddings=EmbeddingsConfig(provider="local_hash", dims=128),
        secrets=EnvSecrets(_env_file=None, reel_mind_webhook_secret="sec"),
    )
    db = ReelDatabase(cfg.resolved_db_path)
    vault = cfg.resolved_vault_dir

    samples = [
        (
            "SEC01",
            "Docker Network Isolation",
            "Security & Hacking",
            5,
            "Run local AI containers on internal Docker bridge networks.",
            ["Docker", "Ollama"],
            ["Self-Hosting", "Cybersecurity"],
            ["Disable external bridge binding for Ollama."],
            "Bind Ollama to 127.0.0.1 inside isolated Docker compose.",
        ),
        (
            "SEC02",
            "Securing Local API Gateways",
            "Security & Hacking",
            4,
            "Require API keys and Tailscale ACLs on self-hosted LLM gateways.",
            ["OmniRoute", "Tailscale"],
            ["Self-Hosting", "Cybersecurity"],
            ["Enable bearer auth on local model gateways."],
            "Never expose port 20128 on 0.0.0.0 without auth.",
        ),
        (
            "FLUFF1",
            "Funny Cat Meme",
            "Other",
            1,
            "Cat jumps over keyboard.",
            [],
            ["Entertainment"],
            [],
            "Just music and cat.",
        ),
    ]

    for sc, title, cat, qscore, takeaway, tools, concepts, facts, transcript in samples:
        ctype = "tutorial" if qscore > 2 else "entertainment"
        db.enqueue_reel(sc, f"https://www.instagram.com/reel/{sc}/", source="cli")
        note = write_reel_note(
            vault,
            shortcode=sc,
            url=f"https://www.instagram.com/reel/{sc}/",
            creator="@demo",
            saved_at="2026-12-06",
            title=title,
            category=cat,
            core_takeaway=takeaway,
            action_steps=[],
            tags=[t.lower() for t in tools],
            concepts=concepts,
            transcript=transcript,
            caption="",
            signal="speech",
            content_type=ctype,
            quality_score=qscore,
            facts=facts,
            tools=tools,
            evidence=[{"claim": takeaway, "start_seconds": 3, "end_seconds": 11}],
        )
        db.save_reel_knowledge(
            sc,
            content_type=ctype,
            quality_score=qscore,
            confidence=0.9,
            facts=facts,
            techniques=[],
            tools=tools,
            relationships=[],
            evidence=[{"claim": takeaway, "start_seconds": 3, "end_seconds": 11}],
            initial_metadata={
                "category": cat,
                "content_type": ctype,
                "quality_score": qscore,
                "concepts": concepts,
            },
        )
        db.mark_done(
            sc,
            note_path=str(note),
            title=title,
            core_takeaway=takeaway,
            transcript=transcript,
            tags=[t.lower() for t in tools],
        )
    return cfg, db


def test_local_embeddings_hybrid_search_related_and_ask(tmp_path: Path) -> None:
    vec = local_hash_embed("docker ollama security", dims=128)
    assert vec.shape == (128,)

    cfg, db = _seed_sample_vault(tmp_path)
    provider = EmbeddingProvider(cfg)
    assert reindex_all_embeddings(db, provider) == 3
    assert reindex_all_embeddings(db, provider) == 0  # content_hash cached

    retriever = HybridRetriever(cfg, db, provider=provider)
    hits = retriever.search("running local AI models securely with Docker", limit=3)
    assert len(hits) >= 2
    assert hits[0].shortcode in {"SEC01", "SEC02"}

    related = retriever.find_related("SEC01", limit=2)
    assert related[0].shortcode == "SEC02"
    assert "shared_concepts" in related[0].reasons

    captured_prompts: list[str] = []

    def fake_create(**kwargs):
        captured_prompts.append(kwargs["messages"][1]["content"])
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Use internal Docker networks [SEC01] and Tailscale ACLs [SEC02]."
                    )
                )
            ]
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    )
    qa = KnowledgeQA(cfg, db, retriever=retriever, client=fake_client)
    ans = qa.ask("How do I run local AI securely?")
    assert "[SEC01]" in ans.answer
    assert "SEC01" in captured_prompts[0]
    assert len(ans.sources) >= 2


def test_feedback_sync_undo_and_low_signal_recommendations(tmp_path: Path) -> None:
    cfg, db = _seed_sample_vault(tmp_path)
    vault = cfg.resolved_vault_dir

    # User corrects category & concepts in Obsidian for SEC01
    sec1_path = vault / "reels" / "SEC01.md"
    txt = sec1_path.read_text(encoding="utf-8")
    txt = txt.replace("category: Security & Hacking", "category: DevTools")
    txt = txt.replace("[[Cybersecurity]]", "[[Container Security]]")
    sec1_path.write_text(txt, encoding="utf-8")

    summary = sync_feedback_from_vault(vault, db)
    assert summary.scanned == 3
    assert summary.recorded == 2

    examples = format_feedback_examples(db)
    assert "DevTools" in examples
    assert "Container Security" in examples

    rows = db.list_feedback(active_only=True)
    assert len(rows) == 2
    first_id = rows[0]["id"]
    assert db.set_feedback_active(first_id, active=False) is True
    assert len(db.list_feedback(active_only=True)) == 1

    # Low-signal recommendation is strictly non-destructive
    low = find_low_signal_recommendations(vault, db, max_score=2)
    assert len(low) == 1
    assert low[0].shortcode == "FLUFF1"
    assert (vault / "reels" / "FLUFF1.md").exists()


def test_webhook_hybrid_search_and_related_endpoints(tmp_path: Path) -> None:
    cfg, db = _seed_sample_vault(tmp_path)

    class NoOpRunner:
        def process_next(self):
            return None

    app = create_app(cfg, db=db, runner=NoOpRunner())
    with TestClient(app) as client:
        res = client.get(
            "/search",
            params={"q": "Docker Ollama", "mode": "hybrid"},
            headers={"X-Webhook-Secret": "sec"},
        )
        assert res.status_code == 200
        assert res.json()["mode"] == "hybrid"
        assert res.json()["results"][0]["shortcode"] == "SEC01"

        rel = client.get("/related/SEC01", headers={"X-Webhook-Secret": "sec"})
        assert rel.status_code == 200
        assert rel.json()["related"][0]["shortcode"] == "SEC02"
