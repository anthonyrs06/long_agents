"""Auto-start Tailscale Funnel and inject WEB_URL for TradingView reachability."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import time
from typing import Any

logger = logging.getLogger(__name__)

_APP_STORE_TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
_TRUTHY = ("1", "true", "yes", "on")


def _truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def _auto_enabled() -> bool:
    """True when Funnel should auto-start via FUNNEL_AUTO (legacy path)."""
    return _truthy_env("FUNNEL_AUTO")


def find_tailscale_binary() -> str | None:
    """Locate the Tailscale CLI (PATH, then macOS App Store / Standalone .app)."""
    which = shutil.which("tailscale")
    if which:
        return which
    if os.path.isfile(_APP_STORE_TAILSCALE) and os.access(_APP_STORE_TAILSCALE, os.X_OK):
        return _APP_STORE_TAILSCALE
    return None


def require_tailscale_binary() -> str:
    binary = find_tailscale_binary()
    if binary:
        return binary
    raise RuntimeError(
        "tailscale CLI not found. Install Tailscale "
        "(https://tailscale.com/download) or ensure "
        f"{_APP_STORE_TAILSCALE} exists. launchd PATH often omits the .app bundle."
    )


def build_funnel_start_command(binary: str, port: int) -> list[str]:
    # --bg persists in Tailscale daemon config; --yes skips interactive prompts
    # after the one-time Funnel ACL / HTTPS approve.
    return [binary, "funnel", "--bg", "--yes", str(port)]


def build_funnel_reset_command(binary: str) -> list[str]:
    return [binary, "funnel", "reset"]


def build_funnel_status_command(binary: str) -> list[str]:
    return [binary, "funnel", "status", "--json"]


def _funnel_config_blocks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize ``funnel status --json`` to config dicts with AllowFunnel/Web.

    Background (``--bg``) returns a flat object. Foreground nests under
    ``Foreground`` / ``Background`` keyed by session id.
    """
    if not payload:
        return []
    if payload.get("AllowFunnel") is not None or payload.get("Web") is not None:
        return [payload]
    blocks: list[dict[str, Any]] = []
    for nest_key in ("Foreground", "Background"):
        nested = payload.get(nest_key) or {}
        if isinstance(nested, dict):
            for _sid, block in nested.items():
                if isinstance(block, dict):
                    blocks.append(block)
    return blocks


def parse_funnel_public_url(
    payload: dict[str, Any],
    *,
    web_port: int | None = None,
) -> str | None:
    """Extract ``https://host.ts.net`` from ``tailscale funnel status --json``.

    Requires ``AllowFunnel[host:443] == true``. When ``web_port`` is set, the
    ``/`` handler Proxy must match ``http://127.0.0.1:{web_port}``.
    """
    if not payload:
        return None

    candidates: list[str] = []
    for block in _funnel_config_blocks(payload):
        allow = block.get("AllowFunnel") or {}
        web = block.get("Web") or {}

        for host_port, allowed in allow.items():
            if allowed is not True and allowed != "true":
                continue
            host = host_port
            if ":" in host_port:
                host, _, port_s = host_port.rpartition(":")
                if port_s != "443":
                    # Funnel for TV must be on 443
                    continue
            entry = web.get(host_port) or {}
            handlers = entry.get("Handlers") or {}
            root = handlers.get("/") or {}
            proxy = (root.get("Proxy") or "").rstrip("/")
            if web_port is not None:
                expected = f"http://127.0.0.1:{web_port}"
                if proxy and proxy != expected:
                    logger.warning(
                        "Funnel Proxy=%s does not match expected %s — treating unhealthy",
                        proxy,
                        expected,
                    )
                    continue
            if host:
                candidates.append(host)

    if not candidates:
        return None
    return f"https://{candidates[0]}"


def _run(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    logger.debug("Running: %s", " ".join(cmd))
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def get_funnel_status_json(binary: str | None = None) -> dict[str, Any]:
    bin_path = binary or require_tailscale_binary()
    result = _run(build_funnel_status_command(bin_path))
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"tailscale funnel status failed: {err or result.returncode}")
    raw = (result.stdout or "").strip() or "{}"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Invalid funnel status JSON: {e}") from e
    if not isinstance(data, dict):
        raise RuntimeError("funnel status --json did not return an object")
    return data


def get_backend_state(binary: str | None = None) -> str:
    bin_path = binary or require_tailscale_binary()
    result = _run([bin_path, "status", "--json"])
    if result.returncode != 0:
        return ""
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return ""
    return str(data.get("BackendState") or "")


def funnel_proxy_port(payload: dict[str, Any]) -> int | None:
    """Return the localhost port Funnel currently proxies, if any."""
    for block in _funnel_config_blocks(payload):
        web = block.get("Web") or {}
        for _host, entry in web.items():
            handlers = (entry or {}).get("Handlers") or {}
            proxy = ((handlers.get("/") or {}).get("Proxy") or "").strip()
            # http://127.0.0.1:7777
            if "://" in proxy:
                after = proxy.split("://", 1)[1]
                hostport = after.split("/", 1)[0]
                if ":" in hostport:
                    try:
                        return int(hostport.rsplit(":", 1)[-1])
                    except ValueError:
                        continue
    return None


def start_funnel(port: int, *, binary: str | None = None) -> None:
    """Configure Funnel ``--bg`` for ``port``. Reconciles wrong-port leftovers."""
    bin_path = binary or require_tailscale_binary()

    backend = get_backend_state(bin_path)
    if backend and backend != "Running":
        raise RuntimeError(
            f"Tailscale BackendState={backend!r} (want Running). "
            "Open the Tailscale app and wait until connected."
        )

    try:
        status = get_funnel_status_json(bin_path)
    except RuntimeError:
        status = {}

    existing = funnel_proxy_port(status)
    if existing is not None and existing != port:
        logger.warning(
            "Funnel already proxies port %s (want %s) — resetting", existing, port
        )
        reset_funnel(binary=bin_path)

    cmd = build_funnel_start_command(bin_path, port)
    logger.info("Starting Funnel: %s", " ".join(cmd))
    result = _run(cmd, timeout=60.0)
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        if "Funnel is not enabled" in err or "login.tailscale.com/f/funnel" in err:
            raise RuntimeError(
                "Tailscale Funnel is not enabled on this tailnet/node. "
                "Run once in a terminal: `tailscale funnel 7777` and approve the "
                "browser prompt (MagicDNS / HTTPS / funnel ACL). Then retry. "
                f"Details: {err}"
            )
        raise RuntimeError(f"tailscale funnel --bg failed: {err or result.returncode}")


def reset_funnel(*, binary: str | None = None) -> None:
    bin_path = binary or find_tailscale_binary()
    if not bin_path:
        logger.warning("tailscale not found — cannot funnel reset")
        return
    cmd = build_funnel_reset_command(bin_path)
    logger.info("Resetting Funnel: %s", " ".join(cmd))
    result = _run(cmd)
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        logger.warning("funnel reset failed: %s", err or result.returncode)


def stop_funnel() -> None:
    """Clear Funnel public config so we do not leave a hole at a dead :WEB_PORT."""
    reset_funnel()


def wait_for_funnel_url(
    port: int,
    *,
    timeout: float = 30.0,
    poll_interval: float = 0.5,
    binary: str | None = None,
) -> str:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            status = get_funnel_status_json(binary)
            url = parse_funnel_public_url(status, web_port=port)
            if url:
                return url
        except Exception as e:
            last_err = e
        time.sleep(poll_interval)
    raise TimeoutError(
        f"Timed out waiting for Funnel public URL on port {port}"
        + (f" ({last_err})" if last_err else "")
    )


def is_funnel_healthy(port: int, *, binary: str | None = None) -> bool:
    try:
        backend = get_backend_state(binary)
        if backend and backend != "Running":
            return False
        status = get_funnel_status_json(binary)
        return parse_funnel_public_url(status, web_port=port) is not None
    except Exception:
        return False


def _apply_web_url(public_url: str) -> str:
    os.environ["WEB_URL"] = public_url
    logger.info("Public WEB_URL=%s", public_url)
    return public_url


def ensure_funnel_web_url(port: int) -> str:
    """Start Funnel (reconcile), wait for status URL, set ``WEB_URL``. Fail closed."""
    binary = require_tailscale_binary()
    start_funnel(port, binary=binary)
    try:
        public_url = wait_for_funnel_url(port, binary=binary)
    except Exception:
        stop_funnel()
        raise
    return _apply_web_url(public_url)


def restart_funnel_if_needed(port: int) -> str | None:
    """If Funnel is unhealthy, reset+start and return the new public URL."""
    if is_funnel_healthy(port):
        return None
    logger.warning("Funnel unhealthy — resetting and re-enabling")
    stop_funnel()
    start_funnel(port)
    try:
        public_url = wait_for_funnel_url(port)
    except Exception:
        stop_funnel()
        raise
    return _apply_web_url(public_url)


async def funnel_watchdog_loop(
    port: int,
    *,
    interval_sec: float = 30.0,
    on_reconnected=None,
) -> None:
    """Periodically repair Funnel if status / backend drops. Cancel via task.cancel()."""
    while True:
        await asyncio.sleep(interval_sec)
        try:
            url = await asyncio.to_thread(restart_funnel_if_needed, port)
        except Exception:
            logger.exception("Funnel watchdog restart failed")
            continue
        if url and on_reconnected is not None:
            try:
                result = on_reconnected(url)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("Funnel reconnect callback failed")
