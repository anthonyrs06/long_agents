"""Per-tick prompt enrichments: SL guidance, TT conflict regime, armed-entry nudges."""

from __future__ import annotations

import re
from typing import Any

_MANAGED_LEARNINGS_MAX_LINES = 30
_MANAGED_RECENT_DECISIONS_MAX_CHARS = 2000
_MANAGED_RECENT_DECISIONS_MAX_ENTRIES = 5


def trim_learnings_for_managed(learnings: str, max_lines: int = _MANAGED_LEARNINGS_MAX_LINES) -> str:
    if not learnings:
        return ""
    lines = learnings.splitlines()
    if len(lines) <= max_lines:
        return learnings
    return "\n".join(lines[-max_lines:])


def trim_recent_decisions_for_managed(
    recent: str,
    max_entries: int = _MANAGED_RECENT_DECISIONS_MAX_ENTRIES,
    max_chars: int = _MANAGED_RECENT_DECISIONS_MAX_CHARS,
) -> str:
    if not recent:
        return ""
    entries = [e for e in recent.split("\n- ") if e.strip()]
    if entries and not entries[0].startswith("-"):
        entries[0] = entries[0].lstrip("- ")
    trimmed = entries[-max_entries:] if len(entries) > max_entries else entries
    text = "\n- ".join(trimmed)
    if trimmed:
        text = "- " + text if not text.startswith("-") else text
    return text[:max_chars]


def parse_atr_pct_from_snapshot(snapshot: str, interval: str = "15m") -> float | None:
    """Extract atr_pct from a market_snapshot routine summary."""
    in_section = False
    for line in snapshot.splitlines():
        if line.startswith("### ") and interval in line:
            in_section = True
            continue
        if in_section and line.startswith("### "):
            in_section = False
        if in_section:
            m = re.search(r"atr_pct:\s*([\d.]+)%", line)
            if m:
                return float(m.group(1)) / 100.0
    # Fallback: any atr_pct line after interval header
    for line in snapshot.splitlines():
        if f"### {interval}" in line or line.strip().startswith(f"### {interval}"):
            in_section = True
        if in_section:
            m = re.search(r"atr_pct:\s*([\d.]+)%", line)
            if m:
                return float(m.group(1)) / 100.0
    return None


def compute_min_sl_fraction(leverage: int, atr_15m_pct: float | None) -> tuple[float, float, float]:
    """Return (min_sl, tight_band, wide_band) as price fractions."""
    lev = max(int(leverage or 1), 1)
    tight = 0.10 / lev
    wide = 0.20 / lev
    if atr_15m_pct and atr_15m_pct > 0:
        noise_floor = min(wide, atr_15m_pct * 1.2)
        min_sl = max(tight, noise_floor)
    else:
        min_sl = tight
    return min_sl, tight, wide


def build_sl_guidance_section(config: dict[str, Any], market_snapshot: str) -> str:
    leverage = max(int(config.get("leverage", 1) or 1), 1)
    atr_pct = parse_atr_pct_from_snapshot(market_snapshot, "15m")
    if atr_pct is None:
        atr_pct = parse_atr_pct_from_snapshot(market_snapshot, "5m")
    min_sl, tight, wide = compute_min_sl_fraction(leverage, atr_pct)
    atr_display = f"{atr_pct * 100:.3f}%" if atr_pct else "n/a"
    prefer_wide = atr_pct is not None and atr_pct > tight
    lines = [
        "[SL GUIDANCE]",
        f"Recommended minimum stop_loss fraction this tick: {min_sl:.6f} "
        f"(noise floor ATR: {atr_display}).",
        f"Allowed band: [{tight:.6f}, {wide:.6f}] (-10% to -20% on margin at {leverage}x).",
    ]
    if prefer_wide:
        lines.append(
            "ATR exceeds tight SL distance — use wide SL (0.20/leverage) or stay FLAT."
        )
    else:
        lines.append(
            "Never use tight SL when ATR > half your SL distance in price terms."
        )
    return "\n".join(lines)


def _parse_tt_direction(summary: str, interval: str) -> str | None:
    for line in summary.splitlines():
        if not line.startswith(f"{interval}:"):
            continue
        if "BULLISH" in line:
            return "BULLISH"
        if "BEARISH" in line:
            return "BEARISH"
        if "NO REGIME" in line:
            return "NO_REGIME"
    return None


def _parse_ema_cross_15m(snapshot: str) -> str | None:
    in_15m = False
    for line in snapshot.splitlines():
        if "### 15m" in line:
            in_15m = True
            continue
        if in_15m and line.startswith("### "):
            break
        if in_15m and "cross:" in line:
            if "BULLISH" in line:
                return "BULLISH"
            if "BEARISH" in line:
                return "BEARISH"
    return None


def _parse_momentum_sign(snapshot: str, label: str) -> int | None:
    m = re.search(rf"momentum_{label}:\s*([+-]?[\d.]+)%", snapshot)
    if not m:
        return None
    val = float(m.group(1))
    if val > 0.05:
        return 1
    if val < -0.05:
        return -1
    return 0


def _direction_opposes(a: str, b: str) -> bool:
    return (
        a in ("BULLISH", "BEARISH")
        and b in ("BULLISH", "BEARISH")
        and a != b
    )


def detect_tt_regime(target_trend: str, market_snapshot: str) -> dict[str, Any]:
    """Detect CONFLICT or ALIGNED regime from core routine summaries."""
    tt_5m = _parse_tt_direction(target_trend, "5m")
    tt_15m = _parse_tt_direction(target_trend, "15m")
    tt_1h = _parse_tt_direction(target_trend, "1h")
    ema_15m = _parse_ema_cross_15m(market_snapshot)
    mom_15 = _parse_momentum_sign(market_snapshot, "15m")
    mom_30 = _parse_momentum_sign(market_snapshot, "30m")

    reasons: list[str] = []
    regime = "NEUTRAL"

    if tt_15m in ("BULLISH", "BEARISH"):
        if tt_5m and tt_1h and _direction_opposes(tt_15m, tt_5m) and _direction_opposes(tt_15m, tt_1h):
            regime = "CONFLICT"
            reasons.append(f"15m TT {tt_15m} vs 5m {tt_5m} and 1h {tt_1h}")

        confirm_votes: list[int] = []
        if ema_15m == "BULLISH":
            confirm_votes.append(1)
        elif ema_15m == "BEARISH":
            confirm_votes.append(-1)
        if mom_15 is not None:
            confirm_votes.append(mom_15)
        if mom_30 is not None:
            confirm_votes.append(mom_30)

        if confirm_votes:
            bullish = sum(1 for v in confirm_votes if v > 0)
            bearish = sum(1 for v in confirm_votes if v < 0)
            confirm_dir = (
                "BULLISH" if bullish > bearish
                else "BEARISH" if bearish > bullish
                else "MIXED"
            )
            if confirm_dir == "MIXED":
                if regime != "CONFLICT":
                    regime = "CONFLICT"
                reasons.append("confirm layer mixed (EMA + momentum)")
            elif _direction_opposes(tt_15m, confirm_dir):
                regime = "CONFLICT"
                reasons.append(f"15m TT {tt_15m} vs confirm layer {confirm_dir}")
        elif regime == "NEUTRAL":
            regime = "ALIGNED"
    elif tt_15m == "NO_REGIME":
        regime = "NEUTRAL"

    return {
        "regime": regime,
        "tt_15m": tt_15m,
        "tt_5m": tt_5m,
        "tt_1h": tt_1h,
        "reasons": reasons,
    }


def build_regime_conflict_section(
    regime_info: dict[str, Any],
    *,
    regime_unchanged: bool = False,
    conflict_streak: int = 0,
) -> str | None:
    if regime_info.get("regime") != "CONFLICT":
        return None
    reasons = "; ".join(regime_info.get("reasons") or ["timeframe disagreement"])
    lines = [
        "[REGIME: CONFLICT]",
        f"Timeframes disagree ({reasons}).",
        "No new entries. No arming. Journal one line: "
        "`FLAT cause=CONFLICT` citing the disagreeing timeframes.",
    ]
    if regime_unchanged and conflict_streak >= 2:
        lines.append(
            "Regime unchanged — do NOT re-derive full thesis; one-line journal only."
        )
    return "\n".join(lines)


def leadup_is_actionable(target_trend: str) -> bool:
    """True when 15m LEAD-UP shows imminent flip with APPROACHING velocity."""
    for line in target_trend.splitlines():
        if "LEAD-UP" not in line:
            continue
        if "APPROACHING" not in line:
            return False
        m = re.search(r"([\d.]+)%\s*to flip", line)
        if m and float(m.group(1)) <= 0.15:
            return True
        if "provisional" in line.lower() and "APPROACHING" in line:
            return True
    return False


def build_armed_entry_reminder(target_trend: str) -> str | None:
    if not leadup_is_actionable(target_trend):
        return None
    return (
        "[ARMED ENTRY REMINDER]\n"
        "LEAD-UP active — arm via manage_armed_entry if confirm layer agrees; "
        "do not market-enter early."
    )


def build_position_rules_section(position_open: bool) -> str | None:
    if not position_open:
        return None
    return "\n".join([
        "[POSITION RULES]",
        "Default: HOLD — triple barrier handles TP/SL automatically.",
        "Discretionary manage_executors(stop) requires ALL of:",
        "  - Confirmed 15m TT flips against your position,",
        "  - Confirm layer agrees (EMA + momentum + book),",
        "  - Journal cites barrier_dist_at_exit from position_health "
        "with outcome=DISCRETIONARY.",
        "5m-only signals, 1m microstructure, or single EMA touch are NEVER sufficient.",
        "If TP distance < 0.15% price: journal HOLD — near TP, barriers active.",
    ])


def read_learnings_bootstrap(agent_dir: Any, max_lines: int = 40) -> str:
    """Last N lines of learnings.md for managed-agent memory bootstrap."""
    from pathlib import Path

    path = Path(agent_dir) / "learnings.md"
    if not path.exists():
        return ""
    lines = path.read_text(encoding="utf-8").splitlines()
    tail = "\n".join(lines[-max_lines:]).strip()
    return tail
