# TradingView → Condor Webhooks

Deterministic pipeline: TradingView alert → Condor → Hummingbot `position_executor` with take-profit, stop-loss, and trailing stop. Each trade logs raw + Heikin Ashi candles and Target Trend for retros.

## Port requirement (TradingView)

TradingView webhook URLs must use **port 80 or 443** (no `:7777`, `:8088`, etc.).

**Recommended setup (home / laptop):** keep Condor on `WEB_PORT=7777` and let Condor **auto-start ngrok** (HTTPS on 443):

```text
TradingView  →  ngrok HTTPS :443  →  Condor :7777
```

Helper: [`deploy/ngrok-condor.md`](../deploy/ngrok-condor.md)

### Condor `.env`

```env
WEB_PORT=7777
NGROK_AUTO=true
# NGROK_DOMAIN=your-reserved.ngrok-free.app   # recommended for stable TV alerts
```

With `NGROK_AUTO=true`, Condor starts ngrok on launch, sets `WEB_URL` to the tunnel HTTPS base (do **not** put `:7777` in it), and stops ngrok on shutdown. You do not need to edit `WEB_URL` each session.

Prefer a **reserved** `NGROK_DOMAIN` so TradingView alerts keep working across restarts. Ephemeral free URLs change every Condor start — re-copy from the Webhooks UI into TradingView when that happens.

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
| `alert_id` | Idempotency key — reuse causes `status: duplicate` |

## Auth

```
POST /api/v1/webhooks/tradingview/{strategy_id}
Header: X-Webhook-Secret: <secret>
```

Or: `...?secret=<secret>` (required for TradingView)

JWT is **not** used on this route. Strategy CRUD uses normal Condor JWT under `/api/v1/webhook-strategies`.

## Opposite signals

| Policy | Behavior |
|---|---|
| `close_and_flip` (default) | Stop open executor for this strategy, then enter the new side |
| `block` | HTTP 409 — keep existing trade |
| `ignore` | HTTP 200 — no position change |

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
leverage: 10
margin_quote: 10          # collateral in quote USD; position notional = margin × leverage
take_profit: 0.02
stop_loss: 0.01
trailing_stop:
  activation_price: 0.015
  trailing_delta: 0.005
on_opposite_signal: close_and_flip
max_open_positions: 1
cooldown_sec: 300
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

Trailing take-profit is not available in Hummingbot — only trailing stop.
