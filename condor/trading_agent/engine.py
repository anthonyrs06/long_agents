"""TickEngine -- main orchestrator for autonomous trading agents.

One TickEngine instance per running agent.  Each tick:
1. Pre-compute core data providers (active executors)
2. Read journal (learnings + summary + recent decisions)
3. Build prompt with strategy + data + risk state
4. Spawn a fresh ACP session, stream events, capture tool calls
5. Save full snapshot and update journal
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from condor.acp.client import (
    ACP_COMMANDS,
    ACPClient,
    Heartbeat,
    PromptDone,
    TextChunk,
    ToolCallEvent,
    ToolCallUpdate,
)
from condor.acp.cursor_agent_client import (
    CursorAgentClient,
    is_cursor_agent_key,
    is_cursor_provider_error,
    is_persistent_provider_key,
    reset_cursor_bridge,
    resolve_cursor_model,
)
from condor.acp.managed_agent_client import (
    ManagedAgentClient,
    is_managed_agent_key,
    resolve_managed_model,
)
from condor.acp.pydantic_ai_client import PydanticAIClient, is_pydantic_ai_model

from . import live_feed
from .core_routines import run_core_routines
from .journal import JournalManager, next_experiment_number, next_session_number
from .prompts import (
    build_cursor_system_prompt,
    build_managed_system_prompt,
    build_managed_tick_prompt,
    build_tick_enrichments,
    build_tick_prompt,
)
from .risk import RiskEngine, RiskLimits, auto_approve_with_risk_check
from .strategy import Strategy
from .providers import ProviderRegistry

log = logging.getLogger(__name__)

# Module-level registry of running engines
_engines: dict[str, "TickEngine"] = {}

# After this many consecutive tick timeouts, rotate the managed session
# (wedged hosted sessions otherwise dead-loop silently) and alert the user.
ROTATE_AFTER_CONSECUTIVE_TIMEOUTS = 3

# Cursor SDK bridge / remote-agent failures — rotate sooner than timeouts.
ROTATE_AFTER_CONSECUTIVE_CURSOR_ERRORS = 2

# Blocked-session circuit breaker: self-stop after this many consecutive
# risk-blocked ticks (session fable_ha_cursor_brain_2 burned 78 blocked ticks
# / 7 hours after a drawdown block). 12 ticks = 1 hour at the 300s cadence.
# Config key ``stop_after_blocked_ticks`` overrides; 0 disables.
DEFAULT_STOP_AFTER_BLOCKED_TICKS = 12

# While blocked, notify on the first tick and then only every Nth tick.
BLOCKED_NOTIFY_EVERY = 6

# Dark-feed watchdog: notify (never stop — FLAT-on-missing-data is the correct
# agent response) after this many consecutive ticks with dark/failed core data.
# fable_ha session 4 burned 98 silent ticks on a frozen 15m feed.
# Config key ``dark_feed_notify_after`` overrides; 0 disables.
DARK_FEED_NOTIFY_AFTER = 3
DARK_FEED_RENOTIFY_EVERY = 12  # 1 hour at the 300s cadence

# Substrings in core-data summaries that indicate missing/stale market data.
_DARK_FEED_PATTERNS = (
    "n/a (need ~",       # TT warm-up shortfall (capped feed)
    "— STALE:",          # frozen feed marker from target_trend routines
    "(core routine ",    # routine failed / not found / timed out
)

# Anthropic / Cursor billing errors — pause the loop instead of dead-looping 300s timeouts.
_BILLING_ERROR_MARKERS = (
    "credit balance is too low",
    "usage limit",
    "rate limit",
    "billing",
    "insufficient_quota",
    "payment required",
)


def is_billing_failure_response(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _BILLING_ERROR_MARKERS)


class _NullTracker:
    """Stub tracker for experiments (no journal)."""
    def get_total_exposure(self) -> float: return 0.0
    def get_open_executor_count(self) -> int: return 0
    def get_drawdown_pct(self, reference_quote: float = 0.0) -> float: return 0.0


def get_engine(agent_id: str) -> TickEngine | None:
    return _engines.get(agent_id)


def get_all_engines() -> dict[str, "TickEngine"]:
    return dict(_engines)


@dataclass
class TickEngine:
    strategy: Strategy
    config: dict[str, Any]
    chat_id: int
    user_id: int

    # Derived identity (set in __post_init__)
    agent_id: str = field(init=False)
    session_num: int = field(init=False)
    is_experiment: bool = field(default=False, init=False)

    # Components (created in __post_init__)
    journal: JournalManager = field(init=False)
    risk: RiskEngine = field(init=False)
    provider_registry: ProviderRegistry = field(init=False)
    session_dir: "Path | None" = field(default=None, init=False)

    # Runtime state
    _task: asyncio.Task | None = field(default=None, init=False, repr=False)
    _running: bool = field(default=False, init=False)
    _paused: bool = field(default=False, init=False)
    _last_tick_at: float = field(default=0.0, init=False)
    _last_error: str = field(default="", init=False)
    _last_skill_data: dict[str, Any] = field(default_factory=dict, init=False)
    _pending_directives: list[str] = field(default_factory=list, init=False)
    _cached_routines_section: str | None = field(default=None, init=False, repr=False)
    _consecutive_timeouts: int = field(default=0, init=False)
    _consecutive_cursor_errors: int = field(default=0, init=False)
    _consecutive_blocked_ticks: int = field(default=0, init=False)
    _consecutive_dark_ticks: int = field(default=0, init=False)
    _last_regime: str = field(default="", init=False)
    _conflict_streak: int = field(default=0, init=False)
    _prev_open_count: int = field(default=0, init=False)
    _last_tick_duration_sec: float = field(default=0.0, init=False)
    _min_sl_fraction: float = field(default=0.0, init=False)
    _startup_banner_sent: bool = field(default=False, init=False)
    _memory_bootstrap_sent: bool = field(default=False, init=False)

    def __post_init__(self):
        agent_dir = self.strategy.agent_dir
        mode = self.config.get("execution_mode", "loop")
        self.is_experiment = mode in ("dry_run", "run_once")

        if self.is_experiment:
            self.session_num = next_experiment_number(agent_dir)
            self.agent_id = f"{self.strategy.slug}_e{self.session_num}"
            # Experiments: flat folder, no session dir or journal
            self.session_dir = None
            self.journal = None
        else:
            self.session_num = next_session_number(agent_dir)
            self.agent_id = f"{self.strategy.slug}_{self.session_num}"
            self.session_dir = agent_dir / "sessions" / f"session_{self.session_num}"
            self.session_dir.mkdir(parents=True, exist_ok=True)

            # Save config per session
            from .config import save_full_config
            save_full_config(self.session_dir, self.config)

            self.journal = JournalManager(
                self.agent_id,
                strategy_name=self.strategy.name,
                strategy_description=self.strategy.description,
                session_dir=self.session_dir,
                agent_dir=agent_dir,
            )

        risk_dict = dict(self.config.get("risk_limits", {}) or {})
        # Sizing-aware default: when margin/leverage are configured and no
        # explicit position cap is set, cap at one full-size trade notional.
        margin = float(self.config.get("margin_quote", 0) or 0)
        if margin > 0 and "max_position_size_quote" not in risk_dict:
            leverage = max(int(self.config.get("leverage", 1) or 1), 1)
            risk_dict["max_position_size_quote"] = margin * leverage
        if margin > 0 and "drawdown_reference_quote" not in risk_dict:
            risk_dict["drawdown_reference_quote"] = margin
        risk_limits = RiskLimits.from_dict(risk_dict)
        self.risk = RiskEngine(risk_limits)
        self.provider_registry = ProviderRegistry()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self, bot=None) -> None:
        """Start the tick loop as an asyncio task."""
        if self._running:
            return

        if not self.is_experiment:
            # An intent armed in a previous session must not leak into this one
            # (tick numbering resets, so its TTL math would be wrong).
            from .armed_entry import clear_armed_entry

            if clear_armed_entry(self.strategy.agent_dir):
                log.info(
                    "TickEngine %s: cleared stale armed intent from a previous session",
                    self.agent_id,
                )

        agent_key = self.config.get("agent_key") or self.strategy.agent_key
        if not self.is_experiment and is_cursor_agent_key(agent_key):
            rotated = await CursorAgentClient.rotate_persisted_agent(
                self.strategy.agent_dir
            )
            if rotated:
                log.info(
                    "TickEngine %s: rotated Cursor agent %s for new session_%d",
                    self.agent_id,
                    rotated,
                    self.session_num,
                )
            await reset_cursor_bridge()

        self._running = True
        self._bot = bot
        self._task = asyncio.create_task(self._loop())
        _engines[self.agent_id] = self
        log.info("TickEngine %s started (freq=%ss)", self.agent_id, self.config.get("frequency_sec", 60))

    async def stop(self) -> None:
        """Stop gracefully."""
        if self.journal and not self.is_experiment:
            await self._notify(
                f"Agent {self.agent_id} stopped. Export key learnings from the journal "
                "into learnings.md and update /mnt/memory playbooks/mistakes."
            )
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self.journal:
            self.journal.close()
        _engines.pop(self.agent_id, None)
        log.info("TickEngine %s stopped", self.agent_id)

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def inject_directive(self, text: str) -> None:
        """Queue a user directive to be included in the next tick's prompt."""
        self._pending_directives.append(text)
        log.info("TickEngine %s: directive queued: %s", self.agent_id, text[:80])

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def status(self) -> str:
        if not self._running:
            return "stopped"
        if self._paused:
            return "paused"
        return "running"

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def _emit(self, event_type: str, **payload: Any) -> None:
        """Push an event to the live observability feed (never raises)."""
        try:
            live_feed.emit(self.strategy.slug, event_type, **payload)
        except Exception:
            log.debug("Live feed emit failed for %s", self.agent_id, exc_info=True)

    async def _loop(self) -> None:
        freq = self.config.get("frequency_sec", 60)
        mode = self.config.get("execution_mode", "loop")
        if not self._startup_banner_sent:
            await self._emit_startup_banner()
        while self._running:
            if not self._paused:
                try:
                    await self._tick()
                    self._last_error = ""
                    self._consecutive_cursor_errors = 0
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self._last_error = str(e)
                    log.exception("TickEngine %s tick error", self.agent_id)
                    self._emit("tick_error", error=str(e)[:500])
                    if self.journal:
                        self.journal.append_error(str(e))
                    await self._notify(f"Agent {self.agent_id} tick error: {e}")
                    await self._handle_cursor_error_streak(e)

                # Circuit breaker (or similar) stopped the session mid-tick
                if not self._running:
                    return

                # Single-tick modes: stop after first tick
                if mode in ("dry_run", "run_once"):
                    label = "Dry run" if mode == "dry_run" else "Run-once"
                    log.info("TickEngine %s: %s complete, self-stopping", self.agent_id, label)
                    await self._notify(f"Agent {self.agent_id}: {label} complete.")
                    self._running = False
                    _engines.pop(self.agent_id, None)
                    return

                # max_ticks limit (loop mode only)
                max_ticks = self.config.get("max_ticks", 0)
                if max_ticks > 0 and self.journal.tick_count >= max_ticks:
                    log.info("TickEngine %s: reached max_ticks=%d, self-stopping", self.agent_id, max_ticks)
                    await self._notify(
                        f"Agent {self.agent_id}: completed {max_ticks} ticks. "
                        "Export key learnings into learnings.md and /mnt/memory."
                    )
                    self._running = False
                    self.journal.close()
                    _engines.pop(self.agent_id, None)
                    return

            self._emit("tick_waiting", next_tick_at=time.time() + freq, frequency_sec=freq)
            try:
                await asyncio.sleep(freq)
            except asyncio.CancelledError:
                break

    async def _tick(self) -> None:
        self._last_tick_at = time.time()
        mode = self.config.get("execution_mode", "loop")

        tick_num_hint = self.journal.tick_count + 1 if self.journal else 1
        self._emit(
            "tick_start",
            tick=tick_num_hint,
            mode=mode,
            agent_id=self.agent_id,
            agent_key=self.config.get("agent_key") or self.strategy.agent_key,
        )

        # 1. Get API client
        client = await self._get_client()
        if not client:
            if self.journal:
                self.journal.append_error("No API client available")
            return

        # 2. Run core data providers (executors only -- agent uses MCP for market data)
        skill_results = await self.provider_registry.run_core_providers(
            client, self.config, agent_id=self.agent_id
        )

        # Extract structured data from providers for tracking
        executors_result = skill_results.get("executors")
        if executors_result:
            self._last_skill_data = executors_result.data
        positions_result = skill_results.get("positions")
        if positions_result:
            self._last_skill_data["positions"] = positions_result.data

        # Convert provider results to summary strings
        core_data_summaries: dict[str, str] = {
            name: result.summary for name, result in skill_results.items()
        }

        # 2b. Run configured core routines (regime/market data pushed per tick
        # so the LLM decides from full evidence instead of fetching via tools)
        positions_data = (
            positions_result.data.get("positions")
            if positions_result and isinstance(positions_result.data, dict)
            else None
        ) or []
        core_data_summaries.update(
            await self._collect_core_routine_data(position_open=bool(positions_data))
        )
        await self._check_dark_feeds(core_data_summaries)

        # 2c. Deterministic armed-entry: fire on a confirmed Target Trend flip
        # without waiting for the LLM (no-op unless state/armed_entry.json exists).
        armed_summary = await self._run_armed_entry(client, position_open=bool(positions_data))
        if armed_summary:
            core_data_summaries["armed_entry"] = armed_summary
        else:
            from .prompt_helpers import leadup_is_actionable
            from .armed_entry import load_armed_entry

            tt_summary = core_data_summaries.get("target_trend", "")
            if leadup_is_actionable(tt_summary) and load_armed_entry(self.strategy.agent_dir) is None:
                core_data_summaries["armed_entry"] = (
                    "No armed intent on file — LEAD-UP active; use manage_armed_entry if confirm agrees."
                )

        self._emit(
            "core_data",
            sections={
                name: summary.split("\n", 1)[0][:200]
                for name, summary in core_data_summaries.items()
            },
        )

        # 3. Read journal context (sessions only)
        learnings = self.journal.read_learnings() if self.journal else ""
        recent_decisions = self.journal.get_recent_decisions(count=5) if self.journal else ""
        summary = self.journal.read_summary() if self.journal else ""

        position_open = bool(positions_data)
        from .prompt_helpers import detect_tt_regime, parse_atr_pct_from_snapshot, compute_min_sl_fraction

        regime_info = detect_tt_regime(
            core_data_summaries.get("target_trend", ""),
            core_data_summaries.get("market_snapshot", ""),
        )
        regime = regime_info.get("regime", "NEUTRAL")
        regime_unchanged = regime == self._last_regime and regime == "CONFLICT"
        if regime == "CONFLICT":
            self._conflict_streak = (
                self._conflict_streak + 1 if regime == self._last_regime else 1
            )
        else:
            self._conflict_streak = 0
        self._last_regime = regime

        leverage = max(int(self.config.get("leverage", 1) or 1), 1)
        atr_pct = parse_atr_pct_from_snapshot(
            core_data_summaries.get("market_snapshot", ""), "15m"
        )
        self._min_sl_fraction, _, _ = compute_min_sl_fraction(leverage, atr_pct)

        extra_sections = build_tick_enrichments(
            self.config,
            core_data_summaries,
            position_open=position_open,
            regime_info=regime_info,
            regime_unchanged=regime_unchanged,
            conflict_streak=self._conflict_streak,
        )

        # 4. Get risk state (experiments pass None — returns clean state)
        risk_state = self.risk.get_state(self.journal or _NullTracker())
        self._emit("risk_state", **risk_state.to_dict())

        if risk_state.is_blocked and not self.is_experiment:
            previous_block_reason = risk_state.block_reason
            metrics = self._apply_live_journal_metrics()

            risk_state = self.risk.get_state(self.journal)
            self._emit("risk_state", **risk_state.to_dict())

            if risk_state.is_blocked:
                await self._handle_blocked_tick(risk_state, metrics)
                return

            self._consecutive_blocked_ticks = 0
            self._emit(
                "tick_unblocked",
                previous_reason=previous_block_reason,
                pnl=metrics["total_pnl"],
                open_count=metrics["open_count"],
            )
            log.info(
                "TickEngine %s drawdown block cleared after live metrics sync "
                "(was: %s; pnl=$%+.2f, open=%d)",
                self.agent_id,
                previous_block_reason,
                metrics["total_pnl"],
                metrics["open_count"],
            )
        else:
            self._consecutive_blocked_ticks = 0

        # 5. Build prompt (server credentials are injected via env into MCP process)
        # Cache routine discovery on first tick — routines rarely change mid-session
        if self._cached_routines_section is None:
            from .prompts import _build_routines_section
            try:
                self._cached_routines_section = _build_routines_section(self.strategy)
            except Exception:
                self._cached_routines_section = ""

        next_tick = self.journal.tick_count + 1 if self.journal else 1
        agent_key = self.config.get("agent_key") or self.strategy.agent_key
        if is_persistent_provider_key(agent_key):
            # Managed / Cursor sessions are persistent: static content lives in
            # the system prompt; per-tick message only carries dynamic state.
            prompt = build_managed_tick_prompt(
                config=self.config,
                core_data=core_data_summaries,
                learnings=learnings,
                risk_state=risk_state.to_dict(),
                tick_number=next_tick,
                agent_id=self.agent_id,
                summary=summary,
                recent_decisions=recent_decisions,
                extra_sections=extra_sections,
            )
        else:
            prompt = build_tick_prompt(
                strategy=self.strategy,
                config=self.config,
                core_data=core_data_summaries,
                learnings=learnings,
                summary=summary,
                recent_decisions=recent_decisions,
                risk_state=risk_state.to_dict(),
                tick_number=next_tick,
                agent_id=self.agent_id,
                cached_routines_section=self._cached_routines_section or None,
            )
            if extra_sections:
                prompt += "\n\n" + "\n\n".join(extra_sections)

        # Inject pending user directives
        if self._pending_directives:
            directives = "\n".join(f"- {d}" for d in self._pending_directives)
            prompt += (
                f"\n\nUSER DIRECTIVES (apply these on this tick):\n{directives}"
            )
            self._pending_directives.clear()

        self._emit("prompt_built", chars=len(prompt), tick=next_tick)

        # 6. Create a fresh agent client per tick (clean context window)
        acp_client = await self._create_client()

        response_chunks: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        tool_call_map: dict[str, dict[str, Any]] = {}
        tick_timed_out = False

        await acp_client.start()
        try:
            async with asyncio.timeout(300):
                async for event in self._collect_stream(acp_client, prompt):
                    if isinstance(event, TextChunk):
                        response_chunks.append(event.text)
                        self._emit("text", text=event.text)
                    elif isinstance(event, Heartbeat):
                        self._emit("heartbeat")
                    elif isinstance(event, ToolCallEvent):
                        if event.tool_call_id in tool_call_map:
                            tc = tool_call_map[event.tool_call_id]
                            tc["status"] = event.status
                            if event.title:
                                tc["name"] = event.title
                            if event.input:
                                tc["input"] = event.input
                            self._emit(
                                "tool_update",
                                id=event.tool_call_id,
                                name=tc.get("name", ""),
                                status=event.status,
                                input=str(event.input)[:500] if event.input else None,
                            )
                        else:
                            tc = {
                                "id": event.tool_call_id,
                                "name": event.title,
                                "status": event.status,
                                "kind": event.kind,
                            }
                            if event.input:
                                tc["input"] = event.input
                            tool_calls.append(tc)
                            tool_call_map[event.tool_call_id] = tc
                            self._emit(
                                "tool_start",
                                id=event.tool_call_id,
                                name=event.title,
                                status=event.status,
                                kind=event.kind,
                                input=str(event.input)[:500] if event.input else None,
                            )
                    elif isinstance(event, ToolCallUpdate):
                        if event.tool_call_id in tool_call_map:
                            tc = tool_call_map[event.tool_call_id]
                            if event.status:
                                tc["status"] = event.status
                            if event.title:
                                tc["name"] = event.title
                            if event.output:
                                tc["output"] = event.output
                            self._emit(
                                "tool_update",
                                id=event.tool_call_id,
                                name=tc.get("name", ""),
                                status=event.status or tc.get("status", ""),
                                output=str(event.output)[:500] if event.output else None,
                            )
        except asyncio.TimeoutError:
            tick_timed_out = True
            log.warning("TickEngine %s: ACP prompt timed out", self.agent_id)
            self._emit("tick_error", error="LLM prompt timed out after 300s")
            response_chunks.append("(timed out)")
        finally:
            await acp_client.stop()

        await self._handle_timeout_streak(tick_timed_out)

        response_text = "".join(response_chunks)

        if await self._maybe_pause_on_billing_failure(response_text):
            return

        tick_duration = time.time() - self._last_tick_at
        self._last_tick_duration_sec = tick_duration
        freq = self.config.get("frequency_sec", 60)
        if tick_duration > freq * 0.9:
            slow_msg = (
                f"Tick {next_tick} took {tick_duration:.0f}s (frequency {freq}s) — risk of overlap."
            )
            log.warning("TickEngine %s: %s", self.agent_id, slow_msg)
            self._emit("tick_slow", tick=next_tick, duration_sec=tick_duration, frequency_sec=freq)
            await self._notify(f"Agent {self.agent_id}: {slow_msg}")
        self._emit(
            "tick_done",
            tick=next_tick,
            duration_sec=round(tick_duration, 2),
            tool_count=len(tool_calls),
            response_excerpt=response_text[:300],
        )

        from datetime import datetime, timezone
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        executors_summary = core_data_summaries.get("executors", "No executor data.")

        if self.is_experiment:
            # Experiments: save a single snapshot file, no journal
            from .journal import save_experiment_snapshot
            save_experiment_snapshot(
                agent_dir=self.strategy.agent_dir,
                experiment_num=self.session_num,
                execution_mode=mode,
                timestamp=timestamp,
                system_prompt=prompt,
                response_text=response_text,
                tool_calls=tool_calls,
                executors_data=executors_summary,
                risk_state=risk_state.to_dict(),
                duration=tick_duration,
                agent_key=self.config.get("agent_key") or self.strategy.agent_key,
            )
            log.info(
                "TickEngine %s experiment #%d complete (tools=%d, response=%d chars)",
                self.agent_id, self.session_num, len(tool_calls), len(response_text),
            )
        else:
            # Sessions: full journal tracking
            tick_num = self.journal.record_tick(
                response_summary=response_text[:500],
            )

            metrics = self._apply_live_journal_metrics(tick_for_trade_close=tick_num)
            skill_pnl = metrics["total_pnl"]
            skill_executors = metrics["open_count"]

            self.journal.save_full_snapshot(
                tick=tick_num,
                timestamp=timestamp,
                system_prompt=prompt,
                response_text=response_text,
                tool_calls=tool_calls,
                executors_data=executors_summary,
                risk_state=risk_state.to_dict(),
                duration=tick_duration,
            )

            action_brief = response_text[:100].replace("\n", " ") if response_text else "No response"
            self.journal.write_summary(
                tick=tick_num,
                status="Running",
                pnl=skill_pnl,
                open_count=skill_executors,
                last_action=action_brief,
            )

            log.info(
                "TickEngine %s tick #%d complete (tools=%d, response=%d chars)",
                self.agent_id, tick_num, len(tool_calls), len(response_text),
            )

    async def _collect_stream(self, acp_client: ACPClient, prompt: str):
        """Wrapper to make prompt_stream compatible with wait_for."""
        async for event in acp_client.prompt_stream(prompt):
            yield event
            if isinstance(event, PromptDone):
                break

    def _live_execution_metrics(self) -> dict[str, float | int]:
        """Normalize provider executor payload for journal / risk bookkeeping."""
        skill_executors = len(self._last_skill_data.get("executors", []))
        open_count = int(self._last_skill_data.get("open_count", skill_executors))
        return {
            "total_pnl": float(self._last_skill_data.get("total_pnl", 0.0)),
            "total_volume": float(self._last_skill_data.get("total_volume", 0.0)),
            "open_count": open_count,
            "executor_rows": skill_executors,
            "total_exposure": float(self._last_skill_data.get("total_exposure", 0.0)),
        }

    def _apply_live_journal_metrics(self, *, tick_for_trade_close: int | None = None) -> dict[str, float | int]:
        """Persist live executor metrics to journal snapshots.

        Called on every session tick (including drawdown-blocked observe ticks) so
        drawdown and open-position state track the API instead of freezing at the
        last full agent tick. Returns the metric dict used for summary lines.
        """
        metrics = self._live_execution_metrics()
        if not self.journal:
            return metrics

        open_count = int(metrics["open_count"])
        trade_tick = tick_for_trade_close if tick_for_trade_close is not None else self.journal.tick_count + 1
        if self._prev_open_count > 0 and open_count < self._prev_open_count:
            self.journal.append_trade_closed(
                trade_tick,
                prev_open=self._prev_open_count,
                new_open=open_count,
                pnl=float(metrics["total_pnl"]),
            )
        self._prev_open_count = open_count

        self.journal.record_snapshot(
            total_pnl=float(metrics["total_pnl"]),
            total_volume=float(metrics["total_volume"]),
            open_count=int(metrics["executor_rows"]),
            position_size=float(metrics["total_exposure"]),
        )
        return metrics

    # ------------------------------------------------------------------
    # Client factory
    # ------------------------------------------------------------------

    def _armed_entry_candle_type(self) -> str:
        """Candle basis for armed-entry flip confirmation, from agent config.

        Derived from the target_trend core-routine config (single source of
        truth) so an HA agent's intents fire on HA flips, not raw ones.
        """
        for entry in self.config.get("core_routines") or []:
            if isinstance(entry, dict) and entry.get("name") == "target_trend":
                return (entry.get("config") or {}).get("candle_type", "standard")
        return "standard"

    async def _run_armed_entry(self, client, position_open: bool) -> str | None:
        """Evaluate and fire a deterministic armed entry on a confirmed TT flip.

        Returns a prompt summary (added as [CORE DATA - armed_entry]) or None
        when nothing is armed. Honours execution_mode (simulate in dry_run) and
        re-applies risk limits before any live create.
        """
        from .armed_entry import load_armed_entry, run_armed_entry_cycle

        agent_dir = self.strategy.agent_dir
        if load_armed_entry(agent_dir) is None:
            return None

        mode = self.config.get("execution_mode", "loop")
        margin = float(self.config.get("margin_quote", 0) or 0)
        leverage = max(int(self.config.get("leverage", 1) or 1), 1)
        notional = (
            margin * leverage if margin > 0
            else float(self.config.get("total_amount_quote", 0) or 0)
        )
        current_tick = self.journal.tick_count if self.journal else 0
        risk_state = self.risk.get_state(self.journal or _NullTracker())
        try:
            summary = await run_armed_entry_cycle(
                agent_dir=agent_dir,
                client=client,
                execution_mode=mode,
                position_open=position_open,
                current_tick=current_tick,
                connector_name=self.config.get("connector_name") or "hyperliquid_perpetual",
                trading_pair=self.config.get("trading_pair") or "BTC-USD",
                leverage=leverage,
                notional_quote=notional,
                account_name=self.config.get("account_name") or "master_account",
                controller_id=self.agent_id,
                executor_count=risk_state.executor_count,
                max_open_executors=self.risk.limits.max_open_executors,
                candle_type=self._armed_entry_candle_type(),
            )
        except Exception:
            log.exception("Armed-entry cycle failed for %s", self.agent_id)
            return "(armed_entry cycle failed)"

        if summary and self.journal and ("FIRED" in summary or "cleared" in summary):
            try:
                self.journal.append_action(current_tick, summary)
            except Exception:
                log.debug("Failed to journal armed-entry action", exc_info=True)
        return summary

    async def _collect_core_routine_data(self, position_open: bool) -> dict[str, str]:
        """Run config['core_routines'] and return their prompt summaries."""
        entries = self.config.get("core_routines") or []
        if not entries:
            return {}
        # Propagate sizing so e.g. slippage estimates track the configured trade size
        shared: dict[str, Any] = {}
        margin = float(self.config.get("margin_quote", 0) or 0)
        if margin > 0:
            leverage = max(int(self.config.get("leverage", 1) or 1), 1)
            shared = {"notional_quote": margin * leverage, "leverage": leverage}
        return await run_core_routines(
            entries,
            self.strategy.agent_dir,
            self.chat_id,
            position_open=position_open,
            shared_config=shared or None,
        )

    async def _create_client(self) -> "ACPClient | PydanticAIClient | ManagedAgentClient | CursorAgentClient":
        """Build an ACP, PydanticAI, or ManagedAgent client (does NOT start it)."""
        from handlers.agents._shared import (
            build_mcp_servers_for_agent,
            build_mcp_servers_for_session,
            get_project_dir,
        )

        mode = self.config.get("execution_mode", "loop")
        risk_state = self.risk.get_state(self.journal or _NullTracker())

        server_name = self.config.get("server_name")
        if server_name:
            mcp_servers = build_mcp_servers_for_agent(
                server_name, self.user_id, self.chat_id,
                agent_slug=self.strategy.slug,
                execution_mode=mode,
            )
        else:
            mcp_servers = build_mcp_servers_for_session(
                self.user_id, self.chat_id,
                execution_mode=mode,
            )
        permission_cb = auto_approve_with_risk_check(
            self.risk, risk_state, execution_mode=mode, min_sl_fraction=self._min_sl_fraction,
        )

        agent_key = self.config.get("agent_key") or self.strategy.agent_key

        if is_managed_agent_key(agent_key):
            from .prompt_helpers import read_learnings_bootstrap

            memory_bootstrap = ""
            if not self._memory_bootstrap_sent and self.journal and self.journal.tick_count == 0:
                memory_bootstrap = read_learnings_bootstrap(self.strategy.agent_dir)
                if memory_bootstrap:
                    self._memory_bootstrap_sent = True
            # Claude Managed Agents: persistent hosted session + memory store.
            # Trading tools execute locally via the MCP bridge, gated by the
            # same permission callback. Experiments get ephemeral sessions so
            # dry runs never pollute the live conversation.
            model = resolve_managed_model(agent_key, self.config.get("model") or "")
            system_prompt = build_managed_system_prompt(
                self.strategy, self.config,
                routines_section=self._cached_routines_section or "",
            )
            return ManagedAgentClient(
                model=model,
                system_prompt=system_prompt,
                agent_name=self.config.get("managed_agent_name") or self.strategy.name,
                slug=self.strategy.slug,
                agent_dir=self.strategy.agent_dir,
                mcp_servers=mcp_servers,
                permission_callback=permission_cb,
                persist_session=not self.is_experiment,
                working_dir=get_project_dir(),
                memory_bootstrap=memory_bootstrap,
            )

        if is_cursor_agent_key(agent_key):
            from .prompt_helpers import read_learnings_bootstrap

            memory_bootstrap = ""
            if not self._memory_bootstrap_sent and self.journal and self.journal.tick_count == 0:
                memory_bootstrap = read_learnings_bootstrap(self.strategy.agent_dir)
                if memory_bootstrap:
                    self._memory_bootstrap_sent = True
            model = resolve_cursor_model(agent_key, self.config.get("model") or "")
            system_prompt = build_cursor_system_prompt(
                self.strategy,
                self.config,
                routines_section=self._cached_routines_section or "",
            )
            return CursorAgentClient(
                model=model,
                system_prompt=system_prompt,
                agent_name=self.config.get("managed_agent_name") or self.strategy.name,
                slug=self.strategy.slug,
                agent_dir=self.strategy.agent_dir,
                mcp_servers=mcp_servers,
                permission_callback=permission_cb,
                persist_session=not self.is_experiment,
                working_dir=get_project_dir(),
                memory_bootstrap=memory_bootstrap,
            )

        if is_pydantic_ai_model(agent_key):
            import os
            base_url = self.config.get("model_base_url") or None
            tool_filter_mode = (
                self.config.get("tool_filter_mode") or
                os.environ.get("PYDANTIC_AI_TOOL_FILTER") or
                None
            )
            return PydanticAIClient(
                model=agent_key,
                mcp_servers=mcp_servers,
                permission_callback=permission_cb,
                base_url=base_url,
                tool_filter_mode=tool_filter_mode,
            )
        else:
            agent_cmd = ACP_COMMANDS.get(agent_key, ACP_COMMANDS["claude-code"])
            # Pin a specific model for the ACP subprocess (claude-agent-acp
            # takes no model flag, but the Claude CLI honors ANTHROPIC_MODEL).
            model = self.config.get("model") or ""
            extra_env = {"ANTHROPIC_MODEL": model} if model else None
            return ACPClient(
                command=agent_cmd,
                working_dir=get_project_dir(),
                mcp_servers=mcp_servers,
                permission_callback=permission_cb,
                extra_env=extra_env,
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve_server(self) -> tuple[str | None, dict | None]:
        """Resolve the server for this agent."""
        from config_manager import get_config_manager, get_effective_server

        cm = get_config_manager()
        server_name = self.config.get("server_name")

        if not server_name:
            server_name = get_effective_server(self.chat_id)
        if not server_name:
            accessible = cm.get_accessible_servers(self.user_id)
            server_name = accessible[0] if accessible else None
        if not server_name:
            return None, None

        server = cm.get_server(server_name)
        return server_name, server

    async def _get_client(self):
        """Get the Hummingbot API client for this agent."""
        try:
            server_name, server = self._resolve_server()
            if not server:
                from handlers.bots._shared import get_bots_client
                client, _ = await get_bots_client(self.chat_id)
                return client

            from config_manager import get_config_manager
            cm = get_config_manager()
            return await cm.get_client(server_name)
        except Exception:
            log.exception("Failed to get API client for agent %s", self.agent_id)
            return None

    async def _check_dark_feeds(self, core_data: dict[str, str]) -> None:
        """Notify when core market data stays dark/stale for consecutive ticks.

        Notify-only: a data outage is not a risk breach and the agents already
        hold FLAT on missing data — the failure mode this fixes is silence
        (98 unnoticed 15M_FEED_DARK ticks). First notification after
        ``dark_feed_notify_after`` consecutive dark ticks, then throttled.
        """
        threshold = int(
            self.config.get("dark_feed_notify_after", DARK_FEED_NOTIFY_AFTER) or 0
        )
        if not threshold:
            return

        dark_sections = [
            name
            for name, summary in (core_data or {}).items()
            if any(p in (summary or "") for p in _DARK_FEED_PATTERNS)
        ]
        if not dark_sections:
            self._consecutive_dark_ticks = 0
            return

        self._consecutive_dark_ticks += 1
        n = self._consecutive_dark_ticks
        should_notify = n == threshold or (
            n > threshold and (n - threshold) % DARK_FEED_RENOTIFY_EVERY == 0
        )
        if not should_notify:
            return

        detail = "; ".join(
            f"{name}: {(core_data.get(name) or '')[:120]}" for name in dark_sections[:3]
        )
        log.warning(
            "TickEngine %s: core data dark for %d consecutive ticks (%s)",
            self.agent_id, n, ", ".join(dark_sections),
        )
        self._emit("feed_dark", ticks=n, sections=dark_sections)
        await self._notify(
            f"⚠️ Agent {self.agent_id}: market data DARK for {n} consecutive ticks — "
            f"{detail}. Agent is holding FLAT; check the hummingbot-api candle feeds."
        )

    async def _handle_blocked_tick(self, risk_state, metrics: dict) -> bool:
        """Journal a risk-blocked tick; stop the session after a blocked streak.

        Returns True when the circuit breaker fired and the session was
        stopped. Interim notifications are throttled (first tick, then every
        BLOCKED_NOTIFY_EVERY ticks) — a blocked session otherwise pings the
        user every 5 minutes for hours.
        """
        reason = risk_state.block_reason
        tick_num = self.journal.record_tick("blocked: " + reason)
        self.journal.write_summary(
            tick=tick_num,
            status="Blocked",
            pnl=metrics["total_pnl"],
            open_count=metrics["open_count"],
            last_action=("blocked: " + reason)[:100],
        )
        self._emit("tick_blocked", reason=reason)
        self.journal.append_action(tick_num, "tick_blocked", reason)

        self._consecutive_blocked_ticks += 1
        n = self._consecutive_blocked_ticks
        limit = int(
            self.config.get("stop_after_blocked_ticks", DEFAULT_STOP_AFTER_BLOCKED_TICKS)
            or 0
        )

        if limit and n >= limit:
            msg = (
                f"Agent {self.agent_id} stopped by circuit breaker: {n} consecutive "
                f"blocked ticks ({reason}). The session is over — review the journal "
                "and start a new session when ready."
            )
            log.warning("TickEngine %s: %s", self.agent_id, msg)
            self.journal.write_summary(
                tick=tick_num,
                status="Stopped (circuit breaker)",
                pnl=metrics["total_pnl"],
                open_count=metrics["open_count"],
                last_action=f"circuit breaker after {n} blocked ticks: {reason}"[:100],
            )
            self.journal.append_action(tick_num, "circuit_breaker_stop", reason)
            self._emit("agent_stopped", reason="blocked_circuit_breaker", blocked_ticks=n)
            await self._notify(msg)
            self._running = False
            self.journal.close()
            _engines.pop(self.agent_id, None)
            return True

        if n == 1 or n % BLOCKED_NOTIFY_EVERY == 0:
            remaining = f" (auto-stop after {limit})" if limit else ""
            await self._notify(
                f"Agent {self.agent_id} blocked: {reason} — {n} consecutive tick(s){remaining}"
            )
        return False

    async def _handle_timeout_streak(self, timed_out: bool) -> None:
        """Track consecutive tick timeouts; rotate the managed session and alert
        after ROTATE_AFTER_CONSECUTIVE_TIMEOUTS.

        A wedged hosted session (stops echoing user messages) otherwise
        dead-loops silently -- session 2 burned 155 ticks / 15 hours this way.
        """
        if not timed_out:
            self._consecutive_timeouts = 0
            return

        self._consecutive_timeouts += 1
        n = self._consecutive_timeouts
        if n < ROTATE_AFTER_CONSECUTIVE_TIMEOUTS:
            return

        rotated = ""
        agent_key = self.config.get("agent_key") or self.strategy.agent_key
        if is_managed_agent_key(agent_key):
            try:
                rotated = await ManagedAgentClient.rotate_persisted_session(
                    self.strategy.agent_dir
                )
            except Exception:
                log.exception("Session rotation failed for %s", self.agent_id)
        elif is_cursor_agent_key(agent_key):
            try:
                rotated = await CursorAgentClient.rotate_persisted_agent(
                    self.strategy.agent_dir
                )
            except Exception:
                log.exception("Cursor agent rotation failed for %s", self.agent_id)

        log.warning(
            "TickEngine %s: %d consecutive timeouts%s",
            self.agent_id, n,
            f"; rotated managed session {rotated}" if rotated else "",
        )
        self._emit("session_rotated", after_timeouts=n, old_session=rotated)
        await self._notify(
            f"⚠️ Agent {self.agent_id}: {n} consecutive LLM tick timeouts"
            + (
                f" — rotated managed session {rotated}; a fresh session starts next tick."
                if rotated
                else " — check the LLM provider."
            )
        )
        self._consecutive_timeouts = 0

    async def _handle_cursor_error_streak(self, exc: Exception) -> None:
        """Track consecutive Cursor SDK failures; rotate bridge + agent after threshold."""
        if not is_cursor_provider_error(exc):
            self._consecutive_cursor_errors = 0
            return

        agent_key = self.config.get("agent_key") or self.strategy.agent_key
        if not is_cursor_agent_key(agent_key):
            return

        self._consecutive_cursor_errors += 1
        n = self._consecutive_cursor_errors
        if n < ROTATE_AFTER_CONSECUTIVE_CURSOR_ERRORS:
            return

        rotated = ""
        try:
            await reset_cursor_bridge()
            rotated = await CursorAgentClient.rotate_persisted_agent(
                self.strategy.agent_dir
            )
        except Exception:
            log.exception("Cursor bridge/agent rotation failed for %s", self.agent_id)

        log.warning(
            "TickEngine %s: %d consecutive Cursor provider errors%s",
            self.agent_id,
            n,
            f"; rotated agent {rotated}" if rotated else "",
        )
        self._emit("bridge_rotated", after_errors=n, old_agent=rotated)
        await self._notify(
            f"⚠️ Agent {self.agent_id}: {n} consecutive Cursor SDK errors"
            + (
                f" — rotated agent {rotated}; fresh conversation next tick."
                if rotated
                else " — check CURSOR_API_KEY and network."
            )
        )
        self._consecutive_cursor_errors = 0

    async def _maybe_pause_on_billing_failure(self, response_text: str) -> bool:
        """Stop the tick loop when the LLM provider reports billing exhaustion."""
        if not is_billing_failure_response(response_text):
            return False

        msg = (
            f"Agent {self.agent_id} paused: LLM provider billing or quota error. "
            "Top up billing and restart the agent."
        )
        log.error("TickEngine %s: billing failure — pausing loop", self.agent_id)
        self._emit("agent_paused", reason="billing", agent_id=self.agent_id)
        if self.journal:
            self.journal.append_error(response_text[:500])
            tick_num = self.journal.tick_count
            self.journal.write_summary(
                tick=tick_num,
                status="Stopped (billing)",
                pnl=self._last_skill_data.get("total_pnl", 0.0),
                open_count=len(self._last_skill_data.get("executors", [])),
                last_action=response_text[:100],
            )
        await self._notify(msg)
        self._running = False
        if self.journal:
            self.journal.close()
        _engines.pop(self.agent_id, None)
        return True

    async def _emit_startup_banner(self) -> None:
        """Loud execution-mode banner + orphan executor alert on session start."""
        self._startup_banner_sent = True
        mode = self.config.get("execution_mode", "loop")
        freq = self.config.get("frequency_sec", 60)
        margin = float(self.config.get("margin_quote", 0) or 0)
        if mode == "dry_run":
            mode_label = "DRY RUN — no live orders"
        elif mode == "run_once":
            mode_label = "RUN ONCE — single live tick"
        else:
            mode_label = "LIVE TRADING — real orders on Hyperliquid"
        banner = (
            f"{mode_label}\n"
            f"Agent: {self.agent_id} | execution_mode={mode} | freq: {freq}s | margin: ${margin:,.2f}"
        )
        self._emit("session_start", execution_mode=mode, agent_id=self.agent_id, frequency_sec=freq)
        log.info("TickEngine %s startup: %s", self.agent_id, mode_label)
        await self._notify(banner)

        if self.is_experiment:
            return
        client = await self._get_client()
        if not client:
            return
        try:
            from .performance import fetch_agent_performance

            perf = await fetch_agent_performance(client, self.agent_id)
            if perf.orphan_count:
                ids = ", ".join(perf.orphan_ids[:5])
                orphan_msg = (
                    f"Startup: {perf.orphan_count} stale executor(s) for {self.agent_id} "
                    f"(entry_price=0): {ids}. Clean up via manage_executors(stop) or UI."
                )
                log.warning(orphan_msg)
                await self._notify(orphan_msg)
        except Exception:
            log.debug("Startup orphan check failed", exc_info=True)

    async def _notify(self, message: str) -> None:
        """Send a notification to the user via Telegram."""
        if hasattr(self, "_bot") and self._bot:
            try:
                await self._bot.send_message(chat_id=self.chat_id, text=message)
            except Exception:
                log.exception("Failed to send notification to chat %s", self.chat_id)

    def get_info(self) -> dict[str, Any]:
        """Return a summary dict for display."""
        sd = self._last_skill_data
        risk_limits = self.config.get("risk_limits", {})

        if self.journal:
            summary = self.journal.get_summary_dict()
        else:
            summary = {"total_ticks": 0, "daily_pnl": 0, "total_volume": 0,
                       "total_exposure": 0, "open_executors": 0}

        return {
            "agent_id": self.agent_id,
            "strategy": self.strategy.name,
            "strategy_slug": self.strategy.slug,
            "session_num": self.session_num,
            "status": self.status,
            "tick_count": summary["total_ticks"],
            "daily_pnl": sd.get("total_pnl", summary["daily_pnl"]),
            "total_volume": sd.get("total_volume", summary.get("total_volume", 0)),
            "total_exposure": sd.get("total_exposure", summary["total_exposure"]),
            "open_executors": len(sd.get("executors", [])) or summary["open_executors"],
            "frequency_sec": self.config.get("frequency_sec", 60),
            "server_name": self.config.get("server_name", ""),
            "total_amount_quote": self.config.get("total_amount_quote", 100),
            "trading_context": self.config.get("trading_context", ""),
            "risk_limits": risk_limits if isinstance(risk_limits, dict) else risk_limits.model_dump() if hasattr(risk_limits, "model_dump") else {},
            "agent_key": self.config.get("agent_key") or self.strategy.agent_key,
            "execution_mode": self.config.get("execution_mode", "loop"),
            "max_ticks": self.config.get("max_ticks", 0),
            "last_tick_at": self._last_tick_at,
            "last_tick_duration_sec": self._last_tick_duration_sec,
            "last_error": self._last_error,
            "session_dir": str(self.session_dir) if self.session_dir else "",
            "is_experiment": self.is_experiment,
        }
