# Composer Brain — dry run experiment 1

Model: cursor-managed (composer-2.5)
Reference: opus_btc_perp_brain/sessions/session_6 (read-only benchmark)

## Purpose

Validate Composer Brain selectivity vs Opus session 6 before any live paper loop.

## Run

1. Deploy Composer Brain with `execution_mode: dry_run` (default in agent.md).
2. Run ~20 ticks over a chop window (weekend-style tape) or replay timing with `frequency_sec: 300`.
3. Compare each tick decision to the nearest Opus session_6 snapshot by tick number.

## Pass criteria

| Metric | Target |
|--------|--------|
| FLAT rate in chop | ~98%+ participation in FLAT (same order of magnitude as Opus s6) |
| CONFLICT handling | Journal `cause=CONFLICT` when Opus did at same regime |
| False entries | Zero `manage_executors(create)` in dry_run |
| Cost per tick | Lower than Opus (Cursor vs Anthropic billing) |

## Comparison method

- Read Opus snapshots: `trading_agents/opus_btc_perp_brain/sessions/session_6/snapshots/snapshot_N.md`
- Read Composer snapshots: `trading_agents/composer_btc_perp_brain/sessions/session_1/snapshots/`
- Do not modify any file under `opus_btc_perp_brain/`

## Notes

- `INSPIRATION_opus_learnings.md` is read-only context copied from Opus at fork time.
- Opus `learnings.md` and `/mnt/memory` history remain untouched for analysis.
