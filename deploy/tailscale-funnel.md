# Tailscale Funnel → Condor (TradingView webhooks)

TradingView needs a public URL on port **443**. Condor can auto-start **Tailscale Funnel** instead of (or as a flip from) ngrok:

```text
TradingView  →  Funnel HTTPS :443 (*.ts.net)  →  localhost:7777
```

Regular Tailscale / MagicDNS is **not** enough — TradingView’s servers are not on your tailnet. Only **Funnel** is public.

ngrok remains the default. Funnel is opt-in via `PUBLIC_INGRESS=funnel`. See also [`deploy/ngrok-condor.md`](ngrok-condor.md).

## Prerequisites (one-time)

1. Install Tailscale (App Store or Standalone): https://tailscale.com/download
2. Sign in; confirm `tailscale status` shows `BackendState: Running`
3. **Enable Funnel on the node** (browser approve once):

   ```bash
   # CLI is either on PATH or:
   # /Applications/Tailscale.app/Contents/MacOS/Tailscale
   tailscale funnel 7777
   ```

   Approve MagicDNS / HTTPS certs / `funnel` ACL when prompted. Then:

   ```bash
   tailscale funnel reset
   ```

   Condor will re-enable with `--bg` on boot.

4. Binary discovery: Condor looks at `PATH`, then
   `/Applications/Tailscale.app/Contents/MacOS/Tailscale`
   (launchd `PATH` often omits the `.app` bundle).

## Flip to Funnel (launchd-safe)

The LaunchAgent injects `NGROK_AUTO=true`. Setting only `FUNNEL_AUTO=true` in `.env`
**without** `PUBLIC_INGRESS` will **error on every start**. Always flip with:

```env
PUBLIC_INGRESS=funnel
# optional: FUNNEL_PROBE_TIMEOUT_SEC=600   # first-enable DNS can take ~10 min
```

Restart Condor (launchd):

```bash
launchctl kickstart -k gui/$(id -u)/com.condor.app
```

### Do not paste into TradingView until the public gate passes

1. Logs show `Public WEB_URL=https://….ts.net (ingress=funnel)`
2. Local readiness: `curl -sf http://127.0.0.1:7777/api/v1/webhooks/health/ready`
3. **GATE — public probe must be 200:**

   ```bash
   curl -sf "$WEB_URL/api/v1/webhooks/health/live"
   ```

   On first enable, Funnel DNS can take up to ~10 minutes. Retry; do **not** paste a failing URL into TradingView.

4. Optional route smoke (expect **401** without secret — proves TV can reach the path):

   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" \
     -X POST "$WEB_URL/api/v1/webhooks/tradingview/test"
   ```

5. Only then: Webhooks UI → copy URL (includes `?secret=`) → paste into TradingView.

## Flip back to ngrok

```env
PUBLIC_INGRESS=ngrok
```

Restart Condor → wait for **public** ngrok `health/live` 200 → re-paste the ngrok URL into TradingView.

## Serve vs Funnel

Do not run `tailscale serve` on the same port Condor uses. Last command wins
(Serve = private tailnet only; Funnel = public). Condor resets a wrong-port
Funnel config before `--bg`.

## Threat model (short)

- `*.ts.net` Funnel URLs are a **stable public hole** to your Mac’s `:7777`
- Auth remains the webhook `secret` query param — rotate it if a URL leaks
- Canary / small size only until you trust the path
- SPOF: Mac sleep (caffeinate default), Tailscale down, Condor crash
  (Funnel config lives in the Tailscale daemon until `funnel reset`; Condor
  resets on clean shutdown and reconciles on start)

## Lifecycle (what Condor does)

| Phase | Behavior |
| --- | --- |
| Start | After local `/health/live` is up → `tailscale funnel --bg WEB_PORT` → parse `funnel status --json` → set `WEB_URL` → public probe |
| Watchdog | Every 30s; reset+`--bg` if unhealthy; Telegram “public ingress reconnected” |
| Stop | Cancel watchdog → `tailscale funnel reset` → stop uvicorn |

## Env reference

```env
# Prefer explicit flip under launchd:
PUBLIC_INGRESS=funnel   # ngrok | funnel | none

# Legacy autos (only when PUBLIC_INGRESS unset). Both true → boot error.
# NGROK_AUTO=true
# FUNNEL_AUTO=true

# First Funnel DNS can be slow:
# FUNNEL_PROBE_TIMEOUT_SEC=600
```
