"""Durable Telegram Bot API long-polling ingestion adapter."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

import httpx

from reel_mind.capture.adapters import parse_source_url
from reel_mind.config import AppConfig
from reel_mind.storage.db import ReelDatabase
from reel_mind.storage.vault_writer import patch_note_user_note

logger = logging.getLogger(__name__)

URL_CANDIDATE_RE = re.compile(r"https?://[^\s<>\]\)]+")


def extract_urls_and_note(text: str, *, allow_articles: bool = False) -> tuple[list[str], str]:
    """Extract supported URLs and treat remaining non-URL text as user_note."""
    if not text:
        return [], ""
    urls: list[str] = []
    remaining = text
    for match in URL_CANDIDATE_RE.finditer(text):
        raw = match.group(0).rstrip(".,!?:;\"'")
        try:
            parsed = parse_source_url(raw, allow_articles=allow_articles)
        except ValueError:
            continue
        if parsed.canonical_url not in urls:
            urls.append(parsed.canonical_url)
        remaining = remaining.replace(match.group(0), " ")
    note = re.sub(r"\s+", " ", remaining).strip()
    return urls, note[:500]


class TelegramPoller:
    """Long-polls Telegram getUpdates with durable update_id persistence."""

    def __init__(
        self,
        cfg: AppConfig,
        db: ReelDatabase,
        *,
        wake_event: asyncio.Event | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.wake_event = wake_event
        self._client = client

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.cfg.secrets.telegram_bot_token}/{method}"

    async def _send_reply(
        self,
        client: httpx.AsyncClient,
        *,
        chat_id: int,
        reply_to_message_id: int,
        text: str,
    ) -> int | None:
        try:
            resp = await client.post(
                self._api_url("sendMessage"),
                json={
                    "chat_id": chat_id,
                    "reply_to_message_id": reply_to_message_id,
                    "text": text,
                },
            )
            if resp.status_code < 300:
                data = resp.json()
                msg_id = data.get("result", {}).get("message_id")
                return int(msg_id) if msg_id is not None else None
        except Exception as exc:
            logger.warning("Failed sending Telegram ack: %s", exc)
        return None

    async def handle_update(self, client: httpx.AsyncClient, update: dict[str, Any]) -> None:
        """Process one Telegram Update safely and persist update_id."""
        update_id = int(update["update_id"])
        if self.db.is_telegram_update_seen(update_id):
            return

        message = update.get("message") or update.get("edited_message")
        if not isinstance(message, dict):
            self.db.record_telegram_update(
                update_id=update_id, chat_id=0, message_id=0, status="ignored_non_message"
            )
            return

        chat_id = int(message.get("chat", {}).get("id", 0))
        message_id = int(message.get("message_id", 0))
        allowed = set(self.cfg.telegram.allowed_chat_ids)
        if not allowed or chat_id not in allowed:
            logger.warning("Rejected Telegram message from unauthorized chat_id=%s", chat_id)
            self.db.record_telegram_update(
                update_id=update_id, chat_id=chat_id, message_id=message_id, status="unauthorized"
            )
            return

        text = str(message.get("text") or message.get("caption") or "").strip()
        allow_articles = self.cfg.capture.allow_articles
        urls, note = extract_urls_and_note(text, allow_articles=allow_articles)

        if not urls:
            reply_to = message.get("reply_to_message")
            if isinstance(reply_to, dict) and text:
                ack_id = int(reply_to.get("message_id", 0))
                shortcode = self.db.lookup_shortcode_by_ack(ack_id)
                if shortcode:
                    self.db.update_user_note(shortcode, text)
                    rec = self.db.get_reel(shortcode)
                    if rec and rec.note_path:
                        patch_note_user_note(Path(rec.note_path), text)
                    await self._send_reply(
                        client,
                        chat_id=chat_id,
                        reply_to_message_id=message_id,
                        text=f"Attached note to {shortcode}.",
                    )
                    self.db.record_telegram_update(
                        update_id=update_id,
                        chat_id=chat_id,
                        message_id=message_id,
                        shortcode=shortcode,
                        status="note_attached",
                    )
                    return

            self.db.record_telegram_update(
                update_id=update_id, chat_id=chat_id, message_id=message_id, status="no_url"
            )
            return

        last_shortcode = ""
        queued_shortcodes: list[str] = []
        for url in urls:
            parsed = parse_source_url(url, allow_articles=allow_articles)
            last_shortcode = parsed.item_id
            inserted = self.db.enqueue_reel(
                parsed.item_id,
                parsed.canonical_url,
                source="telegram",
                user_note=note,
                max_retries=self.cfg.worker.max_job_retries,
            )
            if inserted:
                queued_shortcodes.append(parsed.item_id)

        if self.wake_event is not None:
            self.wake_event.set()

        if queued_shortcodes:
            ack_text = (
                f"Queued {', '.join(queued_shortcodes)}. "
                "Reply to this message to attach a note."
            )
        else:
            ack_text = (
                f"Already tracked: {last_shortcode}. "
                "Reply to this message to update its note."
            )
        ack_msg_id = await self._send_reply(
            client,
            chat_id=chat_id,
            reply_to_message_id=message_id,
            text=ack_text,
        )
        self.db.record_telegram_update(
            update_id=update_id,
            chat_id=chat_id,
            message_id=message_id,
            bot_ack_message_id=ack_msg_id,
            shortcode=last_shortcode,
            status="queued" if queued_shortcodes else "duplicate",
        )

    async def poll_once(self, client: httpx.AsyncClient) -> int:
        """Fetch and handle one getUpdates batch; returns update count processed."""
        stored_offset = self.db.get_telegram_offset()
        params: dict[str, Any] = {
            "timeout": self.cfg.telegram.poll_timeout_sec,
            "allowed_updates": ["message"],
        }
        if stored_offset > 0:
            params["offset"] = stored_offset + 1

        resp = await client.post(self._api_url("getUpdates"), json=params)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or not payload.get("ok"):
            return 0
        updates = payload.get("result", [])
        for update in updates:
            if isinstance(update, dict) and "update_id" in update:
                await self.handle_update(client, update)
        return len(updates)

    async def run_forever(self) -> None:
        """Run Telegram long-polling loop until cancelled."""
        if not self.cfg.telegram.enabled or not self.cfg.secrets.telegram_bot_token:
            return
        if not self.cfg.telegram.allowed_chat_ids:
            logger.warning("Telegram enabled but allowed_chat_ids is empty; polling disabled")
            return

        timeout = float(self.cfg.telegram.poll_timeout_sec + 15)
        client = self._client or httpx.AsyncClient(timeout=timeout)
        close_after = self._client is None
        try:
            while True:
                try:
                    await self.poll_once(client)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Telegram poll error: %s", exc)
                    await asyncio.sleep(5.0)
        finally:
            if close_after:
                await client.aclose()
