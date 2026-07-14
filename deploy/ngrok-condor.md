# ngrok → Condor (TradingView webhooks)

TradingView needs a public URL on port **80 or 443**. On a home Mac, Condor can auto-start ngrok:

```text
TradingView  →  ngrok HTTPS :443  →  localhost:7777
```

## Prerequisites (one-time)

1. Install ngrok: https://ngrok.com/download (or `brew install ngrok`)
2. Auth: `ngrok config add-authtoken YOUR_TOKEN`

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

Logs: `~/Library/Logs/condor/stdout.log` and `stderr.log`.

[`deploy/run-condor.sh`](run-condor.sh) starts Condor with **caffeinate on by default** (blocks idle sleep). Opt out: `CONDOR_CAFFEINATE=false`.

## Auto mode (`.env`)

```env
WEB_PORT=7777
NGROK_AUTO=true
# NGROK_DOMAIN=your-reserved.ngrok-free.app
# CONDOR_CAFFEINATE=false   # only if you want idle sleep allowed
```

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

## Cleanup note (old nginx path)

```bash
nginx -s stop   # or: sudo nginx -s stop
rm -f /opt/homebrew/etc/nginx/servers/condor.conf
```

Condor does not require nginx.
