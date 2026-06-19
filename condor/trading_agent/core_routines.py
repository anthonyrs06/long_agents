"""Per-tick core routine runner.

Runs an agent's local routines (trading_agents/{slug}/routines/*.py)
engine-side before each LLM tick so their output is PUSHED into the prompt
as [CORE DATA - name] sections, instead of the model having to fetch them
via manage_routines. This makes every decision evidence-complete -- the
brain sees market data even on ticks where its strategy gates it to FLAT.

Mirrors the MCP execution path (mcp_servers/condor/server.py
_local_manage_routines_run) minus the MCP plumbing.

Config shape (AgentConfig.core_routines / strategy default_config):

    core_routines:
      - regime_radar                       # plain name, default config
      - name: market_snapshot              # dict form
        config: {candle_table_bars: 10}
      - name: position_health
        when: position_open                # only runs when a position exists
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SEC = 60.0


class _TickContext:
    """Minimal stand-in for a Telegram context -- routines only need _chat_id
    (for API client resolution) and occasionally user_data."""

    def __init__(self, chat_id: int):
        self._chat_id = chat_id
        self._user_id = chat_id
        self._user_data: dict = {}
        self.bot = None
        self.application = None

    @property
    def user_data(self) -> dict:
        return self._user_data


def _normalize_entry(entry: str | dict) -> tuple[str, dict, str]:
    """Return (name, config, when) from a string or dict entry."""
    if isinstance(entry, str):
        return entry, {}, ""
    return (
        entry.get("name", ""),
        entry.get("config") or {},
        entry.get("when", ""),
    )


def _resolve(name: str, agent_dir: Path):
    """Agent-local routines first, then global routines."""
    from routines.base import discover_routines, discover_routines_from_path

    routines_dir = Path(agent_dir) / "routines"
    if routines_dir.exists():
        local = discover_routines_from_path(routines_dir)
        if name in local:
            return local[name]
    return discover_routines().get(name)


async def _run_one(
    name: str,
    config: dict,
    agent_dir: Path,
    chat_id: int,
    timeout_sec: float,
) -> str:
    routine = _resolve(name, agent_dir)
    if not routine:
        return f"(core routine '{name}' not found)"
    if routine.is_continuous:
        return f"(core routine '{name}' is continuous and cannot run per tick)"

    try:
        config_obj = routine.config_class(**config)
    except Exception as e:
        return f"(core routine '{name}' failed: invalid config: {e})"

    try:
        result = await asyncio.wait_for(
            routine.run_fn(config_obj, _TickContext(chat_id)),
            timeout=timeout_sec,
        )
    except asyncio.TimeoutError:
        return f"(core routine '{name}' timed out after {timeout_sec:.0f}s)"
    except Exception as e:
        log.exception("Core routine %s failed", name)
        return f"(core routine '{name}' failed: {e})"

    from routines.base import normalize_result

    return normalize_result(result).text


async def run_core_routines(
    entries: list[str | dict],
    agent_dir: Path | str,
    chat_id: int,
    *,
    position_open: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    shared_config: dict | None = None,
) -> dict[str, str]:
    """Run the configured core routines concurrently.

    ``shared_config`` provides defaults merged under every routine's config
    (per-entry config wins). Routines whose Config lacks a key silently
    ignore it (pydantic default extra='ignore'). Used to propagate sizing
    (notional_quote, leverage) from agent config without per-routine wiring.

    Returns {routine_name: summary_text}. Failures never raise -- they come
    back as "(core routine X failed: ...)" summaries so a data outage reads
    as missing data to the model (whose strategies treat that as no-trade).
    """
    selected: list[tuple[str, dict]] = []
    for entry in entries or []:
        name, config, when = _normalize_entry(entry)
        if not name:
            continue
        if when == "position_open" and not position_open:
            continue
        if shared_config:
            config = {**shared_config, **config}
        selected.append((name, config))

    if not selected:
        return {}

    agent_dir = Path(agent_dir)
    results = await asyncio.gather(
        *(
            _run_one(name, config, agent_dir, chat_id, timeout_sec)
            for name, config in selected
        )
    )
    return {name: text for (name, _), text in zip(selected, results)}
