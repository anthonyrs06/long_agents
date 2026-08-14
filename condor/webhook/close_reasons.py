"""Condor close-reason overlay: HB reports EARLY_STOP for any early_stop() call."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from condor.webhook.ledger import default_trades_root

SIGNAL_FLIP = "signal_flip"
_EARLY = frozenset({"early_stop", "5", "closetype.early_stop"})

_cache_key: tuple[str, int, int] | None = None
_cache_val: dict[str, str] = {}


def _reasons_path(root: Path) -> Path:
    return root / "_close_reasons.json"


def record_close_reasons(
    executor_ids: list[str],
    reason: str,
    *,
    root: Path | None = None,
) -> None:
    """Persist Condor-side close reasons (does not change Hummingbot CloseType)."""
    if not executor_ids:
        return
    base = root or default_trades_root()
    base.mkdir(parents=True, exist_ok=True)
    path = _reasons_path(base)
    data: dict[str, str] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = {str(k): str(v) for k, v in raw.items()}
        except (json.JSONDecodeError, OSError):
            data = {}
    for eid in executor_ids:
        eid = str(eid or "").strip()
        if eid:
            data[eid] = reason
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _mtime_key(base: Path) -> tuple[str, int, int]:
    reasons_p = _reasons_path(base)
    r_m = reasons_p.stat().st_mtime_ns if reasons_p.exists() else 0
    jsonl_m = 0
    if base.exists():
        for p in base.glob("*/trades.jsonl"):
            try:
                jsonl_m = max(jsonl_m, p.stat().st_mtime_ns)
            except OSError:
                continue
    try:
        resolved = str(base.resolve())
    except OSError:
        resolved = str(base)
    return (resolved, r_m, jsonl_m)


def load_close_reasons(*, root: Path | None = None) -> dict[str, str]:
    """JSON store ∪ ledger ``flip_close`` closed_ids → ``signal_flip``."""
    global _cache_key, _cache_val
    base = root or default_trades_root()
    key = _mtime_key(base)
    if key == _cache_key:
        return _cache_val
    out: dict[str, str] = {}
    path = _reasons_path(base)
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                out.update({str(k): str(v) for k, v in raw.items()})
        except (json.JSONDecodeError, OSError):
            pass
    if not base.exists():
        _cache_key = key
        _cache_val = out
        return out
    for strat_dir in base.iterdir():
        if not strat_dir.is_dir():
            continue
        trades = strat_dir / "trades.jsonl"
        if not trades.exists():
            continue
        try:
            lines = trades.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                ev: dict[str, Any] = json.loads(line)
            except json.JSONDecodeError:
                continue
            if str(ev.get("event") or "") != "flip_close":
                continue
            for cid in ev.get("closed_ids") or []:
                cid_s = str(cid or "").strip()
                if cid_s:
                    out.setdefault(cid_s, SIGNAL_FLIP)
    _cache_key = key
    _cache_val = out
    return out


def overlay_close_type(
    hb_close_type: str | None,
    executor_id: str,
    reasons: Mapping[str, str] | None = None,
) -> str:
    """Replace generic ``early_stop`` with Condor reason when we caused the stop."""
    raw = str(hb_close_type or "").strip()
    if raw.lower().startswith("closetype."):
        raw = raw.split(".", 1)[-1]
    raw = raw.lower()
    reason = (reasons or {}).get(str(executor_id or ""))
    if reason == SIGNAL_FLIP and (raw in _EARLY or raw == ""):
        return SIGNAL_FLIP
    return raw
