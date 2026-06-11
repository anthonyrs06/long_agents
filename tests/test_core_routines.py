"""Tests for the per-tick core routine runner.

Routine fixtures are real .py files written into a temp agent dir and loaded
through the same discovery path production uses (routines.base).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from condor.trading_agent.core_routines import run_core_routines

ROUTINE_OK = '''
from pydantic import BaseModel

class Config(BaseModel):
    """A simple test routine."""
    label: str = "default"

async def run(config, context):
    return f"OK {config.label} chat={context._chat_id}"
'''

ROUTINE_BOOM = '''
from pydantic import BaseModel

class Config(BaseModel):
    """Always fails."""

async def run(config, context):
    raise RuntimeError("boom")
'''

ROUTINE_SLOW = '''
import asyncio
from pydantic import BaseModel

class Config(BaseModel):
    """Sleeps briefly."""
    sleep_sec: float = 0.2

async def run(config, context):
    await asyncio.sleep(config.sleep_sec)
    return "slept"
'''

ROUTINE_CONTINUOUS = '''
from pydantic import BaseModel

CONTINUOUS = True

class Config(BaseModel):
    """Continuous routine -- not runnable per tick."""

async def run(config, context):
    return "never"
'''

ROUTINE_RICH = '''
from pydantic import BaseModel
from routines.base import RoutineResult

class Config(BaseModel):
    """Returns a RoutineResult."""

async def run(config, context):
    return RoutineResult(text="rich text", table_data=[{"a": 1}])
'''


def _agent_dir(tmp_path: Path, **files: str) -> Path:
    routines_dir = tmp_path / "routines"
    routines_dir.mkdir(parents=True, exist_ok=True)
    for name, code in files.items():
        (routines_dir / f"{name}.py").write_text(code)
    return tmp_path


def _run(entries, agent_dir, **kw):
    defaults = dict(chat_id=42, position_open=False)
    defaults.update(kw)
    return asyncio.run(run_core_routines(entries, agent_dir, **defaults))


def test_runs_agent_local_routine(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_ok=ROUTINE_OK)
    out = _run(["r_ok"], agent_dir)
    assert out == {"r_ok": "OK default chat=42"}


def test_dict_entry_passes_config(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_ok=ROUTINE_OK)
    out = _run([{"name": "r_ok", "config": {"label": "custom"}}], agent_dir)
    assert out == {"r_ok": "OK custom chat=42"}


def test_unknown_routine_returns_error_summary(tmp_path):
    agent_dir = _agent_dir(tmp_path)
    out = _run(["nope"], agent_dir)
    assert "nope" in out
    assert "not found" in out["nope"]


def test_empty_entries_returns_empty(tmp_path):
    out = _run([], _agent_dir(tmp_path))
    assert out == {}


def test_failure_returns_error_summary(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_boom=ROUTINE_BOOM)
    out = _run(["r_boom"], agent_dir)
    assert "failed" in out["r_boom"]
    assert "boom" in out["r_boom"]


def test_invalid_config_returns_error_summary(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_slow=ROUTINE_SLOW)
    out = _run([{"name": "r_slow", "config": {"sleep_sec": "not-a-number"}}], agent_dir)
    assert "failed" in out["r_slow"] or "invalid" in out["r_slow"].lower()


def test_timeout_returns_error_summary(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_slow=ROUTINE_SLOW)
    out = _run(
        [{"name": "r_slow", "config": {"sleep_sec": 5}}],
        agent_dir,
        timeout_sec=0.1,
    )
    assert "timed out" in out["r_slow"]


def test_continuous_routine_rejected(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_cont=ROUTINE_CONTINUOUS)
    out = _run(["r_cont"], agent_dir)
    assert "continuous" in out["r_cont"].lower()


def test_routine_result_text_extracted(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_rich=ROUTINE_RICH)
    out = _run(["r_rich"], agent_dir)
    assert out["r_rich"] == "rich text"


def test_when_position_open_gates_routine(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_ok=ROUTINE_OK)
    entry = {"name": "r_ok", "when": "position_open"}

    out_flat = _run([entry], agent_dir, position_open=False)
    assert "r_ok" not in out_flat

    out_open = _run([entry], agent_dir, position_open=True)
    assert out_open["r_ok"] == "OK default chat=42"


def test_routines_run_concurrently(tmp_path):
    agent_dir = _agent_dir(tmp_path, a=ROUTINE_SLOW, b=ROUTINE_SLOW)
    entries = [
        {"name": "a", "config": {"sleep_sec": 0.2}},
        {"name": "b", "config": {"sleep_sec": 0.2}},
    ]
    t0 = time.monotonic()
    out = _run(entries, agent_dir)
    elapsed = time.monotonic() - t0
    assert out == {"a": "slept", "b": "slept"}
    assert elapsed < 0.35, f"routines ran serially ({elapsed:.2f}s)"


def test_one_failure_does_not_break_others(tmp_path):
    agent_dir = _agent_dir(tmp_path, r_ok=ROUTINE_OK, r_boom=ROUTINE_BOOM)
    out = _run(["r_ok", "r_boom"], agent_dir)
    assert out["r_ok"] == "OK default chat=42"
    assert "failed" in out["r_boom"]
