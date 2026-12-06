"""Lightweight Windows System Tray companion (`reel-mind tray`)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def build_tray_powershell_script(
    *,
    dashboard_url: str,
    health_url: str,
    worker_pid: int | None = None,
) -> str:
    """Generate a self-contained PowerShell NotifyIcon script (zero extra deps)."""
    kill_block = (
        f"Stop-Process -Id {worker_pid} -ErrorAction SilentlyContinue"
        if worker_pid
        else ""
    )
    return f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$icon = [System.Drawing.SystemIcons]::Information
$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.Icon = $icon
$tray.Text = "Reel Mind"
$tray.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip

$openItem = $menu.Items.Add("Open Dashboard")
$openItem.Add_Click({{ Start-Process "{dashboard_url}" }})

$statusItem = $menu.Items.Add("Check Queue Status")
$statusItem.Add_Click({{
    try {{
        $resp = Invoke-RestMethod -Uri "{health_url}" -TimeoutSec 3
        $msg = "Pending: $($resp.queue_pending) | Retry: $($resp.queue_retry_wait)"
        if ($resp.auth_paused) {{ $msg += " | AUTH PAUSED" }}
        $tray.ShowBalloonTip(3000, "Reel Mind", $msg, [System.Windows.Forms.ToolTipIcon]::Info)
    }} catch {{
        $warnIcon = [System.Windows.Forms.ToolTipIcon]::Warning
        $tray.ShowBalloonTip(3000, "Reel Mind", "Server unreachable", $warnIcon)
    }}
}})

$exitItem = $menu.Items.Add("Quit Reel Mind")
$exitItem.Add_Click({{
    {kill_block}
    $tray.Visible = $false
    $tray.Dispose()
    [System.Windows.Forms.Application]::Exit()
}})

$tray.ContextMenuStrip = $menu
$tray.Add_DoubleClick({{ Start-Process "{dashboard_url}" }})
[System.Windows.Forms.Application]::Run()
""".strip()


def launch_windows_tray(
    config_path: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
) -> int:
    """Start `reel-mind run` in background and attach a Windows system tray icon."""
    if os.name != "nt":
        print("System tray companion is supported on Windows only.", file=sys.stderr)
        return 1

    worker_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "reel_mind.cli",
            "--config",
            str(config_path),
            "run",
            "--host",
            host,
            "--port",
            str(port),
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    script = build_tray_powershell_script(
        dashboard_url=f"http://{host}:{port}/dashboard",
        health_url=f"http://{host}:{port}/health",
        worker_pid=worker_proc.pid,
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", script],
            check=False,
        )
        return res.returncode
    finally:
        if worker_proc.poll() is None:
            worker_proc.terminate()
