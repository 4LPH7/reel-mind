"""Interactive and non-interactive initialization wizard (`reel-mind init`)."""

from __future__ import annotations

import secrets
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml

from reel_mind.config import AppConfig, load_config
from reel_mind.storage.vault_writer import atomic_write_text

DEFAULT_TRIAGE_BASE = """filters:
  and:
    - 'file.inFolder("reels")'
    - 'file.ext == "md"'

properties:
  note.title:
    displayName: "Title"
  note.category:
    displayName: "Category"
  note.status:
    displayName: "Status"
  note.creator:
    displayName: "Creator"
  note.saved_at:
    displayName: "Saved"
  note.tags:
    displayName: "Tags"

views:
  - type: kanban
    name: "Workflow"
    groupBy:
      property: note.status
      direction: ASC
    groupOrder:
      - inbox
      - actionable
      - reference
      - archived
      - trash
    image: note.cover
    order:
      - note.title
      - note.category
      - note.creator

  - type: cards
    name: "Inbox (Visual Triage)"
    filters:
      and:
        - 'note.status == "inbox"'
    image: note.cover
    order:
      - note.title
      - note.category
      - note.creator
      - note.saved_at

  - type: cards
    name: "Unchanged for 14+ Days"
    filters:
      and:
        - 'note.status == "inbox"'
        - 'file.mtime < now() - "14 days"'
    image: note.cover
    order:
      - note.title
      - note.saved_at

  - type: table
    name: "Actionable"
    filters:
      and:
        - 'note.status == "actionable"'
    order:
      - note.title
      - note.category
      - note.tags
      - note.saved_at

  - type: table
    name: "Reference"
    filters:
      and:
        - 'note.status == "reference"'
    order:
      - note.title
      - note.category
      - note.tags
      - note.saved_at
"""


@dataclass(frozen=True)
class InitResult:
    """Artifacts generated or verified by `reel-mind init`."""

    config_path: Path
    env_path: Path
    vault_dir: Path
    ffmpeg_found: bool
    omniroute_models: list[str]


def detect_ffmpeg() -> bool:
    """Check whether ffmpeg executes cleanly on PATH."""
    if shutil.which("ffmpeg") is None:
        return False
    try:
        res = subprocess.run(
            ["ffmpeg", "-version"],
            check=False,
            capture_output=True,
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def probe_omniroute_models(base_url: str, api_key: str = "") -> list[str]:
    """Query OmniRoute /models if reachable; return model IDs or empty list."""
    url = f"{base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code >= 300:
                return []
            data = resp.json()
            items = data.get("data", []) if isinstance(data, dict) else []
            return [str(m["id"]) for m in items if isinstance(m, dict) and "id" in m]
    except Exception:
        return []


def _parse_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        values[k.strip()] = v.strip()
    return values


def _write_env_file(env_path: Path, values: dict[str, str]) -> None:
    lines = [f"{key}={val}" for key, val in values.items()]
    atomic_write_text(env_path, "\n".join(lines) + "\n")


def ensure_vault_scaffold(vault_dir: Path) -> None:
    """Create vault subdirectories and triage.base if missing."""
    for sub in ("reels", "concepts", "assets"):
        (vault_dir / sub).mkdir(parents=True, exist_ok=True)
    triage_path = vault_dir / "triage.base"
    if not triage_path.exists():
        atomic_write_text(triage_path, DEFAULT_TRIAGE_BASE)


def run_init(
    config_path: Path | str = "config.yaml",
    *,
    non_interactive: bool = False,
    vault_dir: str | None = None,
    omniroute_url: str | None = None,
    omniroute_key: str | None = None,
    model: str | None = None,
    telegram_token: str | None = None,
    telegram_chat_id: int | None = None,
) -> InitResult:
    """Initialize config.yaml, .env, and Obsidian vault structure."""
    cfg_path = Path(config_path).resolve()
    base_dir = cfg_path.parent
    env_path = base_dir / ".env"

    existing_cfg = load_config(cfg_path, env_path) if cfg_path.exists() else AppConfig(
        base_dir=base_dir
    )
    existing_env = _parse_env_file(env_path)
    ffmpeg_ok = detect_ffmpeg()

    raw_cfg_pre: dict[str, Any] = {}
    if cfg_path.exists():
        loaded_pre = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded_pre, dict):
            raw_cfg_pre = loaded_pre

    chosen_vault = vault_dir or str(raw_cfg_pre.get("vault_dir") or existing_cfg.vault_dir)
    chosen_url = (
        omniroute_url
        or existing_env.get("OMNIROUTE_BASE_URL")
        or existing_cfg.llm.base_url
    )
    chosen_key = (
        omniroute_key
        if omniroute_key is not None
        else existing_env.get("OMNIROUTE_API_KEY", existing_cfg.secrets.omniroute_api_key)
    )
    chosen_model = model or existing_env.get("OMNIROUTE_MODEL") or existing_cfg.llm.model
    chosen_tg_token = (
        telegram_token
        if telegram_token is not None
        else existing_env.get("TELEGRAM_BOT_TOKEN", existing_cfg.secrets.telegram_bot_token)
    )
    chat_ids = list(existing_cfg.telegram.allowed_chat_ids)
    if telegram_chat_id is not None and telegram_chat_id not in chat_ids:
        chat_ids.append(telegram_chat_id)

    if not non_interactive:
        print(f"FFmpeg on PATH: {'OK' if ffmpeg_ok else 'MISSING (install ffmpeg)'}")
        v_in = input(f"Obsidian vault dir [{chosen_vault}]: ").strip()
        if v_in:
            chosen_vault = v_in
        url_in = input(f"OmniRoute base URL [{chosen_url}]: ").strip()
        if url_in:
            chosen_url = url_in
        key_hint = "set" if chosen_key else "empty"
        key_in = input(f"OmniRoute API key [{key_hint}]: ").strip()
        if key_in:
            chosen_key = key_in

    models = probe_omniroute_models(chosen_url, chosen_key)
    if not non_interactive:
        if models:
            print(f"Detected OmniRoute models: {', '.join(models[:8])}")
        m_in = input(f"LLM model/combo [{chosen_model}]: ").strip()
        if m_in:
            chosen_model = m_in
        tg_hint = "set" if chosen_tg_token else "skip"
        tg_in = input(f"Telegram Bot Token [{tg_hint}]: ").strip()
        if tg_in:
            chosen_tg_token = tg_in
        if chosen_tg_token and not chat_ids:
            cid_in = input("Allowed Telegram numeric chat ID (optional): ").strip()
            if cid_in.lstrip("-").isdigit():
                chat_ids.append(int(cid_in))

    webhook_secret = existing_env.get("REEL_MIND_WEBHOOK_SECRET") or secrets.token_urlsafe(32)
    env_payload = {
        **existing_env,  # keep keys the wizard does not manage
        "OMNIROUTE_BASE_URL": chosen_url,
        "OMNIROUTE_API_KEY": chosen_key,
        "OMNIROUTE_MODEL": chosen_model,
        "OMNIROUTE_VISION_MODEL": existing_env.get("OMNIROUTE_VISION_MODEL", ""),
        "REEL_MIND_WEBHOOK_SECRET": webhook_secret,
        "TELEGRAM_BOT_TOKEN": chosen_tg_token,
    }
    # Chat IDs are personal: they live in gitignored .env, never in config.yaml.
    # load_config enables Telegram when both the token and these IDs are set.
    if chat_ids:
        env_payload["TELEGRAM_ALLOWED_CHAT_IDS"] = ",".join(str(cid) for cid in chat_ids)
    _write_env_file(env_path, env_payload)

    raw_cfg: dict[str, Any] = {}
    before_dump = ""
    if cfg_path.exists():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_cfg = loaded
            before_dump = yaml.safe_dump(loaded, sort_keys=False, allow_unicode=True)

    raw_cfg["vault_dir"] = chosen_vault
    raw_cfg.setdefault("db_path", "./data/state.db")
    raw_cfg.setdefault("temp_dir", "./data/tmp")
    raw_cfg.setdefault("keep_thumbnails", True)
    llm_section = raw_cfg.setdefault("llm", {})
    llm_section["base_url"] = chosen_url
    llm_section["model"] = chosen_model

    tg_section = raw_cfg.setdefault("telegram", {})
    tg_section["enabled"] = False  # turned on at load time from .env
    tg_section["allowed_chat_ids"] = []  # migrates any old IDs out of YAML
    tg_section.setdefault("poll_timeout_sec", 30)
    tg_section.setdefault("notify_on_complete", True)

    cap_section = raw_cfg.setdefault("capture", {})
    cap_section.setdefault("allow_articles", True)
    cap_section.setdefault("drop_folder", "./data/drop")
    cap_section.setdefault("drop_poll_sec", 10.0)

    emb_section = raw_cfg.setdefault("embeddings", {})
    emb_section.setdefault("provider", "auto")
    emb_section.setdefault("model", "text-embedding-3-small")
    emb_section.setdefault("dims", 384)

    after_dump = yaml.safe_dump(raw_cfg, sort_keys=False, allow_unicode=True)
    # Compare normalized Vault path so default "./vault" doesn't strip comments unnecessarily
    if not cfg_path.exists() or after_dump != before_dump:
        atomic_write_text(cfg_path, after_dump)

    drop_dir = Path(cap_section["drop_folder"])
    if not drop_dir.is_absolute():
        drop_dir = (base_dir / drop_dir).resolve()
    drop_dir.mkdir(parents=True, exist_ok=True)

    resolved_vault = Path(chosen_vault)
    if not resolved_vault.is_absolute():
        resolved_vault = (base_dir / resolved_vault).resolve()
    ensure_vault_scaffold(resolved_vault)

    return InitResult(
        config_path=cfg_path,
        env_path=env_path,
        vault_dir=resolved_vault,
        ffmpeg_found=ffmpeg_ok,
        omniroute_models=models,
    )
