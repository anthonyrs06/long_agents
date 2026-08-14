"""Select and manage one public ingress (ngrok XOR Tailscale Funnel)."""

from __future__ import annotations

import logging
import os
import time
from typing import Literal

from utils.funnel_tunnel import (
    ensure_funnel_web_url,
    funnel_watchdog_loop,
    stop_funnel,
)
from utils.ngrok_tunnel import (
    ensure_ngrok_web_url,
    ngrok_watchdog_loop,
    stop_ngrok,
)
from utils.public_probe import probe_public_health

logger = logging.getLogger(__name__)

IngressMode = Literal["ngrok", "funnel", "none"]

_TRUTHY = ("1", "true", "yes", "on")


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def resolve_ingress_mode() -> IngressMode:
    """Resolve which public ingress Condor should run.

    ``PUBLIC_INGRESS`` wins when set (``ngrok`` | ``funnel`` | ``none``).
    When unset, ``NGROK_AUTO`` / ``FUNNEL_AUTO`` select a single mode.
    Both autos true without ``PUBLIC_INGRESS`` raises (fail closed).
    """
    raw = os.environ.get("PUBLIC_INGRESS", "").strip().lower()
    if raw:
        if raw in ("ngrok", "funnel", "none"):
            return raw  # type: ignore[return-value]
        raise RuntimeError(
            f"Invalid PUBLIC_INGRESS={raw!r}. Use ngrok, funnel, or none."
        )

    ngrok = _truthy("NGROK_AUTO")
    funnel = _truthy("FUNNEL_AUTO")
    if ngrok and funnel:
        raise RuntimeError(
            "Both NGROK_AUTO and FUNNEL_AUTO are enabled without PUBLIC_INGRESS. "
            "Set PUBLIC_INGRESS=ngrok or PUBLIC_INGRESS=funnel (required under "
            "launchd, which injects NGROK_AUTO=true)."
        )
    if ngrok:
        return "ngrok"
    if funnel:
        return "funnel"
    return "none"


def _wait_public_probe(
    public_url: str,
    *,
    timeout_sec: float,
    interval_sec: float,
) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if probe_public_health(public_url):
            logger.info("Public health probe OK: %s", public_url)
            return
        time.sleep(interval_sec)
    raise RuntimeError(
        f"Public WEB_URL={public_url} did not pass health/live within "
        f"{timeout_sec:.0f}s. Do not paste this URL into TradingView yet. "
        "Funnel DNS can take up to ~10 minutes on first enable — retry with "
        "FUNNEL_PROBE_TIMEOUT_SEC=600 or wait and curl the URL manually."
    )


def ensure_public_web_url(
    port: int,
    *,
    require_public_probe: bool = True,
    probe_timeout_sec: float | None = None,
    probe_interval_sec: float = 5.0,
) -> str | None:
    """Start the selected ingress and set ``WEB_URL``. Fail closed on tunnel modes."""
    mode = resolve_ingress_mode()
    if mode == "none":
        return None

    if mode == "ngrok":
        public_url = ensure_ngrok_web_url(port, force=True)
    else:
        public_url = ensure_funnel_web_url(port)

    if not public_url:
        raise RuntimeError(
            f"PUBLIC_INGRESS={mode} but no public WEB_URL was advertised. "
            "Aborting so TradingView cannot be pointed at localhost."
        )

    if require_public_probe:
        if probe_timeout_sec is None:
            env_name = (
                "FUNNEL_PROBE_TIMEOUT_SEC" if mode == "funnel" else "NGROK_PROBE_TIMEOUT_SEC"
            )
            raw = os.environ.get(env_name, "").strip()
            probe_timeout_sec = float(raw) if raw else (120.0 if mode == "funnel" else 60.0)
        _wait_public_probe(
            public_url,
            timeout_sec=probe_timeout_sec,
            interval_sec=probe_interval_sec,
        )
    return public_url


def stop_ingress() -> None:
    """Tear down whichever ingress mode is selected (and clear Funnel config)."""
    mode = resolve_ingress_mode()
    if mode == "funnel":
        stop_funnel()
    elif mode == "ngrok":
        stop_ngrok()
    else:
        # Mode none — still best-effort clear any leftover Funnel hole from a
        # prior crash if FUNNEL was left configured. Conservative: only stop
        # ngrok child if present; Funnel reset only when mode is funnel.
        stop_ngrok()


async def ingress_watchdog_loop(
    port: int,
    *,
    interval_sec: float = 30.0,
    on_reconnected=None,
) -> None:
    """Watch the selected ingress. No-op loop when mode is none."""
    mode = resolve_ingress_mode()
    if mode == "ngrok":
        await ngrok_watchdog_loop(
            port,
            interval_sec=interval_sec,
            on_reconnected=on_reconnected,
            force=True,
        )
    elif mode == "funnel":
        await funnel_watchdog_loop(
            port,
            interval_sec=interval_sec,
            on_reconnected=on_reconnected,
        )
    else:
        return
