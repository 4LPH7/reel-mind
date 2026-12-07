"""Tests for Phase 4 embeddings, hybrid retrieval, ask synthesis, and feedback loop."""

import logging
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
from reel_mind.retrieval import embeddings as embeddings_module
from reel_mind.retrieval.ask import KnowledgeQA
from reel_mind.retrieval.embeddings import (
    EmbeddingProvider,
    build_reel_embedding_text,
    content_sha256,
    index_reel_embedding,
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


class FakeEmbeddingClient:
    """OmniRoute stand-in whose vectors share local_hash space; only the model id differs."""

    def __init__(self, dims: int) -> None:
        def create(model: str, input: str) -> SimpleNamespace:
            vec = local_hash_embed(input, dims=dims).tolist()
            return SimpleNamespace(data=[SimpleNamespace(embedding=vec)])

        self.embeddings = SimpleNamespace(create=create)


class FailingEmbeddingClient:
    """OmniRoute stand-in that is always down."""

    def __init__(self) -> None:
        def create(**_kwargs: object) -> None:
            raise RuntimeError("down")

        self.embeddings = SimpleNamespace(create=create)


def _with_provider(cfg: AppConfig, provider: str) -> AppConfig:
    copy = cfg.model_copy(deep=True)
    copy.embeddings.provider = provider
    return copy


def test_provider_change_reembeds_stored_reel(tmp_path: Path) -> None:
    cfg, db = _seed_sample_vault(tmp_path)
    text = "docker ollama security"
    assert index_reel_embedding(db, EmbeddingProvider(cfg), "SEC01", text) is True

    remote = EmbeddingProvider(_with_provider(cfg, "omniroute"), client=FakeEmbeddingClient(128))
    assert index_reel_embedding(db, remote, "SEC01", text) is True
    assert db.get_embedding_meta("SEC01") == (content_sha256(text), "text-embedding-3-small")
    assert index_reel_embedding(db, remote, "SEC01", text) is False


def test_empty_text_is_not_indexed(tmp_path: Path) -> None:
    cfg, db = _seed_sample_vault(tmp_path)
    assert index_reel_embedding(db, EmbeddingProvider(cfg), "SEC02", "   ") is False
    assert db.get_embedding_meta("SEC02") is None


def test_offline_query_ignores_other_model_rows(tmp_path: Path) -> None:
    cfg, db = _seed_sample_vault(tmp_path)
    remote = EmbeddingProvider(_with_provider(cfg, "omniroute"), client=FakeEmbeddingClient(128))
    for item in db.list_all_knowledge_with_meta():
        index_reel_embedding(db, remote, item["shortcode"], build_reel_embedding_text(item))

    offline = HybridRetriever(cfg, db, provider=EmbeddingProvider(cfg)).search("docker", limit=5)
    assert all("vector" not in h.reasons for h in offline)
    online = HybridRetriever(cfg, db, provider=remote).search("docker", limit=5)
    assert any("vector" in h.reasons for h in online)


def test_auto_fallback_warns_once(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(embeddings_module, "_fallback_warned", False, raising=False)
    cfg, _db = _seed_sample_vault(tmp_path)
    provider = EmbeddingProvider(_with_provider(cfg, "auto"), client=FailingEmbeddingClient())
    with caplog.at_level(logging.WARNING, logger="reel_mind.retrieval.embeddings"):
        models = [provider.embed_text("docker")[0] for _ in range(2)]
    assert models == ["local_hash:128", "local_hash:128"]
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_fallback_warns_again_after_recovery(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(embeddings_module, "_fallback_warned", False, raising=False)
    cfg, _db = _seed_sample_vault(tmp_path)
    provider = EmbeddingProvider(_with_provider(cfg, "auto"), client=FailingEmbeddingClient())
    with caplog.at_level(logging.WARNING, logger="reel_mind.retrieval.embeddings"):
        provider.embed_text("docker")  # outage 1
        provider._client = FakeEmbeddingClient(128)
        assert provider.embed_text("docker")[0] == "text-embedding-3-small"  # recovered
        provider._client = FailingEmbeddingClient()
        provider.embed_text("docker")  # outage 2
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2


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
