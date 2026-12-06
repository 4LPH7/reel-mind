"""Windows Task Scheduler integration (`reel-mind autostart`)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

TASK_NAME = "ReelMindWorker"
RunnerFn = Callable[..., subprocess.CompletedProcess[str]]


def build_worker_command(base_dir: Path, config_path: Path) -> str:
    """Build the background command string launched on Windows logon."""
    uv_bin = shutil.which("uv")
    if uv_bin:
        return (
            f'"{uv_bin}" run --project "{base_dir}" '
            f'reel-mind --config "{config_path}" run'
        )
    return f'"{sys.executable}" -m reel_mind.cli --config "{config_path}" run'


def install_autostart(
    base_dir: Path,
    config_path: Path,
    *,
    run_cmd: RunnerFn = subprocess.run,
) -> tuple[bool, str]:
    """Register ReelMindWorker in Windows Task Scheduler (ONLOGON)."""
    if os.name != "nt":
        return False, "autostart Task Scheduler integration is supported on Windows only"
    cmd_str = build_worker_command(base_dir.resolve(), config_path.resolve())
    args = [
        "schtasks",
        "/Create",
        "/F",
        "/SC",
        "ONLOGON",
        "/TN",
        TASK_NAME,
        "/TR",
        cmd_str,
    ]
    res = run_cmd(args, capture_output=True, text=True, check=False)
    output = (res.stdout or res.stderr or "").strip()
    return res.returncode == 0, output or f"exit={res.returncode}"


def uninstall_autostart(
    *,
    run_cmd: RunnerFn = subprocess.run,
) -> tuple[bool, str]:
    """Remove ReelMindWorker from Windows Task Scheduler."""
    if os.name != "nt":
        return False, "autostart Task Scheduler integration is supported on Windows only"
    args = ["schtasks", "/Delete", "/F", "/TN", TASK_NAME]
    res = run_cmd(args, capture_output=True, text=True, check=False)
    output = (res.stdout or res.stderr or "").strip()
    return res.returncode == 0, output or f"exit={res.returncode}"


def autostart_status(
    *,
    run_cmd: RunnerFn = subprocess.run,
) -> tuple[bool, str]:
    """Query ReelMindWorker status in Windows Task Scheduler."""
    if os.name != "nt":
        return False, "autostart Task Scheduler integration is supported on Windows only"
    args = ["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"]
    res = run_cmd(args, capture_output=True, text=True, check=False)
    output = (res.stdout or res.stderr or "").strip()
    return res.returncode == 0, output or f"exit={res.returncode}"
