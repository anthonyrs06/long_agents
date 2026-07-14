"""Simple file-backed idempotency for webhook alerts."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


class IdempotencyStore:
    def __init__(self, path: Path, *, ttl_sec: int = 86400 * 7) -> None:
        self.path = path
        self.ttl_sec = ttl_sec
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"keys": {}}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"keys": {}}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def _prune(self, keys: dict[str, float]) -> dict[str, float]:
        now = time.time()
        return {k: ts for k, ts in keys.items() if now - ts < self.ttl_sec}

    @staticmethod
    def make_key(strategy_id: str, alert_id: str, payload: dict[str, Any] | None = None) -> str:
        if alert_id:
            return f"{strategy_id}:{alert_id}"
        blob = json.dumps(payload or {}, sort_keys=True, default=str)
        digest = hashlib.sha256(blob.encode()).hexdigest()[:24]
        return f"{strategy_id}:hash:{digest}"

    def seen(self, key: str) -> bool:
        data = self._load()
        keys = self._prune(data.get("keys") or {})
        return key in keys

    def mark(self, key: str) -> None:
        data = self._load()
        keys = self._prune(data.get("keys") or {})
        keys[key] = time.time()
        data["keys"] = keys
        self._save(data)
