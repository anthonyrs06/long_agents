"""Append-only trade event ledger + context JSON files."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def default_trades_root() -> Path:
    return Path("trading_agents") / "webhook_trades"


class TradeLedger:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or default_trades_root()

    def strategy_dir(self, strategy_id: str) -> Path:
        d = self.root / strategy_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "contexts").mkdir(exist_ok=True)
        return d

    def append_event(self, strategy_id: str, event: dict[str, Any]) -> Path:
        path = self.strategy_dir(strategy_id) / "trades.jsonl"
        line = dict(event)
        line.setdefault("ts", datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, default=str) + "\n")
        return path

    def read_events(self, strategy_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return ledger events newest-first (last `limit` lines of trades.jsonl)."""
        if limit < 1:
            return []
        path = self.root / strategy_id / "trades.jsonl"
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        events: list[dict[str, Any]] = []
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                events.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
        # Newest last on disk → reverse and take limit
        events.reverse()
        return events[:limit]

    def write_context(
        self,
        strategy_id: str,
        trade_id: str,
        phase: str,
        context: dict[str, Any],
    ) -> Path:
        path = self.strategy_dir(strategy_id) / "contexts" / f"{trade_id}_{phase}.json"
        path.write_text(json.dumps(context, indent=2, default=str), encoding="utf-8")
        return path
