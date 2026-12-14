"""Executor reconciler: binding sync + exchange-aware orphan stops."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Any, Awaitable, Callable

from condor.webhook.adapter import HummingbotExecutionAdapter, NormalizedExecutor
from condor.webhook.config import WebhookSettings, load_webhook_settings
from condor.webhook.ledger import TradeLedger
from condor.webhook.orphan_policy import net_amount_for_pair, plan_orphan_stops
from condor.webhook.repository import WebhookRepository

log = logging.getLogger(__name__)

_TERMINATED = frozenset({"terminated", "completed", "failed", "stopped", "closed"})

ListStrategiesFn = Callable[[], list[dict[str, Any]]]
FetchPositionsFn = Callable[[str], Awaitable[list[dict[str, Any]]]]


class ExecutorReconciler:
    """Rebuild/refresh executor bindings; stop orphans vs exchange net when configured."""

    def __init__(
        self,
        *,
        repo: WebhookRepository,
        adapter: HummingbotExecutionAdapter,
        settings: WebhookSettings | None = None,
        list_strategies: ListStrategiesFn | None = None,
        fetch_positions: FetchPositionsFn | None = None,
        ledger: TradeLedger | None = None,
        orphan_stop_enabled: bool = True,
    ) -> None:
        self.repo = repo
        self.adapter = adapter
        self.settings = settings or load_webhook_settings()
        self._list_strategies = list_strategies or (lambda: [])
        self._fetch_positions = fetch_positions
        self._ledger = ledger or TradeLedger()
        self._orphan_stop_enabled = orphan_stop_enabled
        self._reconcile_complete = False
        self._last_poll_at = 0.0
        self._last_full_at = 0.0
        # Consecutive hl_flat sightings per (server, connector, pair): (count, first_mono)
        self._hl_flat_streaks: dict[tuple[str, str, str], tuple[int, float]] = {}

    async def _probe_binding(
        self, server: str, executor_id: str
    ) -> tuple[str, NormalizedExecutor | None]:
        """Classify a binding missing from a controller-filtered list.

        Returns ``alive`` / ``terminated`` / ``gone`` / ``error``.
        """
        try:
            detail = await self.adapter.get_executor(server, executor_id)
        except Exception as exc:
            log.warning(
                "binding probe failed server=%s eid=%s: %s",
                server,
                executor_id[:12],
                str(exc)[:200],
            )
            return "error", None
        if detail is None:
            return "gone", None
        if str(detail.status or "").lower() in _TERMINATED:
            return "terminated", detail
        return "alive", detail

    @property
    def consumption_allowed(self) -> bool:
        """True only after a successful startup reconcile (and runtime flag)."""
        if not self._reconcile_complete:
            return False
        return self.repo.get_runtime("reconcile_complete") == "1"

    def _mark_startup_failed(self) -> None:
        self._reconcile_complete = False
        self.repo.set_runtime("reconcile_complete", "0")

    async def startup_reconcile(self) -> None:
        """Authoritative full reconcile; set reconcile_complete on success only."""
        try:
            await self._full_reconcile(raise_on_fetch_error=True)
        except Exception:
            self._mark_startup_failed()
            raise
        self.repo.set_runtime("reconcile_complete", "1")
        self._reconcile_complete = True
        now = time.monotonic()
        self._last_poll_at = now
        self._last_full_at = now
        log.info("webhook startup reconcile complete")

    async def tick(self) -> None:
        """Periodic poll (~4s) with slower full reconcile (~60s)."""
        if not self.consumption_allowed:
            try:
                await self.startup_reconcile()
            except Exception:
                log.warning(
                    "webhook startup reconcile retry failed — consumption still gated",
                    exc_info=True,
                )
            return

        now = time.monotonic()
        poll_sec = float(self.settings.reconcile_poll_sec)
        full_sec = float(self.settings.full_reconcile_sec)

        do_full = (now - self._last_full_at) >= full_sec
        do_poll = (now - self._last_poll_at) >= poll_sec

        if not do_full and not do_poll:
            return

        if do_full:
            await self._full_reconcile(raise_on_fetch_error=False)
            self._last_full_at = now
            self._last_poll_at = now
            return

        await self._poll_active_bindings()
        self._last_poll_at = now

    async def _full_reconcile(self, *, raise_on_fetch_error: bool) -> None:
        strategies = list(self._list_strategies() or [])
        by_server: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in strategies:
            server = str(s.get("server") or "")
            if server:
                by_server[server].append(s)

        fetched: dict[tuple[str, str], list[NormalizedExecutor]] = {}
        fetch_errors: list[BaseException] = []

        for server, server_strategies in by_server.items():
            controllers = {str(s.get("controller_id") or "") for s in server_strategies}
            controllers.discard("")
            for controller_id in controllers:
                try:
                    items = await self.adapter.list_executors(server, controller_id)
                    fetched[(server, controller_id)] = list(items)
                except Exception as exc:
                    log.warning(
                        "reconcile fetch failed server=%s controller=%s: %s",
                        server,
                        controller_id,
                        str(exc)[:200],
                    )
                    fetch_errors.append(exc)
                    continue

        if raise_on_fetch_error and fetch_errors:
            raise fetch_errors[0]

        controller_to_strategy: dict[tuple[str, str], dict[str, Any]] = {}
        for s in strategies:
            key = (str(s.get("server") or ""), str(s.get("controller_id") or ""))
            if key[0] and key[1]:
                controller_to_strategy[key] = s

        for (server, controller_id), executors in fetched.items():
            strat = controller_to_strategy.get((server, controller_id))
            if strat is None:
                continue
            await self._apply_executors(strategy=strat, executors=executors)
            if self._orphan_stop_enabled and self._fetch_positions is not None:
                await self._stop_orphans(
                    strategy=strat, server=server, executors=executors
                )

    async def _stop_orphans(
        self,
        *,
        strategy: dict[str, Any],
        server: str,
        executors: list[NormalizedExecutor],
    ) -> None:
        if not bool(strategy.get("enabled", True)):
            # Still clean zombies for disabled strategies — they should not hold Active.
            pass

        connector = str(strategy.get("connector_name") or "")
        pair = str(strategy.get("trading_pair") or "")
        if not connector or not pair:
            return

        streak_key = (server, connector, pair)
        try:
            positions = await self._fetch_positions(server)
        except Exception as exc:
            self._hl_flat_streaks.pop(streak_key, None)
            log.warning(
                "orphan position fetch failed server=%s strategy=%s: %s",
                server,
                strategy.get("strategy_id"),
                str(exc)[:200],
            )
            return  # fail-closed: skip mass stop

        net = net_amount_for_pair(
            positions, connector_name=connector, trading_pair=pair
        )
        if net is None:
            self._hl_flat_streaks.pop(streak_key, None)
            log.warning(
                "orphan net ambiguous server=%s pair=%s — skip",
                server,
                pair,
            )
            return

        if abs(float(net)) >= 1e-8:
            # Confirmed open position on exchange resets any prior flat streak.
            self._hl_flat_streaks.pop(streak_key, None)

        active = [
            {
                "executor_id": ex.executor_id,
                "side": ex.side,
                "created_at": ex.created_at,
            }
            for ex in executors
            if str(ex.status or "").lower() not in _TERMINATED
        ]
        listed_ids = {str(ex.executor_id) for ex in executors}
        strategy_id = str(strategy.get("strategy_id") or "")
        extra_bindings = (
            self.repo.list_open_bindings(strategy_id=strategy_id) if strategy_id else []
        )
        for b in extra_bindings:
            eid = str(b.get("executor_id") or "")
            if not eid or eid in listed_ids:
                continue
            state, detail = await self._probe_binding(server, eid)
            if state != "alive" or detail is None:
                continue
            listed_ids.add(eid)
            active.append(
                {
                    "executor_id": detail.executor_id,
                    "side": detail.side,
                    "created_at": detail.created_at,
                }
            )
        max_open = int(strategy.get("max_open_positions") or 1)
        plan = plan_orphan_stops(
            active, hl_net_amount=net, max_open_positions=max_open
        )
        if not plan:
            if not active or abs(float(net)) >= 1e-8:
                self._hl_flat_streaks.pop(streak_key, None)
            return

        hl_flat_stops = [s for s in plan if s.reason == "hl_flat"]
        other_stops = [s for s in plan if s.reason != "hl_flat"]
        if hl_flat_stops:
            now_mono = time.monotonic()
            prev_count, first_seen = self._hl_flat_streaks.get(
                streak_key, (0, now_mono)
            )
            count = prev_count + 1
            self._hl_flat_streaks[streak_key] = (count, first_seen)
            req_polls = max(1, int(self.settings.orphan_hl_flat_confirm_polls))
            req_sec = max(0.0, float(self.settings.orphan_hl_flat_confirm_sec))
            elapsed = now_mono - first_seen
            if count < req_polls or elapsed < req_sec:
                log.warning(
                    "deferring hl_flat orphan stop strategy=%s pair=%s streak=%d/%d elapsed=%.1fs/%.1fs",
                    strategy_id,
                    pair,
                    count,
                    req_polls,
                    elapsed,
                    req_sec,
                )
                plan = other_stops
                if not plan:
                    return
            else:
                self._hl_flat_streaks.pop(streak_key, None)
        else:
            self._hl_flat_streaks.pop(streak_key, None)

        strategy_id = str(strategy.get("strategy_id") or "")
        for stop in plan:
            try:
                keep_position = stop.reason in {"hl_flat", "stuck_hedge"}
                result = await self.adapter.stop_executor(
                    server, stop.executor_id, keep_position=keep_position
                )
            except Exception as exc:
                log.warning(
                    "orphan stop failed eid=%s: %s", stop.executor_id, str(exc)[:200]
                )
                continue
            status = getattr(result, "status", None) or (
                result.get("status") if isinstance(result, dict) else None
            )
            if str(status or "").lower() not in {"ok", "none", ""}:
                # StopResult status "ok" expected; tolerate missing.
                if str(status).lower() == "error" or (
                    isinstance(result, dict) and result.get("status") == "error"
                ):
                    log.warning(
                        "orphan stop error eid=%s status=%s", stop.executor_id, status
                    )
                    continue
            if strategy_id:
                try:
                    self._ledger.append_event(
                        strategy_id,
                        {
                            "event": "orphan_stop",
                            "executor_id": stop.executor_id,
                            "reason": stop.reason,
                            "hl_net_amount": net,
                        },
                    )
                except Exception:
                    log.exception("orphan_stop ledger write failed")
            # Binding exit — reconciler will also see TERMINATED next tick.
            try:
                self.repo.record_exit(
                    executor_id=stop.executor_id,
                    close_type=f"orphan_{stop.reason}",
                    pnl=None,
                )
            except Exception:
                pass
            log.info(
                "orphan_stop strategy=%s eid=%s reason=%s",
                strategy_id,
                stop.executor_id[:12],
                stop.reason,
            )

    async def _poll_active_bindings(self) -> None:
        """Refresh status for currently open bindings without inventing exits on errors."""
        open_bindings = self.repo.list_open_bindings()
        if not open_bindings:
            return

        strategies = list(self._list_strategies() or [])
        by_sid = {str(s.get("strategy_id")): s for s in strategies}

        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for b in open_bindings:
            sid = str(b.get("strategy_id") or "")
            strat = by_sid.get(sid)
            if not strat:
                continue
            server = str(strat.get("server") or "")
            controller_id = str(strat.get("controller_id") or "")
            if server and controller_id:
                groups[(server, controller_id)].append(b)

        for (server, controller_id), bindings in groups.items():
            try:
                executors = await self.adapter.list_executors(server, controller_id)
            except Exception as exc:
                log.warning(
                    "active poll fetch failed server=%s controller=%s: %s",
                    server,
                    controller_id,
                    str(exc)[:200],
                )
                continue
            by_id = {e.executor_id: e for e in executors}
            for b in bindings:
                eid = str(b["executor_id"])
                ex = by_id.get(eid)
                if ex is None:
                    state, detail = await self._probe_binding(server, eid)
                    if state == "error":
                        continue
                    if state == "gone":
                        self.repo.record_exit(
                            executor_id=eid,
                            close_type="vanished",
                            pnl=None,
                        )
                        continue
                    if state == "terminated" and detail is not None:
                        self.repo.record_exit(
                            executor_id=eid,
                            close_type=detail.close_type,
                            pnl=detail.pnl,
                        )
                        continue
                    ex = detail
                if ex is None:
                    continue
                if ex.status in _TERMINATED:
                    self.repo.record_exit(
                        executor_id=eid,
                        close_type=ex.close_type,
                        pnl=ex.pnl,
                    )

    async def _apply_executors(
        self,
        *,
        strategy: dict[str, Any],
        executors: list[NormalizedExecutor],
    ) -> None:
        strategy_id = str(strategy.get("strategy_id") or "")
        if not strategy_id:
            return

        open_ids: set[str] = set()
        for ex in executors:
            if ex.status in _TERMINATED:
                binding = self.repo.get_binding_by_executor(ex.executor_id)
                if binding is not None:
                    self.repo.record_exit(
                        executor_id=ex.executor_id,
                        close_type=ex.close_type,
                        pnl=ex.pnl,
                    )
                continue

            open_ids.add(ex.executor_id)
            existing = self.repo.get_binding_by_executor(ex.executor_id)
            if existing is None:
                self.repo.bind_executor(
                    request_id="",
                    strategy_id=strategy_id,
                    executor_id=ex.executor_id,
                    trade_id="",
                    side=int(ex.side) if ex.side is not None else 0,
                )

        server = str(strategy.get("server") or "")
        for b in self.repo.list_open_bindings(strategy_id=strategy_id):
            eid = str(b["executor_id"])
            if eid in open_ids:
                continue
            seen = {e.executor_id for e in executors}
            if eid in seen:
                continue
            if not server:
                continue
            state, detail = await self._probe_binding(server, eid)
            if state == "error":
                continue
            if state == "alive" and detail is not None:
                open_ids.add(eid)
                continue
            if state == "terminated" and detail is not None:
                self.repo.record_exit(
                    executor_id=eid,
                    close_type=detail.close_type,
                    pnl=detail.pnl,
                )
                continue
            self.repo.record_exit(
                executor_id=eid,
                close_type="vanished",
                pnl=None,
            )
