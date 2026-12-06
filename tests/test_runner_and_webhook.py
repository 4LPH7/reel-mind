"""Integration tests for PipelineRunner and FastAPI webhook."""

from pathlib import Path

from fastapi.testclient import TestClient

from reel_mind.config import AppConfig, EnvSecrets
from reel_mind.ingest.webhook import create_app
from reel_mind.pipeline.classifier import ClassificationResult
from reel_mind.pipeline.fetcher import FetchedReel, FetchError
from reel_mind.pipeline.runner import PipelineRunner
from reel_mind.pipeline.transcriber import TranscriptResult
from reel_mind.storage.db import ReelDatabase


class FakeTranscriber:
    def __init__(self, text: str) -> None:
        self._text = text

    def transcribe(self, _audio_path: Path) -> TranscriptResult:
        return TranscriptResult(text=self._text, language="en", duration_sec=12.0)


class FakeVision:
    def __init__(self, text: str) -> None:
        self._text = text
        self.called = False

    def describe_frames(self, _frames: list[Path]) -> str:
        self.called = True
        return self._text


class FakeClassifier:
    def __init__(self) -> None:
        self.last_vision = ""

    def classify(self, **kwargs) -> ClassificationResult:
        self.last_vision = kwargs["vision_text"]
        return ClassificationResult(
            title="Music-Only Tutorial",
            category="DevTools",
            core_takeaway="Shows terminal shortcut overlay.",
            action_steps=["Try shortcut"],
            tags=["cli", "productivity"],
            concepts=["Python"],
        )


def _make_cfg(tmp_path: Path, secret: str = "top-secret") -> AppConfig:
    return AppConfig(
        base_dir=tmp_path,
        vault_dir=Path("vault"),
        db_path=Path("data/state.db"),
        temp_dir=Path("data/tmp"),
        fetcher={"min_delay_sec": 0.0, "max_delay_sec": 0.0},
        secrets=EnvSecrets(_env_file=None, reel_mind_webhook_secret=secret),
    )


def test_runner_vision_fallback_and_temp_cleanup(tmp_path: Path, monkeypatch) -> None:
    cfg = _make_cfg(tmp_path)
    db = ReelDatabase(cfg.resolved_db_path)
    db.enqueue_reel("VIS123", "https://www.instagram.com/reel/VIS123/", source="cli")

    def fake_fetch(url, shortcode, work_dir: Path, _cfg):
        work_dir.mkdir(parents=True, exist_ok=True)
        audio = work_dir / f"{shortcode}.m4a"
        audio.write_bytes(b"audio")
        return FetchedReel(
            shortcode=shortcode,
            url=url,
            creator="@demo",
            caption="Short cap",
            title="Demo",
            upload_date="2026-12-06",
            duration_sec=10.0,
            audio_path=audio,
            has_thumbnail=False,
        )

    def fake_video(_url, shortcode, work_dir: Path, _cfg):
        v = work_dir / f"{shortcode}_vision.mp4"
        v.write_bytes(b"mp4")
        return v

    def fake_keyframes(_video, out_dir: Path, **_kwargs):
        out_dir.mkdir(parents=True, exist_ok=True)
        f = out_dir / "frame_0.jpg"
        f.write_bytes(b"jpg")
        return [f]

    monkeypatch.setattr("reel_mind.pipeline.runner.fetch_reel", fake_fetch)
    monkeypatch.setattr("reel_mind.pipeline.runner.download_video_for_vision", fake_video)
    monkeypatch.setattr("reel_mind.pipeline.runner.extract_keyframes", fake_keyframes)

    vision = FakeVision("Overlay: uv run pytest")
    classifier = FakeClassifier()
    runner = PipelineRunner(
        cfg,
        db=db,
        transcriber=FakeTranscriber(""),
        vision=vision,
        classifier=classifier,
    )

    summary = runner.process_batch()
    assert summary.succeeded == 1
    assert vision.called is True
    assert "uv run pytest" in classifier.last_vision
    assert not (cfg.resolved_temp_dir / "VIS123").exists()
    assert (cfg.resolved_vault_dir / "reels" / "VIS123.md").exists()


def test_runner_halts_batch_on_auth_expired(tmp_path: Path, monkeypatch) -> None:
    cfg = _make_cfg(tmp_path)
    db = ReelDatabase(cfg.resolved_db_path)
    db.enqueue_reel("AUTH1", "https://www.instagram.com/reel/AUTH1/", source="export")
    db.enqueue_reel("AUTH2", "https://www.instagram.com/reel/AUTH2/", source="export")

    def fake_fetch_fail(*_args, **_kwargs):
        raise FetchError("auth_expired", "Login required", retryable=True)

    monkeypatch.setattr("reel_mind.pipeline.runner.fetch_reel", fake_fetch_fail)
    runner = PipelineRunner(
        cfg,
        db=db,
        transcriber=FakeTranscriber(""),
        vision=FakeVision(""),
        classifier=FakeClassifier(),
    )

    summary = runner.process_batch()
    assert summary.halted_for_auth is True
    assert summary.processed == 0
    assert db.get_reel("AUTH1").ingest_status == "pending"
    assert db.get_reel("AUTH2").ingest_status == "pending"
    assert not (cfg.resolved_temp_dir / "AUTH1").exists()


def test_webhook_auth_and_nonblocking_ingest(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, secret="my-secret")

    class NoOpRunner:
        def process_next(self):
            return None

    app = create_app(cfg, runner=NoOpRunner())
    with TestClient(app) as client:
        unauth = client.post("/ingest", json={"url": "https://www.instagram.com/reel/C9SEsmYCx_M/"})
        assert unauth.status_code == 401

        ok = client.post(
            "/ingest",
            headers={"X-Webhook-Secret": "my-secret"},
            json={
                "url": "https://www.instagram.com/reel/C9SEsmYCx_M/?igsh=abc",
                "note": "cool tool",
            },
        )
        assert ok.status_code == 202
        data = ok.json()
        assert data["shortcode"] == "C9SEsmYCx_M"
        assert data["queued"] is True

        status_res = client.get(
            "/reels/C9SEsmYCx_M",
            headers={"X-Webhook-Secret": "my-secret"},
        )
        assert status_res.status_code == 200
        assert status_res.json()["shortcode"] == "C9SEsmYCx_M"

        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # Persisted auth_paused survives and /auth/resume clears it
        auth_res = client.post("/auth/resume", headers={"X-Webhook-Secret": "my-secret"})
        assert auth_res.status_code == 200
        assert auth_res.json()["auth_paused"] is False
