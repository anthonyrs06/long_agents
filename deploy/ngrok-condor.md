# ngrok → Condor (TradingView webhooks)

TradingView needs a public URL on port **80 or 443**. On a home Mac, Condor can auto-start ngrok (default) or Tailscale Funnel:

```text
TradingView  →  ngrok HTTPS :443  →  localhost:7777
```

Funnel alternative: [`deploy/tailscale-funnel.md`](tailscale-funnel.md) (`PUBLIC_INGRESS=funnel`).

## Prerequisites (one-time)

1. Install ngrok: https://ngrok.com/download (or `brew install ngrok`)
2. Auth: `ngrok config add-authtoken YOUR_TOKEN`
3. **Reserved domain (required for unattended TradingView):** claim a domain in the ngrok dashboard and set `NGROK_DOMAIN` in `.env`. Without it, auto-ngrok refuses to start (unless you opt into ephemeral URLs — see below).

## Recommended: launchd (survives Cursor)

Running Condor from a Cursor/agent shell often dies when that session ends → `ERR_NGROK_3200` (tunnel offline). Prefer a LaunchAgent:

```bash
mkdir -p ~/Library/Logs/condor
REPO="$(cd "$(dirname "$0")/.." && pwd)"   # or set absolute path to this repo
sed -e "s|REPO_ROOT|${REPO}|g" -e "s|HOME|${HOME}|g" \
  deploy/com.condor.app.plist.template > ~/Library/LaunchAgents/com.condor.app.plist
chmod +x deploy/run-condor.sh
# Stop any manual Condor first (port 7777), then:
launchctl load ~/Library/LaunchAgents/com.condor.app.plist
```

Stop:

```bash
launchctl unload ~/Library/LaunchAgents/com.condor.app.plist
```

Logs: `~/Library/Logs/condor/stdout.log` and `stderr.log`. Rotate with **newsyslog** or an external tool (launchd does not rotate them).

[`deploy/run-condor.sh`](run-condor.sh) starts Condor with **caffeinate on by default** (blocks idle sleep). Opt out: `CONDOR_CAFFEINATE=false`.

The LaunchAgent sets `NGROK_AUTO=true`, `CONDOR_DEV_RELOAD=false`, and `ThrottleInterval=30`.

## Auto mode (`.env`)

```env
WEB_PORT=7777
NGROK_AUTO=true
NGROK_DOMAIN=your-reserved.ngrok-free.app   # required for unattended TradingView
# NGROK_ALLOW_EPHEMERAL=true                 # debug only — loud warning; URLs change
CONDOR_DEV_RELOAD=false                      # production/launchd: keep uvicorn reload off
# WEBHOOK_EXECUTION_MODE=live                 # legacy | shadow | live — see docs/tradingview-webhooks.md
# CONDOR_CAFFEINATE=false                    # only if you want idle sleep allowed
```

### Reserved domain vs ephemeral

| Mode | Env | TradingView |
|------|-----|-------------|
| **Production / unattended** | `NGROK_DOMAIN=<reserved>` | Paste webhook URL once; survives reconnects |
| **Ephemeral (debug)** | `NGROK_ALLOW_EPHEMERAL=true` (no domain) | URL may change after restart — re-copy from Webhooks UI |

`WEBHOOK_EXECUTION_MODE` (`legacy` / `shadow` / `live`) controls how TradingView alerts are accepted and executed — see [docs/tradingview-webhooks.md](../docs/tradingview-webhooks.md). Pair a stable public URL (`NGROK_DOMAIN`) with your preferred mode for reliable unattended alerts.

Manual foreground (also uses caffeinate by default):

```bash
./deploy/run-condor.sh
# or: uv run python main.py   # no caffeinate unless you wrap it
```

Condor starts ngrok, sets `WEB_URL`, and runs a **watchdog every 30s**: if the tunnel dies while Condor is up, ngrok restarts and `WEB_URL` is refreshed (Telegram notice when possible).

**TradingView URL:** `http://127.0.0.1:7777` → Webhooks → Copy webhook URL.

With a reserved `NGROK_DOMAIN`, paste into TradingView once. Ephemeral URLs may change after a reconnect — re-copy from the UI if needed.

## ERR_NGROK_3200

Means the ngrok **agent is offline** (Condor/ngrok not running, or Mac slept / process killed). Fix: start Condor again (prefer launchd). Watchdog only helps if Condor itself is still alive.

## Manual fallback (debug)

```bash
ngrok http 7777
# or: ./deploy/start-ngrok.sh
# reserved: NGROK_DOMAIN=your-name.ngrok-free.app ./deploy/start-ngrok.sh
```

Then set `WEB_URL=https://YOUR_NGROK_HOST` and restart Condor (with `NGROK_AUTO` off).

## Verify

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:7777/
curl -s -o /dev/null -w "%{http_code}\n" \
  -X POST "https://YOUR_NGROK_HOST/api/v1/webhooks/tradingview/test"
# expect 200 then 401
```

### Public health probe

Probe the public URL (ngrok / `WEB_URL`) liveness endpoint — expect HTTP **200**:

```bash
curl -s -o /dev/null -w "%{http_code}\n" \
  "${WEB_URL}/api/v1/webhooks/health/live"
# or Python: from utils.public_probe import probe_public_health
# probe_public_health(os.environ["WEB_URL"])
```

Readiness (SQLite + worker heartbeat + reconcile) is at `/api/v1/webhooks/health/ready` (may return `503` when not ready).

## Webhook SQLite backup & restore

Durable inbox DB (default under `trading_agents/webhook_trades/webhooks.db`). Set `WEBHOOK_BACKUP_DEST` to a local directory.

| Target | Cadence | Notes |
|--------|---------|--------|
| Local backup | **Hourly** (`WEBHOOK_BACKUP_INTERVAL_SEC=3600`) | Timestamped copy via online SQLite backup API |
| Off-machine copy | **Daily** | Copy `WEBHOOK_BACKUP_DEST` to another host/disk/cloud |
| RPO | **1 hour** | At most ~1h of accepted alerts may be lost if local disk fails between backups |
| RTO | **30 minutes** | Restore verified backup into place, restart Condor, confirm `/health/ready` |

### Manual backup / verify

```bash
uv run python - <<'PY'
from pathlib import Path
from condor.webhook.repository import WebhookRepository
from condor.webhook.backup import run_backup, verify_backup
from condor.webhook.config import load_webhook_settings

settings = load_webhook_settings()
dest = Path(settings.backup_dest or "/tmp/webhook-backups")
repo = WebhookRepository()
repo.open()
try:
    path = run_backup(repo, dest)
    assert verify_backup(path), "integrity_check failed"
    print("ok", path)
finally:
    repo.close()
PY
```

### Restore drill

1. Stop Condor (or ensure no writers).
2. Copy a verified backup over the live `webhooks.db` path (keep the previous file aside).
3. Start Condor; confirm `GET /api/v1/webhooks/health/ready` is `200`.
4. Spot-check Activity / queue-status for the canary strategy.

Rollout / cutover: [webhook-rollout.md](webhook-rollout.md).

## Cleanup note (old nginx path)

```bash
nginx -s stop   # or: sudo nginx -s stop
rm -f /opt/homebrew/etc/nginx/servers/condor.conf
```

Condor does not require nginx.
