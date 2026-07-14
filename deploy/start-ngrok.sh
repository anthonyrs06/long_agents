#!/usr/bin/env bash
# Manual fallback: tunnel public HTTPS → Condor on WEB_PORT (default 7777).
# Prefer NGROK_AUTO=true in .env so Condor starts ngrok itself — see deploy/ngrok-condor.md
# Usage:
#   ./deploy/start-ngrok.sh
#   NGROK_DOMAIN=your-name.ngrok-free.app ./deploy/start-ngrok.sh
set -euo pipefail

PORT="${WEB_PORT:-7777}"

if ! command -v ngrok >/dev/null 2>&1; then
  echo "ngrok not found. Install: https://ngrok.com/download or brew install ngrok" >&2
  exit 1
fi

echo "Forwarding ngrok → http://127.0.0.1:${PORT}"
echo "Prefer NGROK_AUTO=true so Condor sets WEB_URL automatically."
echo "Verify: curl -s -o /dev/null -w '%{http_code}\\n' -X POST https://<host>/api/v1/webhooks/tradingview/test  # expect 401"

if [[ -n "${NGROK_DOMAIN:-}" ]]; then
  exec ngrok http --url="${NGROK_DOMAIN}" "${PORT}"
fi

exec ngrok http "${PORT}"
