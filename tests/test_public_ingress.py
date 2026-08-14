"""Tests for PUBLIC_INGRESS / NGROK_AUTO / FUNNEL_AUTO resolution and dispatcher."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from utils.public_ingress import (
    ensure_public_web_url,
    ingress_watchdog_loop,
    resolve_ingress_mode,
    stop_ingress,
)


@pytest.mark.parametrize(
    "public_ingress,ngrok_auto,funnel_auto,expected",
    [
        ("ngrok", "true", "true", "ngrok"),
        ("funnel", "true", "false", "funnel"),
        ("none", "true", "true", "none"),
        ("NGROK", "", "", "ngrok"),  # case-insensitive
        ("Funnel", "", "", "funnel"),
        ("", "true", "", "ngrok"),
        ("", "1", "false", "ngrok"),
        ("", "", "true", "funnel"),
        ("", "false", "yes", "funnel"),
        ("", "", "", "none"),
        ("", "false", "false", "none"),
    ],
)
def test_resolve_ingress_mode_rows(
    monkeypatch, public_ingress, ngrok_auto, funnel_auto, expected
):
    if public_ingress:
        monkeypatch.setenv("PUBLIC_INGRESS", public_ingress)
    else:
        monkeypatch.delenv("PUBLIC_INGRESS", raising=False)
    if ngrok_auto:
        monkeypatch.setenv("NGROK_AUTO", ngrok_auto)
    else:
        monkeypatch.delenv("NGROK_AUTO", raising=False)
    if funnel_auto:
        monkeypatch.setenv("FUNNEL_AUTO", funnel_auto)
    else:
        monkeypatch.delenv("FUNNEL_AUTO", raising=False)

    assert resolve_ingress_mode() == expected


def test_resolve_ingress_mode_both_auto_raises(monkeypatch):
    monkeypatch.delenv("PUBLIC_INGRESS", raising=False)
    monkeypatch.setenv("NGROK_AUTO", "true")
    monkeypatch.setenv("FUNNEL_AUTO", "true")
    with pytest.raises(RuntimeError, match="Both NGROK_AUTO and FUNNEL_AUTO"):
        resolve_ingress_mode()


def test_resolve_ingress_mode_invalid_raises(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "cloudflare")
    with pytest.raises(RuntimeError, match="PUBLIC_INGRESS"):
        resolve_ingress_mode()


def test_ensure_public_web_url_none(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "none")
    assert ensure_public_web_url(7777) is None


def test_ensure_public_web_url_dispatches_ngrok(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "ngrok")
    with patch(
        "utils.public_ingress.ensure_ngrok_web_url",
        return_value="https://x.ngrok-free.app",
    ) as ensure:
        url = ensure_public_web_url(7777, require_public_probe=False)
    assert url == "https://x.ngrok-free.app"
    ensure.assert_called_once_with(7777, force=True)


def test_ensure_public_web_url_dispatches_funnel(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "funnel")
    with patch(
        "utils.public_ingress.ensure_funnel_web_url",
        return_value="https://host.ts.net",
    ) as ensure:
        url = ensure_public_web_url(7777, require_public_probe=False)
    assert url == "https://host.ts.net"
    ensure.assert_called_once_with(7777)


def test_ensure_public_web_url_probes_after_ensure(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "funnel")
    with (
        patch(
            "utils.public_ingress.ensure_funnel_web_url",
            return_value="https://host.ts.net",
        ),
        patch("utils.public_ingress.probe_public_health", return_value=True) as probe,
    ):
        url = ensure_public_web_url(7777, require_public_probe=True)
    assert url == "https://host.ts.net"
    probe.assert_called()


def test_ensure_public_web_url_probe_failure_raises(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "funnel")
    with (
        patch(
            "utils.public_ingress.ensure_funnel_web_url",
            return_value="https://host.ts.net",
        ),
        patch("utils.public_ingress.probe_public_health", return_value=False),
        patch("utils.public_ingress.time.sleep"),
    ):
        with pytest.raises(RuntimeError, match="health/live"):
            ensure_public_web_url(
                7777, require_public_probe=True, probe_timeout_sec=0.05, probe_interval_sec=0.01
            )


def test_stop_ingress_dispatches(monkeypatch):
    monkeypatch.setenv("PUBLIC_INGRESS", "funnel")
    with (
        patch("utils.public_ingress.stop_funnel") as stop_f,
        patch("utils.public_ingress.stop_ngrok") as stop_n,
    ):
        stop_ingress()
    stop_f.assert_called_once()
    stop_n.assert_not_called()


def test_ingress_watchdog_loop_funnel(monkeypatch):
    import asyncio

    monkeypatch.setenv("PUBLIC_INGRESS", "funnel")
    called = MagicMock()

    async def _fake_loop(port, *, interval_sec=30.0, on_reconnected=None):
        called(port, interval_sec, on_reconnected)

    with patch("utils.public_ingress.funnel_watchdog_loop", side_effect=_fake_loop):
        asyncio.run(
            ingress_watchdog_loop(7777, interval_sec=1.0, on_reconnected=AsyncMock())
        )
    assert called.called
