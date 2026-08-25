# Webhook durable inbox — rollout & cutover

Controls execution via `WEBHOOK_EXECUTION_MODE` (`legacy` | `shadow` | `live`). See [docs/tradingview-webhooks.md](../docs/tradingview-webhooks.md).

## Canary checklist

Promote only after each gate passes. Prefer a **low-notional** strategy for the canary.

| Step | Mode | Gate |
|------|------|------|
| 1 | `legacy` → `shadow` | Ingress returns `202`; Activity shows alert lifecycle; Hummingbot create/stop count stays **0** for canary alerts |
| 2 | `shadow` soak | ≥ **48h** low-notional canary with no unexplained dead-letters / reconcile pile-up |
| 3 | `shadow` → `live` | Ready probe green; queue age healthy; manual retry path verified on a test dead-letter |
| 4 | `live` soak | **7-day** stability (no double-creates, no growing dead-letter backlog, backups verifying) |
| 5 | Cutover | Set `WEBHOOK_EXECUTION_MODE=live` permanently (see below) |
| Rollback | `live`/`shadow` → `legacy` | Immediate: set mode to `legacy` and restart Condor; TradingView gets sync `200` again |

### Rollback notes

- Rollback to `legacy` does **not** delete SQLite history; Activity may still merge SQLite rows when present.
- After rollback, stop any canary that was live-sizing until you re-enter shadow/live deliberately.

## Cutover (T-13)

After canary + **7-day** live window:

1. Set `WEBHOOK_EXECUTION_MODE=live` permanently in `.env` / LaunchAgent environment.
2. **Freeze legacy JSON writes** for new alerts:
   - In `live` (and `shadow`), the durable path is SQLite — the worker/inbox is source of truth.
   - The legacy synchronous path (and its `trades.jsonl` ledger writes) remains only when mode is `legacy`.
   - Do not flip back to `legacy` for routine ops after cutover; keep it as an emergency rollback only.
3. Keep historical files under `trading_agents/webhook_trades/` **read-only** for audit/context:
   - Existing `trades.jsonl` and `contexts/` remain readable by Activity merge / context UI.
   - Do not delete them as part of cutover; treat them as archival.

## Ops probes

- Liveness (public): `GET /api/v1/webhooks/health/live` → `200`
- Readiness (public): `GET /api/v1/webhooks/health/ready` → `200` when SQLite + worker heartbeat + reconcile OK
- Helper: `utils.public_probe.probe_public_health(WEB_URL)`
- Backups: see [ngrok-condor.md](ngrok-condor.md#webhook-sqlite-backup--fix)

## Active executors vs Hyperliquid positions

Hummingbot **Active** managers are not the same as exchange positions:

- Hyperliquid nets long/short size into **one** BTC-USD position (or flat). Hedge mode is not supported.
- Condor may still show **N Active** `position_executor` rows for the same controller if opposite alerts failed to flip, or after a trail/close netted the book out from under sibling managers.
- Opposite TV alerts must produce a ledger `flip_close` (legacy) / stop-then-create (durable) — **not** another bare `entry` while Actives exist.
- **Flip mode (default `sequential`)**: stop the opposite manager with `keep_position=false` (reduce-only close), wait until **Hyperliquid net is flat** via `POST /trading/positions`, then create the new OPEN. Position-fetch errors fail closed (no opposite create). If create fails you are flat — no unmanaged position. Never stop-close and OPEN at the same time — that double-fires the one-way slot and produces stuck hedges / `FAILED` closes.
- **Flip mode `hl_native` (faster)**: stop the opposite manager with `keep_position=true` (cancel TP/SL only), then create the new OPEN immediately — that order is the flatten/reverse on one-way HL. A failed create leaves unmanaged HL exposure briefly.
- Hummingbot returns live sides as `BUY`/`SELL`; Condor must parse those (not only ints `1`/`2`) or every opposite alert silently ENTERs.
- The reconciler stops excess Actives when exchange net is known:
  - HL flat + mixed BUY/SELL (fresh) → keep newest, stop older as `stuck_hedge` (`keep_position=true`)
  - HL flat + same-side or stale hedge → stop all as `hl_flat` (`keep_position=true`)
  - Opposite-side Active vs HL net → stop opposite (oldest first, `keep_position=false`)
  - Same-side count > `max_open_positions` → stop oldest excess (`keep_position=false`)
  - Position-fetch **errors must raise** — never treat an empty list from a failed fetch as flat.
- **Hummingbot `controller_id`**: durable create must pass the strategy controller as a **top-level** `create_executor` kwarg (not only inside `executor_config`). Listing by `tv_webhook_*` misses managers tagged `main`, which used to false-vanish the binding and skip the next flip.
- **Vanish only after GET-by-id**: if a binding is missing from a controller-filtered list, probe `get_executor(id)`. Still running → keep the binding. Confirmed gone → `vanished`. GET error → skip (fail-closed). Orphan planning unions listed Actives with open bindings so `main` ghosts are visible.

### Smoke checklist (executor management)

1. Pause TradingView for the strategy under test.
2. Confirm HL position count via Hummingbot `POST /trading/positions` (or Condor Positions).
3. Confirm Active count on Executors for `tv_webhook_<strategy_id>`.
4. Send (or wait for) an **opposite** alert → expect `flip_close` in `trades.jsonl` (legacy) and Active count ≤ `max_open_positions` aligned with HL side. With default `sequential`, the new side opens only after HL is flat; with `hl_native`, immediately after the old manager is held.
5. If HL is flat with Active > 0 and `WEBHOOK_EXECUTION_MODE` is `shadow`/`live`, wait one full reconcile (~60s) or restart Condor → orphans should stop with `keep_position=true` when flat; ledger may show `orphan_stop`. In `legacy`, stop excess Actives manually (`keep_position=true` when HL is already flat).
6. Executors table: PnL% shows `live / TP x.xx%` (HB price%); detail also shows margin-ROI equivalent when leverage is present.
7. Example: UI TP 20% @ 20× → HB `take_profit=0.01` (1% price). Table `+0.20%` has **not** hit TP.

## Margin ROI barriers — inventory & smoke cutover

YAML / UI store **% ROI on margin**. Condor converts to Hummingbot price% at create: `hb = ui / leverage`. See [docs/tradingview-webhooks.md](../docs/tradingview-webhooks.md#margin-roi-barriers).

### Live strategy inventory (ack)

| Strategy | Margin ROI barriers | Notes |
|----------|---------------------|-------|
| `1min_TT_hook` | TP 0.2 / SL 0.4 / trail 0.1 / 0.025 @ 20× | Already margin-scale — leave as-is |
| `15min_TT_hook` | TP 0.2 / SL 0.6 / trail 0.1 / 0.025 @ 30× | Already margin-scale — leave as-is |

Do **not** treat form/docs examples that used to look like `0.02`/`0.01` as price% after this change — those defaults are retuned to margin-ROI.

### Smoke checklist (before resuming TV)

1. Confirm `WEBHOOK_EXECUTION_MODE` (`legacy` | `shadow` | `live`).
2. Pause TradingView alerts or use `dry_run`.
3. Restart Condor with barrier conversion + legacy fail-closed.
4. Smoke-create one executor; assert HB `triple_barrier_config` equals `ui_fraction / leverage` (e.g. TP 0.2 @ 20× → `0.01`).
5. Open Executors detail chart: TS Activation line + trail window visible; badge shows waiting/armed.
6. Resume TV.
7. **Rollback:** revert code + restart Condor. Open executors created under new semantics keep new barriers until stopped.

Optional: set max same-side to `2` only if intentional pyramids wanted; stop any accidental dual open executors manually.
