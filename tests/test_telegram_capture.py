"""Tests for durable Telegram Bot API long-polling and notifications."""

import asyncio
from pathlib import Path
from typing import Any

import httpx

from reel_mind.capture.telegram import TelegramPoller, extract_urls_and_note
from reel_mind.config import AppConfig, EnvSecrets, TelegramConfig, load_config
from reel_mind.logging_utils import configure_logging
from reel_mind.notifications import Notifier
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import write_reel_note


def test_extract_urls_and_note() -> None:
    urls, note = extract_urls_and_note(
        "Check this Caddy config https://www.instagram.com/reel/C9SEsmYCx_M/?igsh=123 for lab"
    )
    assert urls == ["https://www.instagram.com/reel/C9SEsmYCx_M/"]
    assert note == "Check this Caddy config for lab"


async def test_telegram_durable_updates_allowlist_and_reply_ack(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        vault_dir=Path("vault"),
        db_path=Path("data/state.db"),
        telegram=TelegramConfig(enabled=True, allowed_chat_ids=[1001], notify_on_complete=True),
        secrets=EnvSecrets(_env_file=None, telegram_bot_token="bot-token"),
    )
    db = ReelDatabase(cfg.resolved_db_path)

    sent_payloads: list[dict[str, Any]] = []
    updates_batches = [
        {
            "ok": True,
            "result": [
                {
                    "update_id": 50,
                    "message": {
                        "message_id": 10,
                        "chat": {"id": 9999},  # unauthorized
                        "text": "https://www.instagram.com/reel/UNAUTH1/",
                    },
                },
                {
                    "update_id": 51,
                    "message": {
                        "message_id": 11,
                        "chat": {"id": 1001},
                        "text": "Great tip https://www.instagram.com/reel/TG0001/",
                    },
                },
            ],
        },
        {
            "ok": True,
            "result": [
                {
                    "update_id": 52,
                    "message": {
                        "message_id": 12,
                        "chat": {"id": 1001},
                        "text": "Actually test on NAS",
                        "reply_to_message": {"message_id": 777},
                    },
                },
                {
                    "update_id": 53,
                    "message": {
                        "message_id": 13,
                        "chat": {"id": 1001},
                        "text": "unrelated follow-up message",
                    },
                },
            ],
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8")
        if request.url.path.endswith("/getUpdates"):
            batch = updates_batches.pop(0)
            return httpx.Response(200, json=batch)
        if request.url.path.endswith("/sendMessage"):
            import json

            sent_payloads.append(json.loads(body))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 777}})
        return httpx.Response(404)

    wake = asyncio.Event()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        poller = TelegramPoller(cfg, db, wake_event=wake, client=client)
        assert await poller.poll_once(client) == 2
        assert wake.is_set() is True
        assert db.get_reel("UNAUTH1") is None
        assert db.get_reel("TG0001") is not None
        assert db.get_reel("TG0001").user_note == "Great tip"
        assert db.get_telegram_offset() == 51

        # Simulate note already written before user replies to ack
        note_path = write_reel_note(
            cfg.resolved_vault_dir,
            shortcode="TG0001",
            url="https://www.instagram.com/reel/TG0001/",
            creator="@demo",
            saved_at="2026-12-06",
            title="TG Tip",
            category="DevTools",
            core_takeaway="Tip",
            action_steps=[],
            tags=[],
            concepts=[],
            transcript="",
            caption="",
            signal="caption_only",
            user_note="Great tip",
        )
        db.mark_done("TG0001", note_path=str(note_path), title="TG Tip")

        assert await poller.poll_once(client) == 2
        assert db.get_reel("TG0001").user_note == "Actually test on NAS"
        assert "> **My Note:** Actually test on NAS" in note_path.read_text(encoding="utf-8")
        assert db.get_telegram_offset() == 53
        # Replaying update 51 should be ignored
        await poller.handle_update(
            client,
            {
                "update_id": 51,
                "message": {"message_id": 11, "chat": {"id": 1001}, "text": "dup"},
            },
        )
        assert len(sent_payloads) == 2


def test_notifier_throttles_auth_expired_alerts(tmp_path: Path) -> None:
    cfg = AppConfig(
        base_dir=tmp_path,
        db_path=Path("data/state.db"),
        telegram=TelegramConfig(enabled=True, allowed_chat_ids=[1001]),
        secrets=EnvSecrets(_env_file=None, telegram_bot_token="bot-token"),
    )
    db = ReelDatabase(cfg.resolved_db_path)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        notifier = Notifier(cfg, db, http_client=client)
        assert notifier.notify_auth_expired("login required") is True
        assert notifier.notify_auth_expired("login required again") is False
        assert len(calls) == 1


def test_env_chat_ids_and_httpx_log_suppression(tmp_path: Path) -> None:
    import logging

    env_file = tmp_path / ".env"
    env_file.write_text(
        "TELEGRAM_BOT_TOKEN=123:ABC\nTELEGRAM_ALLOWED_CHAT_IDS=111,222\n",
        encoding="utf-8",
    )
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("vault_dir: ./vault\n", encoding="utf-8")

    cfg = load_config(cfg_file, env_file)
    assert cfg.telegram.enabled is True
    assert cfg.telegram.allowed_chat_ids == [111, 222]

    configure_logging(tmp_path / "logs")
    assert logging.getLogger("httpx").level == logging.WARNING


def _load_with_env(tmp_path: Path, env_text: str) -> AppConfig:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "telegram:\n  enabled: false\n  allowed_chat_ids: []\n", encoding="utf-8"
    )
    env_file = tmp_path / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    return load_config(cfg_file, env_file)


def test_negative_group_chat_id_parsed(tmp_path: Path) -> None:
    cfg = _load_with_env(
        tmp_path, "TELEGRAM_BOT_TOKEN=x\nTELEGRAM_ALLOWED_CHAT_IDS=-1001234567890,42\n"
    )
    assert cfg.telegram.enabled is True
    assert cfg.telegram.allowed_chat_ids == [-1001234567890, 42]


def test_chat_ids_without_token_stay_disabled(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    cfg = _load_with_env(tmp_path, "TELEGRAM_ALLOWED_CHAT_IDS=42\n")
    assert cfg.telegram.enabled is False
    assert cfg.telegram.allowed_chat_ids == [42]
