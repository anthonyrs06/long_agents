# TradingView → Condor Webhooks

Deterministic pipeline: TradingView alert → Condor → Hummingbot `position_executor` with take-profit, stop-loss, and trailing stop. Each trade logs raw + Heikin Ashi candles and Target Trend for retros.

## Port requirement (TradingView)

TradingView webhook URLs must use **port 80 or 443** (no `:7777`, `:8088`, etc.).

**Recommended setup (home / laptop):** keep Condor on `WEB_PORT=7777` and expose it with **ngrok** (default) or **Tailscale Funnel** (HTTPS on 443):

```text
TradingView  →  ngrok or Funnel HTTPS :443  →  Condor :7777
```

Helpers: [`deploy/ngrok-condor.md`](../deploy/ngrok-condor.md) · [`deploy/tailscale-funnel.md`](../deploy/tailscale-funnel.md)

### Condor `.env`

```env
WEB_PORT=7777
# Default under launchd: ngrok. Flip explicitly:
# PUBLIC_INGRESS=ngrok
# PUBLIC_INGRESS=funnel
NGROK_AUTO=true
# NGROK_DOMAIN=your-reserved.ngrok-free.app   # recommended for stable TV alerts
```

With auto ingress, Condor sets `WEB_URL` to the public HTTPS base (do **not** put `:7777` in it). Prefer a **reserved** `NGROK_DOMAIN` for ngrok, or Funnel’s stable `*.ts.net` hostname. Re-copy the Webhooks URL into TradingView after any ingress flip — and only after `GET {WEB_URL}/api/v1/webhooks/health/live` returns 200.

### How to get the TradingView URL

1. Open the local UI: `http://127.0.0.1:7777` → **Webhooks** → **Copy webhook URL** (already includes the ngrok HTTPS host).
2. Or read `Public WEB_URL=…` from Condor logs / the Telegram “Condor is online” message after boot.
3. Append `?secret=SECRET` for TradingView.

```text
https://YOUR_NGROK_HOST/api/v1/webhooks/tradingview/STRATEGY_ID?secret=SECRET
```

TradingView cannot set custom headers — put the secret in the query string. Condor also accepts `X-Webhook-Secret` for non-TV clients.

### Local UI vs public tunnel

- Day-to-day UI: `http://127.0.0.1:7777`
- TradingView must use the **ngrok HTTPS** URL from the Webhooks UI
- Free ngrok may show a browser interstitial; API POSTs from TradingView are fine

### Verification

1. Condor up: `curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:7777/` → `200`
2. Logs show `Public WEB_URL=https://…`
3. Public path hits Condor:
   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" \
     -X POST "https://YOUR_NGROK_HOST/api/v1/webhooks/tradingview/test"
   ```
   Expect `401` (missing secret).
4. Webhooks UI copy link uses that host with **no** `:7777`

## Setup (UI)

1. Start Condor (`NGROK_AUTO=true`). Open **Webhooks** at `http://127.0.0.1:7777`.
2. Click **Create strategy**.
3. Configure market, **margin (USD) + leverage** (position = margin × leverage), TP/SL %, trailing activation/delta %, and **On opposite signal** (`close_and_flip` / `block` / `ignore`).
4. Leave **Dry run** on until you have verified alerts end-to-end.
5. Save — **copy the secret immediately** (shown once). Copy the webhook URL (ngrok HTTPS base, **no** `:7777`).
6. In TradingView, create an alert → Webhook URL = the copied URL with `?secret=...`. Put the JSON below in the alert message.

## Alert JSON template

```json
{
  "action": "buy",
  "symbol": "BTCUSD",
  "price": "{{close}}",
  "alert_id": "{{timenow}}",
  "interval": "15"
}
```

| Field | Notes |
|---|---|
| `action` | `buy` / `long` → long; `sell` / `short` → short |
| `symbol` | Stored for audit; pair comes from strategy config |
| `price` | Optional; Condor sizes from live mid when available |
| `alert_id` | Idempotency key — reuse returns the original `request_id` with `duplicate: true` |

## Auth and response contract

```
POST /api/v1/webhooks/tradingview/{strategy_id}
Header: X-Webhook-Secret: <secret>
```

Or: `...?secret=<secret>` (required for TradingView)

JWT is **not** used on this route. Strategy CRUD uses normal Condor JWT under `/api/v1/webhook-strategies`.

### Execution modes (`WEBHOOK_EXECUTION_MODE`)

| Mode | TradingView response | Behavior |
|---|---|---|
| `legacy` | Synchronous `200` with entry result (rollback path) | Old path: Condor awaits Hummingbot before replying |
| `shadow` | `202 Accepted` after durable SQLite insert | Worker processes lifecycle; Hummingbot create/stop side effects are disabled |
| `live` | `202 Accepted` after durable SQLite insert | Worker executes through Hummingbot after readiness gates |

Durable accept body:

```json
{
  "status": "accepted",
  "request_id": "...",
  "duplicate": false,
  "accepted_at": "2026-08-11T12:00:00Z",
  "strategy_id": "tv_btc_15m",
  "execution_mode": "live"
}
```

Auth/validation failures remain synchronous `4xx` and never write the durable inbox. Execution status (queued, retrying, executed, dead-letter) is visible in the Condor Webhooks Activity UI — not in the TradingView HTTP response.

### Cutover to live (permanent)

After canary + a **7-day** stability window (see [deploy/webhook-rollout.md](../deploy/webhook-rollout.md)):

1. Set `WEBHOOK_EXECUTION_MODE=live` permanently.
2. **Freeze legacy JSON writes** for new alerts — in `live`/`shadow`, the durable SQLite inbox is the source of truth; the legacy sync path (and its `trades.jsonl` writes) runs only when mode is `legacy`.
3. Keep historical `trading_agents/webhook_trades/**` files **read-only** for audit/context; do not delete them at cutover.

## Opposite signals

| Policy | Behavior |
|---|---|
| `close_and_flip` (default) | See **flip mode** below |
| `block` | Reject / keep existing trade (legacy HTTP 409; durable path records rejected) |
| `ignore` | No position change |

**Flip mode** (`flip_mode`, default `sequential`) — Hyperliquid is **one-way** (one net per pair):

| Mode | Behavior |
|---|---|
| `sequential` (default) | Stop opposite with reduce-only close (`keep_position=false`), wait until **HL net is flat**, then OPEN the new side. Fail closed on position-fetch error / timeout. If create fails you are flat. |
| `hl_native` | Stop opposite manager only (`keep_position=true`); new OPEN is the flatten/reverse. Faster; a failed create leaves unmanaged HL exposure. |

Do **not** stop-close and OPEN at the same time — that double-fires the one-way slot.

Same-side alerts with `max_open_positions: 1` are no-ops (no pyramiding).

## Trade context (out of band)

**Entry is not blocked on context capture.** Hot path: parse → risk/opposite policy → size → `create_executor`. HA/TT candle fetches and context JSON writes run as a background task afterward (`entry_context` event in the ledger).

Written under `trading_agents/webhook_trades/{strategy_id}/`:

- `trades.jsonl` — entry (sync breadcrumb) / `entry_context` (async) / exit / flip / blocked events
- `contexts/{trade_id}_entry.json` — mid, raw candles, HA candles, Target Trend (raw + HA), optional book/funding
- `contexts/{trade_id}_exit.json` — exit snapshot when the close watcher sees the executor finish

In the Condor **Webhooks** editor, the **Activity** section lists these ledger events (JWT). Refresh manually or wait for the 10-minute UI auto-refresh. The close watcher polls executors every **15 seconds** by default (`WEBHOOK_WATCHER_POLL_SEC`).

## Strategy YAML (storage)

Strategies are stored as `config/webhook_strategies/{strategy_id}.yml` and managed via the UI/API. Example shape:

```yaml
strategy_id: tv_btc_15m
name: BTC 15m TV
server: hummingbot-api
connector_name: hyperliquid_perpetual
trading_pair: BTC-USD
leverage: 20
margin_quote: 1            # collateral in quote USD; position notional = margin × leverage
take_profit: 0.2           # 20% ROI on margin (not 20% BTC move)
stop_loss: 0.4             # 40% ROI on margin
trailing_stop:
  activation_price: 0.1    # arm after ~10% margin ROI
  trailing_delta: 0.025    # trail by ~2.5% margin ROI
on_opposite_signal: close_and_flip
flip_mode: sequential      # default; hl_native = OPEN is the reverse (no wait-flat)
chart_interval: "15"       # TV {{interval}} token: 1, 3, 5, 15, 60, D, …
max_open_positions: 1      # 1 = no same-side pyramid; 2+ = allow adds
cooldown_sec: 900          # default = one bar; also gates flips
enabled: true
dry_run: true
context:
  heikin_ashi: true
  target_trend: true
  candles_raw: [1m, 5m, 15m]
  order_book: true
  funding: true
```

Sizing: set **margin** (quote USD) and **leverage**. Position notional is `margin_quote × leverage` (e.g. $1 margin at 30x → $30 notional). Legacy YAML with `notional_quote` is still loaded as `margin = notional / leverage`.

### Margin ROI barriers

YAML / UI store **% ROI on margin** (`take_profit: 0.2` = 20% of margin). Hummingbot `position_executor` only understands **price / notional %**, so Condor converts at create time:

```text
hb_barrier = ui_margin_roi_fraction / leverage
```

Example: $1 margin, 20×, TP 20% → HB `take_profit = 0.01` (1% price ≈ $0.20 on $20 notional). Changing leverage changes the real price stop even if the UI % stays the same. Already-open executors keep barriers from create time until stop + re-enter.

**Max same-side executors (pyramiding):** `1` ignores further same-side alerts; `2+` allows intentional adds up to N. Legacy open-executor lookup failures fail closed (no false ENTER).

**Chart interval:** set `chart_interval` to the TradingView chart that fires the alert (`1` / `3` / `15` / `60` / `D` / …). The setup JSON uses that value. A payload `interval` that does not match is still executed and tagged `interval_mismatch` in Activity (warn-only).

**Cooldown** defaults to one bar and applies to **ENTER and flips**. Example: `1min_TT_hook` is a 15m alert (`chart_interval: "15"`, `cooldown_sec: 900`) despite the strategy id.

Set `WEBHOOK_EXECUTION_MODE=live` (after a short `shadow` soak) so the SQLite inbox and orphan reconciler run. `legacy` skips both.
Trailing take-profit is not available in Hummingbot — only trailing stop. The Executors chart shows TS activation, an inferred “Trailing armed” state (`net_pnl_pct` vs activation), and an approximate close-trail window.
