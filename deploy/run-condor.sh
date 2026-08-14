#!/usr/bin/env bash
# Run Condor for TradingView / local use. Used by launchd and manual starts.
# caffeinate is ON by default (idle sleep would drop ngrok). Opt out:
#   CONDOR_CAFFEINATE=false ./deploy/run-condor.sh
#
# Logs (launchd): ~/Library/Logs/condor/stdout.log and stderr.log
# Rotate with newsyslog or an external tool — launchd does not rotate them.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# Prefer project uv / python on PATH after brew/uv install
export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME}/.local/bin:${PATH}"

# Ensure launchd / manual log directory exists (safe no-op if already present)
mkdir -p "${HOME}/Library/Logs/condor"

CAFFEINATE_ON=1
case "${CONDOR_CAFFEINATE:-true}" in
  0|false|FALSE|no|NO|off|OFF) CAFFEINATE_ON=0 ;;
esac

if [[ "$CAFFEINATE_ON" -eq 1 ]] && command -v caffeinate >/dev/null 2>&1; then
  echo "Starting Condor with caffeinate (set CONDOR_CAFFEINATE=false to disable)"
  exec caffeinate -dims uv run python main.py
fi

if [[ "$CAFFEINATE_ON" -eq 1 ]]; then
  echo "warning: caffeinate not found; starting without it" >&2
fi

exec uv run python main.py
