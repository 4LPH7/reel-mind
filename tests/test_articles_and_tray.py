"""Tests for SSRF-guarded article capture, runner routing, and Windows tray script."""

from pathlib import Path

import httpx
import pytest
import yaml

from reel_mind.capture.adapters import parse_source_url
from reel_mind.config import AppConfig, EmbeddingsConfig, EnvSecrets
from reel_mind.interfaces.tray import build_tray_powershell_script
from reel_mind.pipeline.article_fetcher import FetchedArticle, fetch_article
from reel_mind.pipeline.classifier import ClassificationResult
from reel_mind.pipeline.fetcher import FetchError
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.storage.db import ReelDatabase


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost:8080/admin",
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.50/router",
        "https://printer.local/status",
    ],
)
def test_article_adapter_blocks_ssrf_hosts(bad_url: str) -> None:
    with pytest.raises(ValueError):
        parse_source_url(bad_url, allow_articles=True)


def test_article_adapter_strips_tracking_and_parses_html() -> None:
    ref = parse_source_url(
        "https://docs.example.com/caddy-guide?utm_source=ig&page=2",
        allow_articles=True,
    )
    assert ref.source_type == "article"
    assert ref.item_id.startswith("art_")
    assert ref.canonical_url == "https://docs.example.com/caddy-guide?page=2"

    html = (
        "<html><head><title>Caddy Guide</title>"
        '<meta name="description" content="Auto HTTPS guide"></head>'
        "<body><nav>Home</nav><script>alert(1)</script>"
        "<main><h1>Caddy</h1><p>Use reverse_proxy localhost:8080.</p></main>"
        "</body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        art = fetch_article(ref.canonical_url, ref.item_id, client=client)
        assert art.title == "Caddy Guide"
        assert art.description == "Auto HTTPS guide"
        assert "reverse_proxy localhost:8080" in art.text
        assert "alert(1)" not in art.text

    def bad_redirect(request: httpx.Request) -> httpx.Response:
        if request.url.host == "docs.example.com":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/secret"})
        return httpx.Response(200, text="secret")

    with httpx.Client(
        transport=httpx.MockTransport(bad_redirect), follow_redirects=True
    ) as client:
        with pytest.raises(FetchError) as exc_info:
            fetch_article("https://docs.example.com/r", "art_1234567890ab", client=client)
        assert exc_info.value.error_code == "deleted"


def test_runner_processes_article_without_ytdlp_or_whisper(tmp_path: Path, monkeypatch) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        vault_dir=Path("vault"),
        db_path=Path("data/state.db"),
        embeddings=EmbeddingsConfig(provider="local_hash", dims=128),
        secrets=EnvSecrets(_env_file=None),
    )
    db = ReelDatabase(cfg.resolved_db_path)
    ref = parse_source_url("https://docs.example.com/caddy", allow_articles=True)
    db.enqueue_reel(ref.item_id, ref.canonical_url, source="cli:article")

    def fail_ytdlp(*_a, **_kw):
        raise AssertionError("yt-dlp should not be called for articles")

    class NeverWhisper:
        def transcribe(self, *_a):
            raise AssertionError("whisper should not be called for articles")

    class FakeClassifier:
        def classify(self, **_kwargs) -> ClassificationResult:
            return ClassificationResult(
                title="Caddy Reverse Proxy Docs",
                content_type="tutorial",
                category="DevTools",
                quality_score=5,
                core_takeaway="Automatic TLS with Caddy.",
                action_steps=[],
                tags=["caddy"],
                concepts=["Reverse Proxies"],
            )

    monkeypatch.setattr("reel_mind.pipeline.runner.fetch_reel", fail_ytdlp)
    monkeypatch.setattr(
        "reel_mind.pipeline.runner.fetch_article",
        lambda url, sc: FetchedArticle(
            shortcode=sc,
            url=url,
            domain="docs.example.com",
            title="Caddy Docs",
            description="Auto TLS",
            text="Caddy issues Let's Encrypt certs automatically.",
        ),
    )

    runner = PipelineRunner(
        cfg,
        db=db,
        transcriber=NeverWhisper(),
        classifier=FakeClassifier(),
    )
    outcome = runner.process_next(respect_rate_limit=False)
    assert outcome is not None
    assert outcome.status == "done"

    note_path = Path(outcome.note_path)
    fm = yaml.safe_load(note_path.read_text(encoding="utf-8").split("---\n", 2)[1])
    assert fm["signal"] == "article"
    assert fm["creator"] == "docs.example.com"


def test_tray_script_contains_dashboard_and_health_urls() -> None:
    script = build_tray_powershell_script(
        dashboard_url="http://127.0.0.1:8787/dashboard",
        health_url="http://127.0.0.1:8787/health",
        worker_pid=4242,
    )
    assert "NotifyIcon" in script
    assert "http://127.0.0.1:8787/dashboard" in script
    assert "http://127.0.0.1:8787/health" in script
    assert "4242" in script
