"""Supervised leased worker for durable webhook execution."""

from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from condor.webhook.adapter import CreateResult, HummingbotExecutionAdapter, NormalizedExecutor
from condor.webhook.close_reasons import SIGNAL_FLIP, record_close_reasons
from condor.webhook.config import WebhookSettings, load_webhook_settings
from condor.webhook.executor_config import build_position_executor_config
from condor.webhook.flip_flat import wait_until_exchange_flat
from condor.webhook.models import FlipMode, OppositeSignalPolicy, TrailingStop, WebhookStrategy
from condor.webhook.open_set import open_ids_from_bindings
from condor.webhook.opposite import OppositeDecision, decide_opposite_signal
from condor.webhook.parse import ParseError, parse_tradingview_alert
from condor.webhook.reconciler import ExecutorReconciler
from condor.webhook.repository import WebhookRepository
from condor.webhook.submission import (
    is_stale_price,
    match_ambiguous_create,
    should_resubmit_after_grace,
    validate_trading_rules,
)

log = logging.getLogger(__name__)

GetMidFn = Callable[..., Awaitable[float]]
NotifyFn = Callable[[str, dict[str, Any]], Awaitable[None] | None]
FetchPositionsByServerFn = Callable[[str], Awaitable[list[dict[str, Any]]]]


def _strategy_from_snapshot(snap: dict[str, Any]) -> WebhookStrategy:
    ts = snap.get("trailing_stop") or {}
    policy_raw = snap.get("on_opposite_signal") or "close_and_flip"
    try:
        policy = OppositeSignalPolicy(policy_raw)
    except Exception:
        policy = OppositeSignalPolicy.CLOSE_AND_FLIP
    flip_raw = snap.get("flip_mode") or "sequential"
    try:
        flip_mode = FlipMode(flip_raw)
    except Exception:
        flip_mode = FlipMode.SEQUENTIAL
    return WebhookStrategy(
        strategy_id=str(snap["strategy_id"]),
        name=str(snap.get("name") or snap["strategy_id"]),
        server=str(snap.get("server") or "local"),
        connector_name=str(snap.get("connector_name") or ""),
        trading_pair=str(snap.get("trading_pair") or ""),
        leverage=int(snap.get("leverage") or 1),
        margin_quote=float(snap.get("margin_quote") or 0),
        take_profit=float(snap.get("take_profit") or 0),
        stop_loss=float(snap.get("stop_loss") or 0),
        trailing_stop=TrailingStop(
            activation_price=float(ts.get("activation_price") or 0.01),
            trailing_delta=float(ts.get("trailing_delta") or 0.005),
        ),
        controller_id=str(snap.get("controller_id") or f"tv_webhook_{snap['strategy_id']}"),
        time_limit_sec=snap.get("time_limit_sec"),
        on_opposite_signal=policy,
        flip_mode=flip_mode,
        max_open_positions=int(snap.get("max_open_positions") or 1),
        cooldown_sec=int(snap.get("cooldown_sec") or 0),
        chart_interval=str(snap.get("chart_interval") or ""),
        enabled=bool(snap.get("enabled", True)),
        dry_run=bool(snap.get("dry_run", False)),
        account_name=str(snap.get("account_name") or "master_account"),
    )


def _normalize_symbol(symbol: str) -> str:
    return "".join(ch for ch in symbol.upper() if ch.isalnum())


def _pair_matches_symbol(trading_pair: str, symbol: str) -> bool:
    if not symbol:
        return True  # TV often omits symbol; strategy pair wins
    return _normalize_symbol(trading_pair) == _normalize_symbol(symbol) or _normalize_symbol(
        trading_pair.replace("-", "")
    ) == _normalize_symbol(symbol)


def _is_active_executor(ex: NormalizedExecutor) -> bool:
    return str(ex.status or "").lower() not in {
        "terminated",
        "completed",
        "failed",
        "stopped",
        "closed",
    }


class WebhookWorker:
    def __init__(
        self,
        *,
        repo: WebhookRepository,
        adapter: HummingbotExecutionAdapter,
        reconciler: ExecutorReconciler | Any,
        settings: WebhookSettings | None = None,
        get_mid: GetMidFn | None = None,
        notify: NotifyFn | None = None,
        worker_id: str | None = None,
        trading_rules: dict[str, Any] | None = None,
        trades_root: Path | None = None,
        fetch_positions: FetchPositionsByServerFn | None = None,
        flip_timeout_sec: float = 30.0,
        flip_poll_sec: float = 0.5,
    ) -> None:
        self.repo = repo
        self.adapter = adapter
        self.reconciler = reconciler
        self.settings = settings or load_webhook_settings()
        self.get_mid = get_mid
        self.notify = notify
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.trading_rules = trading_rules or {}
        self.trades_root = trades_root
        self.fetch_positions = fetch_positions
        self.flip_timeout_sec = float(flip_timeout_sec)
        self.flip_poll_sec = float(flip_poll_sec)
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._strategy_locks: dict[str, asyncio.Lock] = {}
        self._context_tasks: set[asyncio.Task] = set()

    @property
    def wake_event(self) -> asyncio.Event:
        return self._wake

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._loop(), name="webhook-worker")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._context_tasks:
            await asyncio.gather(*self._context_tasks, return_exceptions=True)
            self._context_tasks.clear()

    async def _loop(self) -> None:
        poll = max(0.01, self.settings.worker_poll_ms / 1000.0)
        while not self._stopping:
            try:
                await self.process_once()
            except Exception:
                log.exception("webhook worker tick failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=poll)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def process_once(self) -> int:
        """Claim and process up to one alert (or zero if gated). Returns count processed."""
        self.repo.set_runtime("worker_heartbeat", str(time.time()))
        if not getattr(self.reconciler, "consumption_allowed", False):
            return 0
        alert = self.repo.claim_next(
            worker_id=self.worker_id,
            lease_ttl_sec=self.settings.lease_ttl_sec,
            now=time.time(),
        )
        if alert is None:
            return 0
        lock = self._strategy_locks.setdefault(alert["strategy_id"], asyncio.Lock())
        async with lock:
            await self._process_alert(alert)
        return 1

    async def _process_alert(self, alert: dict[str, Any]) -> None:
        request_id = alert["request_id"]
        strategy = _strategy_from_snapshot(alert.get("strategy_snapshot") or {})
        payload = alert.get("payload") or {}
        mode = self.settings.effective_mode_for_strategy(None)

        # Stale alert TTL: reject expired alerts before circuit-wait or execution
        # so queued alerts from downtime never fire hours/weeks later.
        stale_reason = self._stale_alert_reason(
            payload, received_at=alert.get("received_at")
        )
        if stale_reason:
            log.warning(
                "rejecting stale alert request_id=%s strategy=%s reason=%s",
                request_id,
                strategy.strategy_id,
                stale_reason,
            )
            self.repo.mark_rejected(request_id, error=f"stale_alert:{stale_reason}")
            return

        # Circuit breaker
        if self._circuit_open(strategy.strategy_id):
            self.repo.mark_retry_wait(
                request_id,
                next_attempt_at=time.time() + 30,
                error="circuit_open",
            )
            return

        try:
            parsed = parse_tradingview_alert(payload)
        except ParseError as e:
            self.repo.mark_rejected(request_id, error=str(e))
            return

        if not _pair_matches_symbol(strategy.trading_pair, parsed.symbol):
            self.repo.mark_rejected(
                request_id,
                error=f"symbol_mismatch:{parsed.symbol}!={strategy.trading_pair}",
            )
            return

        # Fail-closed open executor lookup (HB Active ∪ Condor bindings)
        try:
            listed = await self.adapter.list_executors(
                strategy.server, strategy.controller_id
            )
            by_id = {ex.executor_id: ex for ex in listed if _is_active_executor(ex)}
            memory_ids = open_ids_from_bindings(
                self.repo.list_open_bindings(strategy_id=strategy.strategy_id)
            )
            for eid in memory_ids:
                if eid in by_id:
                    continue
                detail = await self.adapter.get_executor(strategy.server, eid)
                if detail is None:
                    # Successful probe: gone → clear binding, do not block
                    self.repo.record_exit(executor_id=eid, close_type="vanished", pnl=None)
                    continue
                if _is_active_executor(detail):
                    by_id[eid] = detail
            open_ex = list(by_id.values())
        except Exception as exc:
            log.warning("list_executors failed request_id=%s: %s", request_id, exc)
            self._record_dep_failure(strategy.strategy_id)
            self._schedule_retry(request_id, alert, error=f"list_open_failed:{exc}")
            return

        open_sides = [int(ex.side) for ex in open_ex if ex.side is not None]

        decision = decide_opposite_signal(
            incoming_side=parsed.side,
            open_sides=open_sides,
            policy=strategy.on_opposite_signal,
            max_open_positions=strategy.max_open_positions,
        )

        if decision == OppositeDecision.NOOP_SAME_SIDE:
            self.repo.mark_rejected(request_id, error="ignored_same_side")
            return
        if decision == OppositeDecision.BLOCK:
            self.repo.mark_rejected(request_id, error="blocked_open_position")
            return
        if decision == OppositeDecision.IGNORE:
            self.repo.mark_rejected(request_id, error="ignored_policy")
            return

        # Durable cooldown — ENTER and flips (one bar between reverses).
        if decision in (OppositeDecision.ENTER, OppositeDecision.CLOSE_AND_FLIP) and strategy.cooldown_sec > 0:
            last_raw = self.repo.get_runtime(f"cooldown:{strategy.strategy_id}")
            last = float(last_raw) if last_raw else 0.0
            now = time.time()
            if last > 0 and (now - last) < strategy.cooldown_sec:
                self.repo.mark_retry_wait(
                    request_id,
                    next_attempt_at=last + strategy.cooldown_sec,
                    error="cooldown",
                )
                return

        closed_ids: list[str] = []
        if decision == OppositeDecision.CLOSE_AND_FLIP and open_ex:
            if mode == "shadow":
                # Lifecycle only — do not stop
                pass
            else:
                opposite = [ex for ex in open_ex if ex.side != parsed.side]
                same_side = [ex for ex in open_ex if ex.side == parsed.side]
                # sequential: reduce-only close on HL; hl_native: kill manager only.
                keep_position = strategy.flip_mode == FlipMode.HL_NATIVE
                for ex in opposite:
                    stop = await self.adapter.stop_executor(
                        strategy.server,
                        ex.executor_id,
                        keep_position=keep_position,
                    )
                    if stop.status != "ok":
                        self._schedule_retry(
                            request_id, alert, error=f"stop_failed:{stop.error}"
                        )
                        return
                    closed_ids.append(ex.executor_id)
                record_close_reasons(closed_ids, SIGNAL_FLIP, root=self.trades_root)
                # Already on the incoming side — unstick hedge, do not open another.
                if len(same_side) >= strategy.max_open_positions:
                    self.repo.mark_rejected(request_id, error="unstuck_same_side")
                    return
                if strategy.flip_mode == FlipMode.SEQUENTIAL and closed_ids:
                    flat = await self._wait_until_flat(
                        strategy,
                        timeout_sec=self.flip_timeout_sec,
                        poll_sec=self.flip_poll_sec,
                    )
                    if not flat:
                        self._schedule_retry(
                            request_id, alert, error="hl_not_flat"
                        )
                        return
                # hl_native: new OPEN is the flatten/reverse on one-way HL.

        mid = float(parsed.tv_price) if parsed.tv_price and parsed.tv_price > 0 else 0.0
        if mid <= 0 and self.get_mid:
            try:
                mid = float(await self.get_mid(strategy=strategy))
            except Exception as exc:
                self._schedule_retry(request_id, alert, error=f"mid_failed:{exc}")
                return
        if mid <= 0:
            self.repo.mark_rejected(request_id, error="unable_to_resolve_mid")
            return

        if parsed.tv_price and parsed.tv_price > 0:
            if is_stale_price(parsed.tv_price, mid, self.settings.stale_price_pct):
                # Use live mid for sizing but log; reject only if configured aggressively
                mid = float(await self.get_mid(strategy=strategy)) if self.get_mid else mid

        cfg = build_position_executor_config(strategy, side=parsed.side, mid_price=mid)
        cfg.pop("barrier_conversion", None)  # Condor audit only — not an HB field
        try:
            validate_trading_rules(cfg["amount"], mid, self.trading_rules)
        except ValueError as e:
            self.repo.mark_rejected(request_id, error=f"trading_rules:{e}")
            return

        trade_id = (
            f"{strategy.strategy_id}_"
            f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        )

        if strategy.dry_run or mode == "shadow":
            # Shadow/dry-run: mark executed without side effects
            attempt_id = self.repo.create_attempt(
                request_id=request_id,
                strategy_id=strategy.strategy_id,
                controller_id=strategy.controller_id,
                trading_pair=strategy.trading_pair,
                side=parsed.side,
                amount=float(cfg["amount"]),
            )
            self.repo.mark_submitted(request_id, attempt_id=attempt_id)
            self.repo.update_attempt(attempt_id, status="shadow" if mode == "shadow" else "dry_run")
            self.repo.mark_executed(request_id)
            self.repo.set_runtime(f"cooldown:{strategy.strategy_id}", str(time.time()))
            self._clear_dep_failures(strategy.strategy_id)
            return

        attempt_id = self.repo.create_attempt(
            request_id=request_id,
            strategy_id=strategy.strategy_id,
            controller_id=strategy.controller_id,
            trading_pair=strategy.trading_pair,
            side=parsed.side,
            amount=float(cfg["amount"]),
        )
        started_at = time.time()
        result = await self.adapter.create_executor(
            strategy.server, strategy.account_name, cfg
        )
        await self._handle_create_result(
            alert=alert,
            strategy=strategy,
            parsed_side=parsed.side,
            cfg=cfg,
            trade_id=trade_id,
            attempt_id=attempt_id,
            result=result,
            started_at=started_at,
            leftover_ids=closed_ids,
        )

    async def _handle_create_result(
        self,
        *,
        alert: dict[str, Any],
        strategy: WebhookStrategy,
        parsed_side: int,
        cfg: dict[str, Any],
        trade_id: str,
        attempt_id: str,
        result: CreateResult,
        started_at: float,
        resubmit_allowed: bool = True,
        leftover_ids: list[str] | None = None,
    ) -> None:
        request_id = alert["request_id"]
        if result.status == "ok" and result.executor_id:
            self.repo.mark_submitted(request_id, attempt_id=attempt_id)
            self.repo.update_attempt(attempt_id, status="ok")
            self.repo.bind_executor(
                request_id=request_id,
                strategy_id=strategy.strategy_id,
                executor_id=result.executor_id,
                trade_id=trade_id,
                side=parsed_side,
            )
            self.repo.mark_executed(request_id)
            self.repo.set_runtime(f"cooldown:{strategy.strategy_id}", str(time.time()))
            self._clear_dep_failures(strategy.strategy_id)
            for eid in leftover_ids or []:
                if eid == result.executor_id:
                    continue
                try:
                    # After sequential flat (or hl_native hold), kill leftover managers
                    # without placing another reduce-only close on the one-way slot.
                    await self.adapter.stop_executor(
                        strategy.server, eid, keep_position=True
                    )
                except Exception:
                    log.warning("flip reap stop failed eid=%s", eid[:12])
            return

        if result.status == "permanent":
            self.repo.update_attempt(attempt_id, status="permanent", error=result.error)
            self.repo.mark_rejected(request_id, error=result.error or "permanent_create_error")
            return

        if result.status == "transient":
            self.repo.update_attempt(attempt_id, status="transient", error=result.error)
            self._record_dep_failure(strategy.strategy_id)
            self._schedule_retry(request_id, alert, error=result.error or "transient")
            return

        # Ambiguous — never blind resubmit
        self.repo.update_attempt(attempt_id, status="ambiguous", error=result.error)
        self.repo.mark_reconcile_required(request_id, error=result.error or "ambiguous_create")
        try:
            recent = await self.adapter.list_executors(
                strategy.server, strategy.controller_id
            )
        except Exception as exc:
            await self._notify(
                "ambiguous_create",
                {"request_id": request_id, "strategy_id": strategy.strategy_id, "error": str(exc)},
            )
            return

        match = match_ambiguous_create(
            recent,
            pair=strategy.trading_pair,
            side=parsed_side,
            amount=float(cfg["amount"]),
            started_at=started_at,
            window_sec=self.settings.ambiguous_create_match_window_sec,
        )
        if match.outcome == "one" and match.executor:
            self.repo.bind_executor(
                request_id=request_id,
                strategy_id=strategy.strategy_id,
                executor_id=match.executor.executor_id,
                trade_id=trade_id,
                side=parsed_side,
            )
            self.repo.mark_executed(request_id)
            self.repo.set_runtime(f"cooldown:{strategy.strategy_id}", str(time.time()))
            return

        elapsed = time.time() - started_at
        if (
            resubmit_allowed
            and should_resubmit_after_grace(
                match, elapsed, self.settings.ambiguous_create_grace_sec
            )
        ):
            # One careful resubmission after grace with no match
            retry_result = await self.adapter.create_executor(
                strategy.server, strategy.account_name, cfg
            )
            await self._handle_create_result(
                alert=alert,
                strategy=strategy,
                parsed_side=parsed_side,
                cfg=cfg,
                trade_id=trade_id,
                attempt_id=attempt_id,
                result=retry_result,
                started_at=time.time(),
                resubmit_allowed=False,
                leftover_ids=leftover_ids,
            )
            return

        if match.outcome == "many":
            self.repo.mark_dead_letter(request_id, error="ambiguous_many_matches")
            self.repo.set_runtime(f"circuit:{strategy.strategy_id}", "paused")
            await self._notify(
                "ambiguous_many",
                {"request_id": request_id, "strategy_id": strategy.strategy_id},
            )
            return

        await self._notify(
            "ambiguous_create",
            {"request_id": request_id, "strategy_id": strategy.strategy_id},
        )

    def _schedule_retry(self, request_id: str, alert: dict[str, Any], *, error: str) -> None:
        retry_count = int(alert.get("retry_count") or 0)
        if retry_count >= self.settings.max_retries:
            self.repo.mark_dead_letter(request_id, error=error)
            return
        delay = self.settings.retry_base_sec * (2 ** retry_count)
        delay += random.uniform(0, self.settings.retry_jitter_sec)
        self.repo.mark_retry_wait(
            request_id,
            next_attempt_at=time.time() + delay,
            error=error,
        )

    def _record_dep_failure(self, strategy_id: str) -> None:
        key = f"dep_failures:{strategy_id}"
        raw = self.repo.get_runtime(key)
        try:
            data = {"count": 0, "window_start": time.time()}
            if raw:
                import json

                data = json.loads(raw)
        except Exception:
            data = {"count": 0, "window_start": time.time()}
        now = time.time()
        if now - float(data.get("window_start") or now) > self.settings.circuit_breaker_window_sec:
            data = {"count": 0, "window_start": now}
        data["count"] = int(data.get("count") or 0) + 1
        import json

        self.repo.set_runtime(key, json.dumps(data))
        if data["count"] >= self.settings.circuit_breaker_failures:
            self.repo.set_runtime(f"circuit:{strategy_id}", "paused")

    def _clear_dep_failures(self, strategy_id: str) -> None:
        self.repo.set_runtime(f"dep_failures:{strategy_id}", '{"count":0,"window_start":0}')
        if self.repo.get_runtime(f"circuit:{strategy_id}") == "paused":
            # Successful execution does not auto-clear pause — operator reset required
            # unless we just succeeded; plan says pause until reconcile or audited reset.
            pass

    def _circuit_open(self, strategy_id: str) -> bool:
        return self.repo.get_runtime(f"circuit:{strategy_id}") == "paused"

    async def _wait_until_flat(
        self,
        strategy: WebhookStrategy,
        *,
        timeout_sec: float | None = None,
        poll_sec: float = 0.5,
    ) -> bool:
        """Poll until Hyperliquid net is flat for this pair. False on timeout/fetch fail."""

        async def _fetch() -> list[dict[str, Any]]:
            if not self.fetch_positions:
                raise RuntimeError("fetch_positions not configured")
            return await self.fetch_positions(strategy.server)

        return await wait_until_exchange_flat(
            connector_name=strategy.connector_name,
            trading_pair=strategy.trading_pair,
            fetch_positions=_fetch if self.fetch_positions else None,
            timeout_sec=float(timeout_sec if timeout_sec is not None else self.flip_timeout_sec),
            poll_sec=poll_sec if poll_sec is not None else self.flip_poll_sec,
        )

    @staticmethod
    def _parse_alert_timestamp(raw: Any, *, iso_only: bool = False) -> float | None:
        if raw is None:
            return None
        if not iso_only:
            try:
                ts = float(raw)
                if ts > 1e12:
                    ts = ts / 1000.0
                return ts if ts >= 1e9 else None
            except (TypeError, ValueError):
                pass
        if isinstance(raw, str):
            text = raw.strip()
            if "T" not in text:
                return None
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                return None
            if dt.tzinfo is None:
                return None
            ts = dt.timestamp()
            return ts if ts >= 1e9 else None
        return None

    def _stale_alert_reason(
        self,
        payload: dict[str, Any],
        *,
        received_at: Any = None,
        now: float | None = None,
    ) -> str | None:
        max_age = int(self.settings.stale_alert_age_sec)
        if max_age <= 0:
            return None
        now_f = float(now if now is not None else time.time())

        recv_ts = self._parse_alert_timestamp(received_at)
        if recv_ts is not None and (now_f - recv_ts) > max_age:
            return f"queue_age={int(now_f - recv_ts)}s>{max_age}s"

        ts_raw = payload.get("timestamp") if payload.get("timestamp") is not None else payload.get("time")
        payload_ts = self._parse_alert_timestamp(ts_raw)
        if payload_ts is not None and (now_f - payload_ts) > max_age:
            return f"payload_age={int(now_f - payload_ts)}s>{max_age}s"

        alert_id_ts = self._parse_alert_timestamp(payload.get("alert_id"), iso_only=True)
        if alert_id_ts is not None and (now_f - alert_id_ts) > max_age:
            return f"alert_id_age={int(now_f - alert_id_ts)}s>{max_age}s"

        return None

    def _is_stale_alert(
        self, payload: dict[str, Any], *, received_at: Any = None
    ) -> bool:
        return self._stale_alert_reason(payload, received_at=received_at) is not None

    async def _notify(self, kind: str, payload: dict[str, Any]) -> None:
        if not self.notify:
            return
        try:
            result = self.notify(kind, payload)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            log.exception("webhook notify failed kind=%s", kind)


_worker_singleton: WebhookWorker | None = None


def get_webhook_worker() -> WebhookWorker | None:
    return _worker_singleton


def set_webhook_worker(worker: WebhookWorker | None) -> None:
    global _worker_singleton
    _worker_singleton = worker
