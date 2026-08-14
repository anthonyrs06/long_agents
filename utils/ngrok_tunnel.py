"""Auto-start ngrok and inject WEB_URL for TradingView reachability."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

_NGROK_API = "http://127.0.0.1:4040/api/tunnels"
_proc: subprocess.Popen[bytes] | None = None
_log_thread: threading.Thread | None = None


def _auto_enabled() -> bool:
    return os.environ.get("NGROK_AUTO", "").strip().lower() in ("1", "true", "yes", "on")


def _truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def require_reserved_domain() -> str | None:
    """Require a reserved ngrok domain for production auto-ngrok.

    Returns the reserved domain when ``NGROK_DOMAIN`` is set.
    Returns ``None`` only when ``NGROK_ALLOW_EPHEMERAL`` opts into ephemeral URLs
    (logs a loud warning — TradingView URLs will break on reconnect).

    Raises:
        RuntimeError: if neither ``NGROK_DOMAIN`` nor ``NGROK_ALLOW_EPHEMERAL`` is set.
    """
    domain = os.environ.get("NGROK_DOMAIN", "").strip() or None
    if domain:
        return domain
    if _truthy_env("NGROK_ALLOW_EPHEMERAL"):
        logger.warning(
            "NGROK_ALLOW_EPHEMERAL is set: using an ephemeral ngrok URL. "
            "TradingView webhooks will break when the URL changes after reconnect. "
            "Set NGROK_DOMAIN to a reserved domain for unattended / production use."
        )
        return None
    raise RuntimeError(
        "NGROK_AUTO requires NGROK_DOMAIN (a reserved ngrok domain) for stable "
        "TradingView webhooks. Set NGROK_DOMAIN=your-name.ngrok-free.app, or set "
        "NGROK_ALLOW_EPHEMERAL=true to opt into ephemeral URLs (not recommended "
        "for unattended use)."
    )


def build_ngrok_command(port: int, domain: str | None = None) -> list[str]:
    cmd = ["ngrok", "http"]
    if domain:
        cmd.append(f"--url={domain}")
    cmd.append(str(port))
    return cmd


def parse_public_url(payload: dict[str, Any]) -> str | None:
    tunnels = payload.get("tunnels") or []
    https: str | None = None
    http: str | None = None
    for t in tunnels:
        url = (t.get("public_url") or "").rstrip("/")
        if not url:
            continue
        if url.startswith("https://"):
            https = url
        elif url.startswith("http://") and http is None:
            http = url
    return https or http


def wait_for_public_url(
    timeout: float = 30.0,
    poll_interval: float = 0.25,
    api_url: str = _NGROK_API,
) -> str:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(api_url, timeout=2) as resp:
                payload = json.loads(resp.read().decode())
            url = parse_public_url(payload)
            if url:
                return url
        except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError) as e:
            last_err = e
        time.sleep(poll_interval)
    raise TimeoutError(
        f"Timed out waiting for ngrok public URL at {api_url}"
        + (f" ({last_err})" if last_err else "")
    )


def _pump_stderr(proc: subprocess.Popen[bytes]) -> None:
    if not proc.stderr:
        return
    try:
        for raw in iter(proc.stderr.readline, b""):
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                logger.warning("ngrok: %s", line)
    except Exception:
        logger.exception("ngrok stderr pump failed")


def start_ngrok(port: int, domain: str | None = None) -> subprocess.Popen[bytes]:
    global _log_thread
    if shutil.which("ngrok") is None:
        raise RuntimeError(
            "ngrok not found on PATH. Install: https://ngrok.com/download "
            "or `brew install ngrok`, then `ngrok config add-authtoken …`"
        )
    cmd = build_ngrok_command(port, domain=domain)
    logger.info("Starting ngrok: %s", " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    _log_thread = threading.Thread(
        target=_pump_stderr, args=(proc,), name="ngrok-stderr", daemon=True
    )
    _log_thread.start()
    return proc


def stop_ngrok(proc: subprocess.Popen[bytes] | None = None) -> None:
    global _proc
    target = proc if proc is not None else _proc
    if target is None:
        return
    if target.poll() is None:
        target.terminate()
        try:
            target.wait(timeout=5)
        except subprocess.TimeoutExpired:
            target.kill()
            target.wait(timeout=2)
    if target is _proc:
        _proc = None


def is_tunnel_healthy(*, api_url: str = _NGROK_API) -> bool:
    """True when the ngrok child is alive and the local API reports a public URL."""
    if _proc is None or _proc.poll() is not None:
        return False
    try:
        with urllib.request.urlopen(api_url, timeout=2) as resp:
            payload = json.loads(resp.read().decode())
        return parse_public_url(payload) is not None
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return False


def _apply_web_url(public_url: str) -> str:
    os.environ["WEB_URL"] = public_url
    logger.info("Public WEB_URL=%s", public_url)
    return public_url


def ensure_ngrok_web_url(port: int, *, force: bool = False) -> str | None:
    """If NGROK_AUTO is enabled (or ``force``), start ngrok and set WEB_URL."""
    global _proc
    if not force and not _auto_enabled():
        return None

    domain = require_reserved_domain()
    _proc = start_ngrok(port, domain=domain)
    try:
        public_url = wait_for_public_url()
    except Exception:
        stop_ngrok(_proc)
        raise

    return _apply_web_url(public_url)


def restart_ngrok_if_needed(port: int, *, force: bool = False) -> str | None:
    """If auto-ngrok is unhealthy, restart and return the new public URL (else None)."""
    global _proc
    if not force and not _auto_enabled():
        return None
    if is_tunnel_healthy():
        return None

    logger.warning("ngrok tunnel unhealthy — restarting")
    stop_ngrok()
    domain = require_reserved_domain()
    _proc = start_ngrok(port, domain=domain)
    try:
        public_url = wait_for_public_url()
    except Exception:
        stop_ngrok(_proc)
        raise
    return _apply_web_url(public_url)


async def ngrok_watchdog_loop(
    port: int,
    *,
    interval_sec: float = 30.0,
    on_reconnected=None,
    force: bool = False,
) -> None:
    """Periodically restart ngrok if the tunnel drops. Cancel via task.cancel()."""
    while True:
        await asyncio.sleep(interval_sec)
        try:
            url = await asyncio.to_thread(restart_ngrok_if_needed, port, force=force)
        except Exception:
            logger.exception("ngrok watchdog restart failed")
            continue
        if url and on_reconnected is not None:
            try:
                result = on_reconnected(url)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("ngrok reconnect callback failed")
