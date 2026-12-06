"""Unified notification dispatcher for local logs and Telegram alerts."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from reel_mind.config import AppConfig
from reel_mind.storage.db import ReelDatabase

logger = logging.getLogger(__name__)


class Notifier:
    """Dispatches operational alerts without breaking offline or CLI flows."""

    def __init__(
        self,
        cfg: AppConfig,
        db: ReelDatabase,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self._http = http_client

    def _can_send_telegram(self) -> bool:
        return bool(
            self.cfg.telegram.enabled
            and self.cfg.secrets.telegram_bot_token
            and self.cfg.telegram.allowed_chat_ids
        )

    def _send_telegram_text(self, text: str) -> bool:
        if not self._can_send_telegram():
            return False
        token = self.cfg.secrets.telegram_bot_token
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        sent_any = False
        client = self._http or httpx.Client(timeout=10.0)
        close_after = self._http is None
        try:
            for chat_id in self.cfg.telegram.allowed_chat_ids:
                try:
                    resp = client.post(url, json={"chat_id": chat_id, "text": text})
                    if resp.status_code < 300:
                        sent_any = True
                except Exception as exc:
                    logger.warning("Telegram notify failed for chat %s: %s", chat_id, exc)
        finally:
            if close_after:
                client.close()
        return sent_any

    def notify_auth_expired(self, reason: str) -> bool:
        """Alert once per auth_paused incident."""
        if not self.db.claim_auth_alert_once():
            return False
        msg = (
            "Reel Mind paused: Instagram cookies/auth expired.\n"
            f"Reason: {reason[:200]}\n"
            "Refresh cookies, then run `reel-mind auth resume`."
        )
        logger.error("auth_expired alert: %s", reason)
        return self._send_telegram_text(msg)

    def notify_reel_done(
        self,
        *,
        shortcode: str,
        title: str,
        category: str,
        tags: list[str],
        signal: str,
    ) -> bool:
        """Send concise completion summary if Telegram completion alerts are enabled."""
        if not self.cfg.telegram.notify_on_complete:
            return False
        tag_str = " ".join(f"#{t}" for t in tags[:4])
        msg = f"Saved [{shortcode}] {title}\nCategory: {category} ({signal})\n{tag_str}".strip()
        payload: dict[str, Any] = {"shortcode": shortcode, "category": category, "signal": signal}
        logger.info("reel_done %s", payload)
        return self._send_telegram_text(msg)
