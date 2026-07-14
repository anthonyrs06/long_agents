"""Poll webhook executors and write exit events + exit context."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from condor.webhook.ledger import TradeLedger, default_trades_root
from condor.webhook.store import StrategyStore

log = logging.getLogger(__name__)


def _default_poll_sec() -> float:
    raw = os.environ.get("WEBHOOK_WATCHER_POLL_SEC", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return 15.0


class CloseWatcher:
    """Track open webhook trades and log exits when executors disappear/close."""

    def __init__(
        self,
        *,
        store: StrategyStore | None = None,
        trades_root: Path | None = None,
        poll_sec: float | None = None,
    ) -> None:
        self.store = store or StrategyStore()
        self.ledger = TradeLedger(trades_root or default_trades_root())
        self.poll_sec = _default_poll_sec() if poll_sec is None else float(poll_sec)
        self._known: dict[str, dict[str, Any]] = {}  # executor_id -> meta
        self._task: asyncio.Task | None = None
        self._state_path = (trades_root or default_trades_root()) / "_watcher_state.json"
        self._load_state()

    def _load_state(self) -> None:
        if self._state_path.exists():
            try:
                self._known = json.loads(self._state_path.read_text(encoding="utf-8"))
            except Exception:
                self._known = {}

    def _save_state(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.write_text(json.dumps(self._known), encoding="utf-8")

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="webhook-close-watcher")

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("webhook close watcher tick failed")
            await asyncio.sleep(self.poll_sec)

    async def tick(self) -> None:
        from condor.fetchers.executors import fetch_all_executors
        from condor.webhook.runtime import _get_client, build_entry_service

        service = build_entry_service()
        seen_ids: set[str] = set()

        for strategy in self.store.list():
            try:
                client = await _get_client(strategy.server)
            except Exception:
                continue

            try:
                items = await fetch_all_executors(
                    client, controller_ids=[strategy.controller_id]
                )
            except TypeError:
                items = await fetch_all_executors(client)
                items = [
                    ex
                    for ex in items
                    if str(
                        (ex.get("config") or ex).get("controller_id")
                        or ex.get("controller_id")
                        or ""
                    )
                    == strategy.controller_id
                ]
            except Exception:
                log.exception("fetch executors for %s failed", strategy.strategy_id)
                continue

            for ex in items:
                eid = str(ex.get("executor_id") or ex.get("id") or "")
                if not eid:
                    continue
                status = str(ex.get("status") or ex.get("executor_status") or "").lower()
                seen_ids.add(eid)

                if status in {"terminated", "completed", "failed", "stopped", "closed"}:
                    if eid in self._known and not self._known[eid].get("closed"):
                        await self._record_exit(strategy, ex, eid, service)
                    continue

                # Track open
                if eid not in self._known:
                    self._known[eid] = {
                        "strategy_id": strategy.strategy_id,
                        "trade_id": None,
                        "closed": False,
                    }

            # Executors that vanished from search — treat as closed if we tracked them
            for eid, meta in list(self._known.items()):
                if meta.get("strategy_id") != strategy.strategy_id:
                    continue
                if meta.get("closed"):
                    continue
                if eid not in seen_ids:
                    await self._record_exit(
                        strategy,
                        {"executor_id": eid, "status": "vanished", "net_pnl_quote": None},
                        eid,
                        service,
                    )

        self._save_state()

    async def _record_exit(self, strategy, ex: dict[str, Any], eid: str, service) -> None:
        trade_id = (
            (self._known.get(eid) or {}).get("trade_id")
            or f"{strategy.strategy_id}_exit_{eid[:8]}"
        )
        mid = 0.0
        try:
            mid = await service.get_mid_price(strategy=strategy) if service.get_mid_price else 0.0
        except Exception:
            mid = 0.0

        context = {"mid": mid, "executor": {"id": eid, "status": ex.get("status")}}
        if service.capture_context:
            try:
                maybe = service.capture_context(strategy, mid=mid)
                if asyncio.iscoroutine(maybe):
                    context = await maybe
                else:
                    context = maybe
            except Exception:
                pass

        ctx_path = self.ledger.write_context(
            strategy.strategy_id, trade_id, "exit", context
        )
        pnl = None
        for key in ("net_pnl_quote", "pnl_quote", "realized_pnl_quote", "close_pnl"):
            if ex.get(key) is not None:
                pnl = float(ex[key])
                break
        close_type = ex.get("close_type") or ex.get("status") or "unknown"

        self.ledger.append_event(
            strategy.strategy_id,
            {
                "event": "exit",
                "trade_id": trade_id,
                "executor_id": eid,
                "close_type": close_type,
                "pnl": pnl,
                "context_path": str(ctx_path),
            },
        )
        self._known[eid] = {
            "strategy_id": strategy.strategy_id,
            "trade_id": trade_id,
            "closed": True,
        }


_watcher: CloseWatcher | None = None


def get_close_watcher() -> CloseWatcher:
    global _watcher
    if _watcher is None:
        _watcher = CloseWatcher()
    return _watcher
