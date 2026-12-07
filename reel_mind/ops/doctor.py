"""Health diagnostics for Reel Mind dependencies, DB, Vault, OmniRoute, and Telegram."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx
import yt_dlp

from reel_mind.config import AppConfig
from reel_mind.storage.db import ReelDatabase


@dataclass(frozen=True)
class DoctorCheck:
    """Single diagnostic check outcome."""

    name: str
    status: str  # ok | warn | fail
    detail: str


def _check_ffmpeg() -> DoctorCheck:
    try:
        res = subprocess.run(
            ["ffmpeg", "-version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            first_line = (res.stdout or "").splitlines()[0] if res.stdout else "ok"
            return DoctorCheck("ffmpeg", "ok", first_line[:80])
        return DoctorCheck("ffmpeg", "fail", f"exited with code {res.returncode}")
    except FileNotFoundError:
        return DoctorCheck("ffmpeg", "fail", "ffmpeg not found on PATH")
    except Exception as exc:
        return DoctorCheck("ffmpeg", "fail", str(exc))


def _check_vault(vault_dir: Path) -> DoctorCheck:
    try:
        vault_dir.mkdir(parents=True, exist_ok=True)
        probe = vault_dir / ".doctor_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        has_base = (vault_dir / "triage.base").exists()
        if not has_base:
            return DoctorCheck("vault", "warn", f"writable ({vault_dir}), missing triage.base")
        return DoctorCheck("vault", "ok", f"writable ({vault_dir})")
    except Exception as exc:
        return DoctorCheck("vault", "fail", str(exc))


def _check_omniroute(cfg: AppConfig) -> DoctorCheck:
    url = f"{cfg.llm.base_url.rstrip('/')}/models"
    headers = (
        {"Authorization": f"Bearer {cfg.secrets.omniroute_api_key}"}
        if cfg.secrets.omniroute_api_key
        else {}
    )
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url, headers=headers)
        if resp.status_code == 200:
            return DoctorCheck("omniroute", "ok", f"reachable at {cfg.llm.base_url}")
        if resp.status_code in {401, 403}:
            return DoctorCheck(
                "omniroute",
                "warn",
                f"reachable ({resp.status_code}); check OMNIROUTE_API_KEY in .env",
            )
        return DoctorCheck("omniroute", "warn", f"HTTP {resp.status_code} from {url}")
    except Exception as exc:
        return DoctorCheck("omniroute", "warn", f"unreachable ({exc})")


def _check_telegram(cfg: AppConfig) -> DoctorCheck:
    if not cfg.telegram.enabled and not cfg.secrets.telegram_bot_token:
        return DoctorCheck("telegram", "ok", "disabled")
    if not cfg.secrets.telegram_bot_token:
        return DoctorCheck("telegram", "fail", "telegram.enabled=true but TELEGRAM_BOT_TOKEN empty")
    if not cfg.telegram.allowed_chat_ids:
        return DoctorCheck("telegram", "warn", "allowed_chat_ids is empty (fail-closed)")
    url = f"https://api.telegram.org/bot{cfg.secrets.telegram_bot_token}/getMe"
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(url)
        data = resp.json()
        if resp.status_code == 200 and data.get("ok"):
            username = data.get("result", {}).get("username", "bot")
            return DoctorCheck("telegram", "ok", f"@{username} connected")
        return DoctorCheck("telegram", "fail", f"getMe failed ({resp.status_code})")
    except Exception as exc:
        return DoctorCheck("telegram", "warn", f"getMe unreachable ({exc})")


def _check_ig_cookies(cfg: AppConfig, *, probe_ig: bool) -> DoctorCheck:
    cookies = cfg.resolved_cookies_file
    if cookies is not None and not cookies.exists():
        return DoctorCheck("ig_auth", "warn", f"cookies_file missing: {cookies}")
    if cookies is None and not cfg.fetcher.cookies_from_browser:
        return DoctorCheck("ig_auth", "warn", "no cookies_file configured")
    if not probe_ig:
        src = str(cookies) if cookies else str(cfg.fetcher.cookies_from_browser)
        return DoctorCheck("ig_auth", "ok", f"configured ({src})")
    try:
        opts = {"quiet": True, "no_warnings": True, "socket_timeout": 15}
        if cookies is not None:
            opts["cookiefile"] = str(cookies)
        else:
            opts["cookiesfrombrowser"] = (cfg.fetcher.cookies_from_browser,)
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info("https://www.instagram.com/instagram/", download=False)
        return DoctorCheck("ig_auth", "ok", "Instagram probe succeeded")
    except Exception as exc:
        return DoctorCheck("ig_auth", "warn", f"Instagram probe failed: {str(exc)[:100]}")


def run_doctor(cfg: AppConfig, db: ReelDatabase, *, probe_ig: bool = False) -> list[DoctorCheck]:
    """Run all Reel Mind health checks and return structured statuses."""
    checks: list[DoctorCheck] = [
        DoctorCheck("python", "ok", f"{sys.version_info.major}.{sys.version_info.minor}"),
        DoctorCheck("yt-dlp", "ok", yt_dlp.version.__version__),
        _check_ffmpeg(),
    ]

    integrity = db.integrity_check()
    schema_v = db.get_schema_version()
    db_status = "ok" if integrity == "ok" else "fail"
    checks.append(DoctorCheck("sqlite", db_status, f"integrity={integrity}, schema=v{schema_v}"))

    checks.append(_check_vault(cfg.resolved_vault_dir))
    checks.append(_check_omniroute(cfg))
    checks.append(_check_telegram(cfg))
    checks.append(_check_ig_cookies(cfg, probe_ig=probe_ig))

    stats = db.get_stats()
    counts = db.embedding_counts_by_model()
    per_model = ", ".join(f"{model}: {n}" for model, n in counts.items()) or "none"
    mixed = len(counts) > 1
    emb_detail = (
        f"provider={cfg.embeddings.provider}, indexed={sum(counts.values())} ({per_model})"
    )
    if mixed:
        emb_detail += "; mixed models, run reel-mind embed"
    checks.append(
        DoctorCheck(
            "embeddings",
            "warn" if mixed else "ok",
            emb_detail,
        )
    )
    drop_dir = cfg.resolved_drop_dir
    checks.append(
        DoctorCheck(
            "drop_dir",
            "ok" if drop_dir.exists() else "warn",
            f"{drop_dir} ({'exists' if drop_dir.exists() else 'will be created on run'})",
        )
    )

    auth_paused, auth_reason = db.get_auth_state()
    if auth_paused:
        checks.append(DoctorCheck("queue", "warn", f"AUTH_PAUSED ({auth_reason[:80]})"))
    else:
        checks.append(
            DoctorCheck(
                "queue",
                "ok",
                (
                    f"pending={stats['pending']}, retry_wait={stats['retry_wait']}, "
                    f"dead_letter={stats['dead_letter']}, done={stats['done']}"
                ),
            )
        )
    return checks
