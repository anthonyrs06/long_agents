"""Webhook alert → position entry orchestration."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from condor.webhook.executor_config import build_position_executor_config
from condor.webhook.idempotency import IdempotencyStore
from condor.webhook.ledger import TradeLedger
from condor.webhook.models import WebhookStrategy
from condor.webhook.opposite import OppositeDecision, decide_opposite_signal
from condor.webhook.parse import ParseError, parse_tradingview_alert

log = logging.getLogger(__name__)

CreateExecutorFn = Callable[..., Awaitable[dict[str, Any]]]
StopExecutorFn = Callable[..., Awaitable[dict[str, Any]]]
ListOpenFn = Callable[..., Awaitable[list[dict[str, Any]]]]
GetMidFn = Callable[..., Awaitable[float]]
CaptureContextFn = Callable[..., Any]


def _executor_side(ex: dict[str, Any]) -> int | None:
    cfg = ex.get("config") or ex
    side = cfg.get("side")
    if side is None:
        return None
    try:
        return int(side)
    except (TypeError, ValueError):
        return None


def _executor_id(ex: dict[str, Any]) -> str:
    return str(ex.get("executor_id") or ex.get("id") or "")


def _is_active(ex: dict[str, Any]) -> bool:
    status = str(ex.get("status") or ex.get("executor_status") or "").lower()
    if status in {"terminated", "completed", "failed", "stopped", "closed"}:
        return False
    # Hummingbot often uses numeric status; treat missing as active if present in open list
    return True


class WebhookEntryService:
    def __init__(
        self,
        *,
        trades_root: Path | None = None,
        create_executor: CreateExecutorFn | None = None,
        stop_executor: StopExecutorFn | None = None,
        get_mid_price: GetMidFn | None = None,
        list_open_executors: ListOpenFn | None = None,
        capture_context: CaptureContextFn | None = None,
        idempotency: IdempotencyStore | None = None,
        flip_timeout_sec: float = 30.0,
        flip_poll_sec: float = 0.5,
    ) -> None:
        self.ledger = TradeLedger(trades_root)
        self.create_executor = create_executor
        self.stop_executor = stop_executor
        self.get_mid_price = get_mid_price
        self.list_open_executors = list_open_executors
        self.capture_context = capture_context
        root = trades_root or Path("trading_agents") / "webhook_trades"
        self.idempotency = idempotency or IdempotencyStore(root / "_idempotency.json")
        self.flip_timeout_sec = flip_timeout_sec
        self.flip_poll_sec = flip_poll_sec
        self._last_entry_ts: dict[str, float] = {}

    async def handle_alert(
        self,
        strategy: WebhookStrategy,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if not strategy.enabled:
            return {"status": "disabled", "strategy_id": strategy.strategy_id}

        try:
            alert = parse_tradingview_alert(payload)
        except ParseError as e:
            return {"status": "error", "error": str(e)}

        idem_key = IdempotencyStore.make_key(strategy.strategy_id, alert.alert_id, payload)
        if self.idempotency.seen(idem_key):
            return {"status": "duplicate", "strategy_id": strategy.strategy_id, "alert_id": alert.alert_id}
        self.idempotency.mark(idem_key)

        now = time.time()
        last = self._last_entry_ts.get(strategy.strategy_id, 0)
        if strategy.cooldown_sec > 0 and (now - last) < strategy.cooldown_sec:
            # Still allow opposite flip / policy decisions; cooldown only blocks fresh ENTER
            pass

        open_ex = []
        if self.list_open_executors:
            try:
                open_ex = [
                    ex
                    for ex in await self.list_open_executors(strategy=strategy)
                    if _is_active(ex)
                ]
            except Exception:
                log.exception("list_open_executors failed")
                open_ex = []

        open_sides = [s for s in (_executor_side(ex) for ex in open_ex) if s is not None]
        decision = decide_opposite_signal(
            incoming_side=alert.side,
            open_sides=open_sides,
            policy=strategy.on_opposite_signal,
            max_open_positions=strategy.max_open_positions,
        )

        trade_id = (
            f"{strategy.strategy_id}_"
            f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        )

        if decision == OppositeDecision.NOOP_SAME_SIDE:
            self.ledger.append_event(
                strategy.strategy_id,
                {
                    "event": "ignored",
                    "reason": "same_side_open",
                    "trade_id": trade_id,
                    "side": "long" if alert.side == 1 else "short",
                    "opposite_policy": strategy.on_opposite_signal.value,
                    "signal": {"raw": alert.raw, "parsed": {"side": alert.side, "alert_id": alert.alert_id}},
                },
            )
            return {"status": "ignored_same_side", "strategy_id": strategy.strategy_id}

        if decision == OppositeDecision.BLOCK:
            self.ledger.append_event(
                strategy.strategy_id,
                {
                    "event": "blocked",
                    "trade_id": trade_id,
                    "side": "long" if alert.side == 1 else "short",
                    "opposite_policy": strategy.on_opposite_signal.value,
                    "signal": {"raw": alert.raw},
                },
            )
            return {
                "status": "blocked_open_position",
                "strategy_id": strategy.strategy_id,
                "http_status": 409,
            }

        if decision == OppositeDecision.IGNORE:
            self.ledger.append_event(
                strategy.strategy_id,
                {
                    "event": "ignored",
                    "reason": "policy_ignore",
                    "trade_id": trade_id,
                    "opposite_policy": strategy.on_opposite_signal.value,
                    "signal": {"raw": alert.raw},
                },
            )
            return {"status": "ignored_same_or_open", "strategy_id": strategy.strategy_id}

        # Cooldown for fresh enters (not flips)
        if decision == OppositeDecision.ENTER and strategy.cooldown_sec > 0:
            if (now - last) < strategy.cooldown_sec and last > 0:
                return {
                    "status": "cooldown",
                    "strategy_id": strategy.strategy_id,
                    "retry_after_sec": int(strategy.cooldown_sec - (now - last)),
                }

        if decision == OppositeDecision.CLOSE_AND_FLIP:
            flip_result = await self._close_open(strategy, open_ex, trade_id)
            if flip_result.get("status") == "error":
                return flip_result

        # Hot path: size from TV price when present (no market round-trip).
        # Only fetch mid when we must.
        mid = float(alert.tv_price) if alert.tv_price and alert.tv_price > 0 else 0.0
        if mid <= 0 and self.get_mid_price:
            try:
                mid = float(await self.get_mid_price(strategy=strategy))
            except Exception:
                log.exception("get_mid_price failed")
        if mid <= 0:
            return {"status": "error", "error": "unable to resolve mid price"}

        cfg = build_position_executor_config(strategy, side=alert.side, mid_price=mid)
        side_label = "long" if alert.side == 1 else "short"
        base_event = {
            "trade_id": trade_id,
            "side": side_label,
            "opposite_policy": strategy.on_opposite_signal.value,
            "barriers": {
                "take_profit": strategy.take_profit,
                "stop_loss": strategy.stop_loss,
                "trailing_stop": strategy.trailing_stop.to_dict(),
            },
            "sizing": {
                "margin_quote": strategy.margin_quote,
                "notional_quote": strategy.notional_quote,
                "amount": cfg["amount"],
                "leverage": strategy.leverage,
                "mid": mid,
            },
            "signal": {
                "raw": alert.raw,
                "parsed": {"side": alert.side, "alert_id": alert.alert_id},
            },
        }

        if strategy.dry_run or not self.create_executor:
            # Minimal sync audit line; HA/TT context is out-of-band.
            self.ledger.append_event(
                strategy.strategy_id,
                {**base_event, "event": "entry", "status": "dry_run", "executor_id": None},
            )
            self._schedule_context_log(
                strategy,
                trade_id=trade_id,
                mid=mid,
                executor_id=None,
                entry_status="dry_run",
                base_event=base_event,
            )
            return {
                "status": "dry_run",
                "strategy_id": strategy.strategy_id,
                "trade_id": trade_id,
                "executor_config": cfg,
            }

        # Execute first — context logging must not delay the fill path.
        result = await self.create_executor(
            strategy=strategy,
            config=cfg,
            account_name=strategy.account_name,
        )
        if isinstance(result, dict) and result.get("status") == "error":
            self.ledger.append_event(
                strategy.strategy_id,
                {
                    "event": "entry_error",
                    "trade_id": trade_id,
                    "error": result.get("message"),
                    "signal": base_event["signal"],
                },
            )
            return {"status": "error", "error": result.get("message"), "trade_id": trade_id}

        executor_id = None
        if isinstance(result, dict):
            executor_id = result.get("executor_id") or result.get("id")

        self._last_entry_ts[strategy.strategy_id] = time.time()
        # Tiny sync breadcrumb so we never lose the executor_id if the process dies.
        self.ledger.append_event(
            strategy.strategy_id,
            {
                **base_event,
                "event": "entry",
                "executor_id": executor_id,
                "context_pending": True,
            },
        )
        self._schedule_context_log(
            strategy,
            trade_id=trade_id,
            mid=mid,
            executor_id=executor_id,
            entry_status="entered",
            base_event=base_event,
        )
        return {
            "status": "entered",
            "strategy_id": strategy.strategy_id,
            "trade_id": trade_id,
            "executor_id": executor_id,
            "side": alert.side,
        }

    def _schedule_context_log(
        self,
        strategy: WebhookStrategy,
        *,
        trade_id: str,
        mid: float,
        executor_id: str | None,
        entry_status: str,
        base_event: dict[str, Any],
    ) -> None:
        """Fire-and-forget HA/TT context capture + enriched ledger line."""

        async def _run() -> None:
            context: dict[str, Any] = {"mid": mid}
            if self.capture_context:
                try:
                    maybe = self.capture_context(strategy, mid=mid)
                    context = await maybe if asyncio.iscoroutine(maybe) else maybe
                except Exception:
                    log.exception("async capture_context failed for %s", trade_id)
                    context = {"mid": mid}
            try:
                context_path = self.ledger.write_context(
                    strategy.strategy_id, trade_id, "entry", context
                )
                self.ledger.append_event(
                    strategy.strategy_id,
                    {
                        **base_event,
                        "event": "entry_context",
                        "status": entry_status,
                        "executor_id": executor_id,
                        "context_path": str(context_path),
                    },
                )
            except Exception:
                log.exception("async context ledger write failed for %s", trade_id)

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_run(), name=f"webhook-context-{trade_id}")
        except RuntimeError:
            # No running loop (sync tests) — run inline.
            asyncio.run(_run())

    async def _close_open(
        self,
        strategy: WebhookStrategy,
        open_ex: list[dict[str, Any]],
        trade_id: str,
    ) -> dict[str, Any]:
        if strategy.dry_run or not self.stop_executor:
            self.ledger.append_event(
                strategy.strategy_id,
                {
                    "event": "flip_close",
                    "status": "dry_run",
                    "trade_id": trade_id,
                    "closed_ids": [_executor_id(ex) for ex in open_ex],
                },
            )
            return {"status": "ok"}

        closed_ids = []
        for ex in open_ex:
            eid = _executor_id(ex)
            if not eid:
                continue
            try:
                await self.stop_executor(strategy=strategy, executor_id=eid, keep_position=False)
                closed_ids.append(eid)
            except Exception as e:
                log.exception("stop_executor failed for %s", eid)
                return {"status": "error", "error": f"failed to stop {eid}: {e}"}

        self.ledger.append_event(
            strategy.strategy_id,
            {"event": "flip_close", "trade_id": trade_id, "closed_ids": closed_ids},
        )

        # Wait until flat
        deadline = time.time() + self.flip_timeout_sec
        while time.time() < deadline:
            if not self.list_open_executors:
                break
            remaining = [
                ex
                for ex in await self.list_open_executors(strategy=strategy)
                if _is_active(ex)
            ]
            if not remaining:
                return {"status": "ok"}
            await asyncio.sleep(self.flip_poll_sec)

        return {
            "status": "error",
            "error": "flip timeout: open position still present; not opening new side",
            "trade_id": trade_id,
        }
