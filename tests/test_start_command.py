"""Tests for the one-command `reel-mind` / `reel-mind start` entry point."""

from pathlib import Path

import pytest

from reel_mind import cli
from reel_mind.ops.doctor import DoctorCheck


def _patch(monkeypatch, checks: list[DoctorCheck]) -> dict[str, list]:
    calls: dict[str, list] = {"init": [], "launch": []}

    def fake_init(config_path, **_kwargs):
        calls["init"].append(config_path)
        Path(config_path).resolve().parent.joinpath(".env").write_text("", encoding="utf-8")

    monkeypatch.setattr(cli, "run_init", fake_init)
    monkeypatch.setattr(cli, "run_doctor", lambda *_a, **_k: checks)
    monkeypatch.setattr(cli, "_launch", lambda *a, **_k: calls["launch"].append(a) or 0)
    return calls


def test_bare_command_runs_setup_once_then_launches(tmp_path: Path, monkeypatch) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("vault_dir: ./vault\n", encoding="utf-8")
    calls = _patch(monkeypatch, [DoctorCheck("ffmpeg", "ok", "ok")])

    assert cli.app(["--config", str(cfg_path)]) == 0
    assert len(calls["init"]) == 1  # no .env yet: guided setup runs
    assert len(calls["launch"]) == 1

    assert cli.app(["--config", str(cfg_path), "start"]) == 0
    assert len(calls["init"]) == 1  # .env exists now: setup skipped
    assert len(calls["launch"]) == 2


def test_start_stops_on_failed_check(tmp_path: Path, monkeypatch, capsys) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("vault_dir: ./vault\n", encoding="utf-8")
    (tmp_path / ".env").write_text("", encoding="utf-8")
    calls = _patch(
        monkeypatch,
        [DoctorCheck("ffmpeg", "fail", "ffmpeg not found on PATH"), DoctorCheck("x", "ok", "")],
    )

    assert cli.app(["--config", str(cfg_path)]) == 1
    assert calls["launch"] == []
    out = capsys.readouterr().out
    assert "ffmpeg not found on PATH" in out
    assert "[OK" not in out  # only problems are shown


def test_main_help_lists_only_everyday_commands(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.app(["--help"])
    out = capsys.readouterr().out
    for name in ("start", "add", "search", "ask", "doctor", "init"):
        assert name in out
    assert "review-low-signal" not in out.split("Advanced")[0]
