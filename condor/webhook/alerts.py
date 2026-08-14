"""Telegram-oriented webhook alert helper with per-kind/strategy dedupe."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

log = logging.getLogger(__name__)

SendCallback = Callable[[str, dict[str, Any]], None]


class WebhookAlerter:
    """Notify operators; suppress duplicate kind+strategy within a cooldown window."""

    def __init__(
        self,
        *,
        cooldown_sec: float = 300.0,
        send: SendCallback | None = None,
    ) -> None:
        self.cooldown_sec = float(cooldown_sec)
        self._send = send
        self._last_sent: dict[tuple[str, str], float] = {}

    def notify(self, kind: str, payload: dict[str, Any]) -> bool:
        """
        Attempt to send an alert.

        Returns True if the alert was emitted (or would be), False if deduped.
        """
        strategy_id = str(payload.get("strategy_id") or "")
        key = (str(kind), strategy_id)
        now = time.time()
        last = self._last_sent.get(key)
        if last is not None and (now - last) < self.cooldown_sec:
            log.debug("webhook alert deduped kind=%s strategy_id=%s", kind, strategy_id)
            return False
        self._last_sent[key] = now
        if self._send is not None:
            self._send(kind, payload)
        else:
            log.warning("webhook alert kind=%s payload=%s", kind, payload)
        return True
