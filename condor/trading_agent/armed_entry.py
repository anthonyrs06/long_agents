"""Deterministic armed-entry: enter on a confirmed Target Trend flip.

The brain forms a hypothesis ("we'll go SHORT on the upcoming 15m SELL flip")
and *arms* it via the ``manage_armed_entry`` MCP tool, which persists an
``ArmedEntry`` to ``{agent_dir}/state/armed_entry.json``. The engine then
checks the armed intent at the start of every tick and fires the executor
deterministically the instant the *confirmed* TT signal prints -- without
waiting for the LLM to call ``manage_executors``. If price reverses and no
signal fires, nothing happens and the brain keeps reasoning.

Layering: ``evaluate_armed_entry`` is a pure decision function (heavily unit
tested); ``build_executor_config`` is a pure config builder; the
``run_armed_entry_cycle`` coroutine wires them to the API client and honours
``execution_mode`` (simulate in dry_run/run_once, create live in loop).
"""

from __future__ import annotations

import logging
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field

from condor.trading_agent.indicators import (
    TT_MIN_BARS,
    drop_unconfirmed_candle,
    target_trend,
)

log = logging.getLogger(__name__)

DEFAULT_TTL_TICKS = 3
_STATE_FILENAME = "armed_entry.json"
_INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
_FETCH_RECORDS = 650  # TT warmup (400) + RMA convergence margin


class ArmedEntry(BaseModel):
    """A pending conditional entry, fired on the next confirmed TT flip."""

    direction: str = Field(description="'long' or 'short'")
    timeframe: str = Field(default="15m", description="TT timeframe to watch")
    sl_fraction: float = Field(description="Stop-loss as a price fraction")
    ttl_ticks: int = Field(default=DEFAULT_TTL_TICKS, description="Auto-expire after N ticks")
    created_tick: int = Field(default=0, description="Tick the intent was armed on")
    note: str = Field(default="", description="Optional rationale")
    candle_type: str = Field(
        default="standard",
        description='Candle basis for flip confirmation ("standard" or "heikin_ashi"). '
        "Stamped by the engine from agent config at evaluation time.",
    )

    @property
    def side(self) -> int:
        """Hummingbot side int: 1 = BUY/LONG, 2 = SELL/SHORT."""
        return 1 if self.direction == "long" else 2


class ArmedDecision(str, Enum):
    FIRE = "fire"
    EXPIRE = "expire"
    CANCEL = "cancel"
    HOLD = "hold"


# ---------------------------------------------------------------------------
# State persistence ({agent_dir}/state/armed_entry.json)
# ---------------------------------------------------------------------------


def _state_path(agent_dir: Path | str) -> Path:
    return Path(agent_dir) / "state" / _STATE_FILENAME


def load_armed_entry(agent_dir: Path | str) -> ArmedEntry | None:
    path = _state_path(agent_dir)
    if not path.exists():
        return None
    try:
        return ArmedEntry.model_validate_json(path.read_text())
    except Exception:
        log.warning("Corrupt armed_entry.json at %s; ignoring", path)
        return None


def save_armed_entry(agent_dir: Path | str, entry: ArmedEntry) -> None:
    path = _state_path(agent_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(entry.model_dump_json(indent=2))


def clear_armed_entry(agent_dir: Path | str) -> bool:
    path = _state_path(agent_dir)
    if path.exists():
        path.unlink()
        return True
    return False


# ---------------------------------------------------------------------------
# Pure decision + config logic
# ---------------------------------------------------------------------------


def evaluate_armed_entry(
    entry: ArmedEntry,
    *,
    signal_up: bool,
    signal_dn: bool,
    position_open: bool,
    current_tick: int,
) -> tuple[ArmedDecision, str]:
    """Decide what to do with an armed intent this tick.

    Precedence: a position already open cancels; a matching confirmed flip
    fires; an opposite flip cancels; TTL expiry cancels; otherwise hold.
    """
    if position_open:
        return ArmedDecision.CANCEL, "position already open"

    matching = signal_up if entry.direction == "long" else signal_dn
    opposite = signal_dn if entry.direction == "long" else signal_up

    if matching:
        flip = "BUY" if entry.direction == "long" else "SELL"
        return ArmedDecision.FIRE, f"confirmed {flip} flip on {entry.timeframe}"

    if opposite:
        return ArmedDecision.CANCEL, "opposite TT signal fired"

    age = current_tick - entry.created_tick
    if age >= entry.ttl_ticks:
        return ArmedDecision.EXPIRE, f"expired (age {age} >= ttl {entry.ttl_ticks})"

    left = entry.ttl_ticks - age
    return ArmedDecision.HOLD, f"pending {entry.direction} flip ({left} ticks left)"


def build_executor_config(
    entry: ArmedEntry,
    *,
    price: float,
    connector_name: str,
    trading_pair: str,
    leverage: int,
    notional_quote: float,
) -> dict:
    """Build a position_executor config for a fired armed entry.

    TP is fixed at +10% on margin (``0.10 / leverage``); SL is the brain's
    chosen ``sl_fraction``; amount is sized from current price.
    """
    amount = round(notional_quote / price, 6) if price else 0.0
    take_profit = round(0.10 / leverage, 6)
    stop_loss = round(entry.sl_fraction, 6)
    return {
        # Required by the executors API — omitting it 400s the create
        # (fable_ha session 4 tick 336).
        "type": "position_executor",
        "connector_name": connector_name,
        "trading_pair": trading_pair,
        "side": entry.side,
        "amount": amount,
        "leverage": leverage,
        "triple_barrier_config": {
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "open_order_type": 1,
            "take_profit_order_type": 1,
            "stop_loss_order_type": 1,
        },
    }


# ---------------------------------------------------------------------------
# Orchestration (engine-side, IO)
# ---------------------------------------------------------------------------


def _normalize_candles(raw) -> list[dict]:
    if isinstance(raw, dict):
        raw = raw.get("data") or raw.get("candles") or raw.get("result") or []
    norm = []
    for c in raw or []:
        try:
            if isinstance(c, dict):
                norm.append({
                    "ts": c.get("timestamp") or c.get("t") or c.get("time") or "",
                    "o": float(c.get("open") or c.get("o") or 0),
                    "h": float(c.get("high") or c.get("h") or 0),
                    "l": float(c.get("low") or c.get("l") or 0),
                    "c": float(c.get("close") or c.get("c") or 0),
                })
            elif isinstance(c, (list, tuple)) and len(c) >= 6:
                norm.append({
                    "ts": c[0], "o": float(c[1]), "h": float(c[2]),
                    "l": float(c[3]), "c": float(c[4]),
                })
        except (TypeError, ValueError):
            continue
    return norm


async def run_armed_entry_cycle(
    *,
    agent_dir: Path | str,
    client,
    execution_mode: str,
    position_open: bool,
    current_tick: int,
    connector_name: str,
    trading_pair: str,
    leverage: int,
    notional_quote: float,
    account_name: str,
    controller_id: str,
    executor_count: int = 0,
    max_open_executors: int = 1,
    length: int = 10,
    candle_type: str | None = None,
) -> str | None:
    """Evaluate and act on an armed entry. Returns a prompt summary, or None
    when nothing is armed (so the engine adds no [CORE DATA] section).

    Honours ``execution_mode``: only ``loop`` creates a live executor;
    ``dry_run``/``run_once`` simulate (no API call). ``candle_type`` (engine-
    stamped from agent config) selects the flip-confirmation basis: an HA
    agent's intent must fire on the HA flip, not the earlier raw flip.
    """
    entry = load_armed_entry(agent_dir)
    if entry is None:
        return None

    if candle_type and candle_type != entry.candle_type:
        entry.candle_type = candle_type
        save_armed_entry(agent_dir, entry)

    interval = entry.timeframe
    interval_sec = _INTERVAL_SECONDS.get(interval, 900)

    signal_up = signal_dn = False
    live_price = 0.0
    try:
        resp = await client.market_data.get_candles(
            connector_name=connector_name,
            trading_pair=trading_pair,
            interval=interval,
            max_records=_FETCH_RECORDS,
        )
        raw = _normalize_candles(resp)
        if raw:
            live_price = raw[-1]["c"]
        confirmed = drop_unconfirmed_candle(raw, interval_sec)
        if entry.candle_type == "heikin_ashi" and confirmed:
            from condor.trading_agent.indicators import heikin_ashi

            ha_o, ha_h, ha_l, ha_c = heikin_ashi(
                [c.get("o", c["c"]) for c in confirmed],
                [c["h"] for c in confirmed],
                [c["l"] for c in confirmed],
                [c["c"] for c in confirmed],
            )
            confirmed = [
                {**c, "o": ha_o[i], "h": ha_h[i], "l": ha_l[i], "c": ha_c[i]}
                for i, c in enumerate(confirmed)
            ]
        if len(confirmed) >= TT_MIN_BARS:
            state = target_trend(
                [c["h"] for c in confirmed],
                [c["l"] for c in confirmed],
                [c["c"] for c in confirmed],
                length=length,
            )
            if state:
                signal_up = bool(state["signal_up"])
                signal_dn = bool(state["signal_dn"])
                if state.get("close"):
                    live_price = live_price or state["close"]
    except Exception as e:  # data outage: hold the intent, report the gap
        return f"ARMED {entry.direction.upper()} on {interval} flip — data error, holding ({str(e)[:80]})"

    decision, reason = evaluate_armed_entry(
        entry,
        signal_up=signal_up,
        signal_dn=signal_dn,
        position_open=position_open,
        current_tick=current_tick,
    )

    if decision is ArmedDecision.HOLD:
        return f"ARMED {entry.direction.upper()} on {interval} flip — {reason}"

    if decision in (ArmedDecision.EXPIRE, ArmedDecision.CANCEL):
        clear_armed_entry(agent_dir)
        return f"ARMED {entry.direction.upper()} cleared — {reason}"

    # FIRE
    if executor_count >= max_open_executors:
        clear_armed_entry(agent_dir)
        return (
            f"ARMED {entry.direction.upper()} NOT fired — {reason} but max open "
            f"executors ({max_open_executors}) reached; intent cleared"
        )

    if not live_price:
        return f"ARMED {entry.direction.upper()} — {reason} but no price available; holding"

    config = build_executor_config(
        entry,
        price=live_price,
        connector_name=connector_name,
        trading_pair=trading_pair,
        leverage=leverage,
        notional_quote=notional_quote,
    )

    if execution_mode != "loop":
        clear_armed_entry(agent_dir)
        return (
            f"ARMED ENTRY FIRED (simulated, {execution_mode}) — {entry.direction.upper()} "
            f"{trading_pair} @ ~{live_price:.2f}, {reason}; no live order placed"
        )

    try:
        result = await client.executors.create_executor(
            executor_config=config,
            account_name=account_name,
            controller_id=controller_id,
        )
        clear_armed_entry(agent_dir)
        eid = result.get("executor_id") or result.get("id") if isinstance(result, dict) else None
        return (
            f"ARMED ENTRY FIRED — {entry.direction.upper()} {trading_pair} @ ~{live_price:.2f} "
            f"(executor {eid or 'created'}); {reason}"
        )
    except Exception as e:
        return f"ARMED {entry.direction.upper()} fire FAILED — {str(e)[:120]}; intent retained"
