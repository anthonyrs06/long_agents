# Composer Brain — session 1 (paper)

## Prerequisites

- Dry run experiment 1 pass criteria met (see `dry_runs/experiment_1.md`).
- `CURSOR_API_KEY` set in the Condor environment.
- Opus Brain continues independently — do not share state.

## Rollout

1. **dry_run loop** — 1–2 hours, confirm FLAT/selectivity matches Opus chop behavior.
2. **loop paper** — set `execution_mode: loop` in session config with same `risk_limits` as Opus.
3. **controller_id** — `composer_btc_perp_brain_1` (isolated from `opus_btc_perp_brain_*`).

## Session config template

```yaml
agent_key: cursor-managed
model: composer-2.5
managed_agent_name: Composer Brain
execution_mode: dry_run  # switch to loop after dry-run gate
frequency_sec: 300
margin_quote: 1000
leverage: 30
total_amount_quote: 1000
core_routines:
  - name: market_snapshot
    config:
      summary_bars: 10
      raw_bars: 4
  - target_trend
  - name: position_health
    when: position_open
risk_limits:
  max_open_executors: 1
  max_drawdown_pct: 20
```

## Success metrics

- No accidental trades during chop weekends.
- Cost/tick below Opus session 6 average.
- Memory files under `memory/` updated after any closed position.
