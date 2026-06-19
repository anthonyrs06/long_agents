"""Contract tests for the Opus BTC Perp Brain managed agent.

Verify the agent.md ships as a claude-managed agent pinned to claude-opus-4-8,
that its core_routines deliver the requested data (order book / candles / price
/ RSI via market_snapshot, plus target_trend), and that the ADX-bearing
regime_radar routine is NOT wired in.
"""

from __future__ import annotations

from pathlib import Path

from condor.acp.managed_agent_client import (
    is_managed_agent_key,
    resolve_managed_model,
)
from condor.trading_agent.core_routines import _normalize_entry
from condor.trading_agent.strategy import _load_strategy_from_file

_AGENT_DIR = (
    Path(__file__).resolve().parent.parent
    / "trading_agents"
    / "opus_btc_perp_brain"
)
_AGENT_MD = _AGENT_DIR / "agent.md"


def _load():
    strategy = _load_strategy_from_file(_AGENT_MD, fallback_id="opus_btc_perp_brain")
    assert strategy is not None, "agent.md failed to load"
    return strategy


def test_agent_md_exists_and_slug_matches_dir():
    assert _AGENT_MD.exists(), f"missing {_AGENT_MD}"
    strategy = _load()
    # Directory name must equal the slugified strategy name for discovery to work.
    assert strategy.slug == _AGENT_DIR.name == "opus_btc_perp_brain"


def test_routes_to_claude_managed_opus_4_8():
    strategy = _load()
    assert strategy.agent_key == "claude-managed"
    assert is_managed_agent_key(strategy.agent_key)

    model = strategy.default_config.get("model", "")
    assert model == "claude-opus-4-8"
    # Engine resolves the hosted model from config.model when the key is bare.
    assert resolve_managed_model(strategy.agent_key, model) == "claude-opus-4-8"


def test_core_routines_deliver_requested_data_without_regime_radar():
    strategy = _load()
    entries = strategy.default_config.get("core_routines", [])
    names = {_normalize_entry(e)[0] for e in entries}

    # Requested categories: order book + candles + price + RSI (market_snapshot)
    # and Target Trend (target_trend); plus position management.
    assert "market_snapshot" in names
    assert "target_trend" in names
    assert "position_health" in names

    # ADX lived in regime_radar — explicitly excluded.
    assert "regime_radar" not in names


def test_regime_radar_routine_not_copied_into_agent():
    routines_dir = _AGENT_DIR / "routines"
    present = {p.name for p in routines_dir.glob("*.py")}
    assert "market_snapshot.py" in present
    assert "target_trend.py" in present
    assert "position_health.py" in present
    assert "regime_radar.py" not in present


def test_take_profit_target_is_ten_pct_on_margin():
    """The +10% on-margin TP goal must be stated as 0.10 / leverage."""
    body = _AGENT_MD.read_text()
    assert "0.10 / leverage" in body
    # Stop loss is agent-reasoned within the -10% to -20% on-margin band.
    assert "0.20 / leverage" in body


def test_target_trend_is_primary_framework():
    body = _AGENT_MD.read_text()
    assert "PRIMARY" in body
    # TT sets bias; market/book is the confirm/veto layer.
    assert "confirm" in body.lower() and "veto" in body.lower()
    # The provisional lead-up read is documented.
    assert "LEAD-UP" in body


def test_arming_workflow_documented():
    body = _AGENT_MD.read_text()
    assert "manage_armed_entry" in body
    assert 'action="arm"' in body
    # Deterministic firing + auto-cancel semantics are spelled out.
    assert "deterministic" in body.lower()
    assert "ttl_ticks" in body


def test_default_cadence_and_dry_run():
    strategy = _load()
    assert strategy.default_config.get("frequency_sec") == 300
    assert strategy.default_config.get("execution_mode") == "dry_run"


def test_market_snapshot_uses_compact_candle_config():
    strategy = _load()
    entries = strategy.default_config.get("core_routines", [])
    cfg = {}
    for e in entries:
        if _normalize_entry(e)[0] == "market_snapshot":
            cfg = _normalize_entry(e)[1]
    assert "candle_table_bars" not in cfg  # verbose table retired
    assert cfg.get("summary_bars") and cfg.get("raw_bars")
