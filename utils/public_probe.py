"""Probe Condor's public webhook liveness endpoint (ngrok / WEB_URL)."""

from __future__ import annotations

import urllib.error
import urllib.request


def probe_public_health(base_url: str, *, timeout: float = 5.0) -> bool:
    """GET ``{base}/api/v1/webhooks/health/live`` and return True on HTTP 200."""
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return False
    url = f"{base}/api/v1/webhooks/health/live"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return int(getattr(resp, "status", 0) or 0) == 200
    except (OSError, urllib.error.URLError, TimeoutError, ValueError):
        return False
