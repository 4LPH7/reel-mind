"""Tests for init wizard, doctor diagnostics, single-instance lock, and autostart."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from reel_mind.config import load_config
from reel_mind.ops.autostart import install_autostart, uninstall_autostart
from reel_mind.ops.doctor import run_doctor
from reel_mind.ops.init_wizard import run_init
from reel_mind.ops.lock import InstanceAlreadyRunningError, SingleInstanceLock
from reel_mind.storage.db import ReelDatabase


def test_non_interactive_init_creates_config_env_and_vault(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("reel_mind.ops.init_wizard.detect_ffmpeg", lambda: True)
    monkeypatch.setattr(
        "reel_mind.ops.init_wizard.probe_omniroute_models",
        lambda *_args: ["hive-fast"],
    )

    cfg_path = tmp_path / "config.yaml"
    res = run_init(
        cfg_path,
        non_interactive=True,
        vault_dir="./custom-vault",
        omniroute_url="http://127.0.0.1:20128/v1",
        omniroute_key="test-key",
        model="hive-fast",
        telegram_token="123:ABC",
        telegram_chat_id=999001,
    )

    assert res.config_path.exists()
    assert res.env_path.exists()
    assert (res.vault_dir / "triage.base").exists()
    assert (res.vault_dir / "reels").is_dir()

    loaded = load_config(cfg_path, res.env_path)
    assert loaded.telegram.enabled is True
    assert loaded.telegram.allowed_chat_ids == [999001]
    assert loaded.secrets.omniroute_api_key == "test-key"
    assert loaded.secrets.reel_mind_webhook_secret != ""
    assert "999001" not in cfg_path.read_text(encoding="utf-8")  # personal ID stays out of YAML


def test_init_keeps_env_keys_and_moves_yaml_chat_ids(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("reel_mind.ops.init_wizard.detect_ffmpeg", lambda: True)
    monkeypatch.setattr("reel_mind.ops.init_wizard.probe_omniroute_models", lambda *_a: [])
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "telegram:\n  enabled: true\n  allowed_chat_ids: [555]\n", encoding="utf-8"
    )
    env_path = tmp_path / ".env"
    env_path.write_text("TELEGRAM_BOT_TOKEN=1:A\nMY_EXTRA=keep\n", encoding="utf-8")

    run_init(cfg_path, non_interactive=True)

    env_text = env_path.read_text(encoding="utf-8")
    assert "MY_EXTRA=keep" in env_text
    assert "TELEGRAM_ALLOWED_CHAT_IDS=555" in env_text
    assert "555" not in cfg_path.read_text(encoding="utf-8")
    loaded = load_config(cfg_path, env_path)
    assert loaded.telegram.enabled is True
    assert loaded.telegram.allowed_chat_ids == [555]


def test_doctor_reports_checks(tmp_path: Path, monkeypatch) -> None:
    cfg = load_config(tmp_path / "missing.yaml", None)
    cfg.base_dir = tmp_path
    db = ReelDatabase(cfg.resolved_db_path)
    (cfg.resolved_vault_dir / "triage.base").parent.mkdir(parents=True, exist_ok=True)
    (cfg.resolved_vault_dir / "triage.base").write_text("filters: {}\n", encoding="utf-8")

    monkeypatch.setattr("reel_mind.ops.doctor.subprocess.run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout="ffmpeg version 7.0"
    ))
    checks = {c.name: c for c in run_doctor(cfg, db, probe_ig=False)}
    assert checks["ffmpeg"].status == "ok"
    assert checks["sqlite"].status == "ok"
    assert checks["vault"].status == "ok"


def test_doctor_reports_per_model_counts(tmp_path: Path, monkeypatch) -> None:
    cfg = load_config(tmp_path / "missing.yaml", None)
    cfg.base_dir = tmp_path
    db = ReelDatabase(cfg.resolved_db_path)
    monkeypatch.setattr("reel_mind.ops.doctor.subprocess.run", lambda *_a, **_k: SimpleNamespace(
        returncode=0, stdout="ffmpeg version 7.0"
    ))
    vec = bytes(128 * 4)
    for sc, model in (("AAA111", "local_hash:128"), ("BBB222", "text-embedding-3-small")):
        db.enqueue_reel(sc, f"https://www.instagram.com/reel/{sc}/", source="cli")
        db.save_embedding(sc, model=model, dims=128, vector_bytes=vec, content_hash=sc)

    check = {c.name: c for c in run_doctor(cfg, db, probe_ig=False)}["embeddings"]
    assert check.status == "warn"
    assert "local_hash:128: 1" in check.detail
    assert "text-embedding-3-small: 1" in check.detail


def test_single_instance_lock_blocks_second_holder(tmp_path: Path) -> None:
    lock_file = tmp_path / "worker.lock"
    first = SingleInstanceLock(lock_file)
    second = SingleInstanceLock(lock_file)
    with first:
        with pytest.raises(InstanceAlreadyRunningError):
            second.acquire()
    with second:
        assert lock_file.exists()


def test_autostart_invokes_schtasks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("reel_mind.ops.autostart.os.name", "nt")
    captured: list[list[str]] = []

    def fake_run(args, **_kwargs):
        captured.append(args)
        return SimpleNamespace(returncode=0, stdout="SUCCESS", stderr="")

    ok, _ = install_autostart(tmp_path, tmp_path / "config.yaml", run_cmd=fake_run)
    assert ok is True
    assert "schtasks" in captured[0][0]
    assert "/Create" in captured[0]

    ok2, _ = uninstall_autostart(run_cmd=fake_run)
    assert ok2 is True
    assert "/Delete" in captured[1]
