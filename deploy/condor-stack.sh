#!/usr/bin/env bash
# Single-command launcher for the full Condor + Hummingbot API trading stack.
#
# Usage:
#   condor-stack [up|restart|status|stop|rebuild|logs [condor|hb]|help]
#
# Order of operations on up/restart:
#   1. Docker Desktop daemon (auto-launched in background if stopped)
#   2. Hummingbot API compose stack (waits until :8000 answers)
#   3. Condor launchd service com.condor.app (waits until webhook /ready == 200)
set -euo pipefail

resolve_script_dir() {
  local src="$1"
  while [[ -L "$src" ]]; do
    local dir
    dir="$(cd -P "$(dirname "$src")" && pwd)"
    src="$(readlink "$src")"
    [[ "$src" != /* ]] && src="$dir/$src"
  done
  cd -P "$(dirname "$src")" && pwd
}

SCRIPT_DIR="$(resolve_script_dir "$0")"
CONDOR_REPO_DIR="${CONDOR_REPO_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
HB_API_DIR="${HB_API_DIR:-$(cd "$CONDOR_REPO_DIR/.." && pwd)/hummingbot-api}"
HB_COMPOSE="${HB_API_DIR}/docker-compose.yml"
CONDOR_LABEL="${CONDOR_LABEL:-com.condor.app}"
CONDOR_PLIST="${CONDOR_PLIST:-${HOME}/Library/LaunchAgents/${CONDOR_LABEL}.plist}"
HB_PORT="${HB_PORT:-8000}"
CONDOR_PORT="${CONDOR_PORT:-7777}"
UID_NUM="$(id -u)"

DOCKER_TIMEOUT="${CONDOR_STACK_TIMEOUT:-90}"
HB_TIMEOUT="${CONDOR_STACK_TIMEOUT:-60}"
CONDOR_TIMEOUT="${CONDOR_STACK_TIMEOUT:-45}"

usage() {
  cat <<'EOF'
condor-stack — manage Docker + Hummingbot API + Condor (launchd) together

Commands:
  up                Start Docker (if needed), Hummingbot API (:8000), and Condor (:7777)
  restart           Restart Hummingbot API and Condor in order, wait until webhook-ready
  rebuild           Rebuild frontend/dist, then restart the stack
  status            Show health and clickable browser links for Condor, webhooks, and HB API
  open [webhooks]   Open Condor dashboard (or Webhooks page) in your default browser
  stop              Stop Condor (launchd) and Hummingbot API containers
  logs [condor|hb]  Tail Condor rotating log (default) or hummingbot-api container logs
  help              Show this help
EOF
}

ensure_docker() {
  if docker info >/dev/null 2>&1; then
    echo "[ok] Docker daemon is running"
    return 0
  fi
  echo "[..] Starting Docker Desktop..."
  open -g -a Docker
  local i
  for ((i = 1; i <= DOCKER_TIMEOUT; i++)); do
    if docker info >/dev/null 2>&1; then
      echo "[ok] Docker daemon ready (${i}s)"
      return 0
    fi
    sleep 1
  done
  echo "[err] Docker daemon did not become ready within ${DOCKER_TIMEOUT}s" >&2
  return 1
}

wait_for_hb() {
  local i
  for ((i = 1; i <= HB_TIMEOUT; i++)); do
    if curl -sf -m 2 "http://127.0.0.1:${HB_PORT}/docs" >/dev/null 2>&1; then
      echo "[ok] Hummingbot API ready on :${HB_PORT} (${i}s)"
      return 0
    fi
    sleep 1
  done
  echo "[err] Hummingbot API did not respond on :${HB_PORT} within ${HB_TIMEOUT}s" >&2
  return 1
}

ensure_hb_up() {
  [[ -f "$HB_COMPOSE" ]] || {
    echo "[err] Missing compose file: $HB_COMPOSE" >&2
    return 1
  }
  echo "[..] Bringing up Hummingbot API stack ($HB_API_DIR)..."
  docker compose -f "$HB_COMPOSE" up -d
  wait_for_hb
}

restart_hb() {
  [[ -f "$HB_COMPOSE" ]] || {
    echo "[err] Missing compose file: $HB_COMPOSE" >&2
    return 1
  }
  echo "[..] Restarting Hummingbot API stack ($HB_API_DIR)..."
  docker compose -f "$HB_COMPOSE" up -d
  docker compose -f "$HB_COMPOSE" restart hummingbot-api
  wait_for_hb
}

condor_is_loaded() {
  launchctl list 2>/dev/null | grep -q "[[:space:]]${CONDOR_LABEL}$"
}

kickstart_condor() {
  if ! condor_is_loaded; then
    [[ -f "$CONDOR_PLIST" ]] || {
      echo "[err] Missing LaunchAgent plist: $CONDOR_PLIST" >&2
      return 1
    }
    echo "[..] Loading LaunchAgent ${CONDOR_LABEL}..."
    launchctl bootstrap "gui/${UID_NUM}" "$CONDOR_PLIST" 2>/dev/null || true
  fi
  echo "[..] Kickstarting ${CONDOR_LABEL}..."
  launchctl kickstart -k "gui/${UID_NUM}/${CONDOR_LABEL}"
}

wait_for_condor_ready() {
  local i body
  for ((i = 1; i <= CONDOR_TIMEOUT; i++)); do
    if body="$(curl -sf -m 2 "http://127.0.0.1:${CONDOR_PORT}/api/v1/webhooks/health/ready" 2>/dev/null)"; then
      echo "[ok] Condor webhook-ready on :${CONDOR_PORT} (${i}s)"
      return 0
    fi
    sleep 1
  done
  echo "[err] Condor did not pass /api/v1/webhooks/health/ready within ${CONDOR_TIMEOUT}s" >&2
  curl -s -m 2 "http://127.0.0.1:${CONDOR_PORT}/api/v1/webhooks/health/ready" >&2 || true
  echo "" >&2
  return 1
}

cmd_status() {
  local rc=0
  if docker info >/dev/null 2>&1; then
    echo "Docker:          UP"
  else
    echo "Docker:          DOWN"
    rc=1
  fi

  if curl -sf -m 2 "http://127.0.0.1:${HB_PORT}/docs" >/dev/null 2>&1; then
    echo "Hummingbot API:  UP (http://127.0.0.1:${HB_PORT})"
  else
    echo "Hummingbot API:  DOWN (http://127.0.0.1:${HB_PORT})"
    rc=1
  fi

  local pid=""
  pid="$(launchctl list 2>/dev/null | awk -v lbl="$CONDOR_LABEL" '$3 == lbl {print $1}')"
  if [[ -n "$pid" && "$pid" != "-" ]]; then
    echo "Condor launchd:  UP (${CONDOR_LABEL}, pid=${pid})"
  else
    echo "Condor launchd:  DOWN (${CONDOR_LABEL})"
    rc=1
  fi

  local ready_body=""
  if ready_body="$(curl -sf -m 2 "http://127.0.0.1:${CONDOR_PORT}/api/v1/webhooks/health/ready" 2>/dev/null)"; then
    echo "Webhook Ready:   READY ${ready_body}"
  else
    ready_body="$(curl -s -m 2 "http://127.0.0.1:${CONDOR_PORT}/api/v1/webhooks/health/ready" 2>/dev/null || echo 'unreachable')"
    echo "Webhook Ready:   NOT_READY (${ready_body})"
    rc=1
  fi

  local funnel_url=""
  if command -v tailscale >/dev/null 2>&1; then
    funnel_url="$(tailscale funnel status 2>/dev/null | grep -oE 'https://[^[:space:]]+' | head -n 1 || true)"
    if [[ -n "$funnel_url" ]]; then
      echo "Public Ingress:  ${funnel_url}"
    else
      echo "Public Ingress:  off"
    fi
  fi

  echo ""
  echo "Links (Cmd+Click to open):"
  echo "  Condor App:      http://127.0.0.1:${CONDOR_PORT}"
  echo "  Webhooks UI:     http://127.0.0.1:${CONDOR_PORT}/webhooks"
  if [[ -n "$funnel_url" ]]; then
    echo "  Public App:      ${funnel_url}"
    echo "  Public Webhooks: ${funnel_url}/webhooks"
  fi
  echo "  Hummingbot API:  http://127.0.0.1:${HB_PORT}/docs"

  return "$rc"
}

cmd_open() {
  local page="${1:-}"
  local url="http://127.0.0.1:${CONDOR_PORT}"
  if [[ "$page" == "webhooks" ]]; then
    url="${url}/webhooks"
  elif [[ "$page" == "hb" || "$page" == "hummingbot" ]]; then
    url="http://127.0.0.1:${HB_PORT}/docs"
  fi
  open "$url"
  echo "Opened ${url}"
}

cmd_up() {
  ensure_docker
  ensure_hb_up
  kickstart_condor
  wait_for_condor_ready
  echo ""
  cmd_status
}

cmd_restart() {
  ensure_docker
  restart_hb
  kickstart_condor
  wait_for_condor_ready
  echo ""
  cmd_status
}

cmd_rebuild() {
  echo "[..] Building frontend/dist..."
  npm --prefix "${CONDOR_REPO_DIR}/frontend" run build
  cmd_restart
}

cmd_stop() {
  echo "[..] Stopping ${CONDOR_LABEL}..."
  launchctl bootout "gui/${UID_NUM}/${CONDOR_LABEL}" 2>/dev/null || true
  if docker info >/dev/null 2>&1 && [[ -f "$HB_COMPOSE" ]]; then
    echo "[..] Stopping Hummingbot API containers..."
    docker compose -f "$HB_COMPOSE" stop
  fi
  echo "[ok] Stack stopped"
}

cmd_logs() {
  local target="${1:-condor}"
  case "$target" in
    condor)
      local log_file="${CONDOR_REPO_DIR}/logs/condor.log"
      [[ -f "$log_file" ]] || log_file="${HOME}/Library/Logs/condor/stderr.log"
      exec tail -f -n 80 "$log_file"
      ;;
    hb|hummingbot)
      exec docker compose -f "$HB_COMPOSE" logs -f --tail=100 hummingbot-api
      ;;
    *)
      echo "Unknown logs target: $target (use 'condor' or 'hb')" >&2
      return 2
      ;;
  esac
}

CMD="${1:-up}"
shift || true

case "$CMD" in
  up|start)    cmd_up "$@" ;;
  restart)     cmd_restart "$@" ;;
  rebuild)     cmd_rebuild "$@" ;;
  status)      cmd_status "$@" ;;
  open)        cmd_open "$@" ;;
  stop|down)   cmd_stop "$@" ;;
  logs)        cmd_logs "$@" ;;
  help|-h|--help) usage ;;
  *)
    echo "Unknown command: $CMD" >&2
    usage >&2
    exit 2
    ;;
esac
