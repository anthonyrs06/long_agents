"""Tests for utils.funnel_tunnel — Tailscale Funnel public ingress."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from utils.funnel_tunnel import (
    build_funnel_start_command,
    ensure_funnel_web_url,
    find_tailscale_binary,
    is_funnel_healthy,
    parse_funnel_public_url,
    restart_funnel_if_needed,
    stop_funnel,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def test_parse_funnel_public_url_from_fixture():
    payload = _load("funnel_status_on.json")
    assert parse_funnel_public_url(payload, web_port=7777) == (
        "https://anthonys-macbook-pro.tail750ea1.ts.net"
    )


def test_parse_funnel_public_url_foreground_nested():
    payload = _load("funnel_status_foreground.json")
    assert parse_funnel_public_url(payload, web_port=7777) == (
        "https://anthonys-macbook-pro.tail750ea1.ts.net"
    )


def test_parse_funnel_public_url_strips_443():
    payload = _load("funnel_status_on.json")
    url = parse_funnel_public_url(payload)
    assert url is not None
    assert ":443" not in url
    assert ":7777" not in url
    assert url.startswith("https://")


def test_parse_funnel_public_url_empty():
    assert parse_funnel_public_url({}) is None
    assert parse_funnel_public_url(_load("funnel_status_off.json")) is None


def test_parse_funnel_public_url_wrong_port_unhealthy():
    payload = _load("funnel_status_wrong_port.json")
    assert parse_funnel_public_url(payload, web_port=7777) is None
    # Without port check, AllowFunnel still yields a URL
    assert parse_funnel_public_url(payload) == (
        "https://anthonys-macbook-pro.tail750ea1.ts.net"
    )


def test_build_funnel_start_command_includes_bg_and_port():
    cmd = build_funnel_start_command("/usr/local/bin/tailscale", 7777)
    assert cmd[0] == "/usr/local/bin/tailscale"
    assert "funnel" in cmd
    assert "--bg" in cmd
    assert "7777" in cmd


def test_find_tailscale_binary_falls_back_to_app(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    with (
        patch("utils.funnel_tunnel.shutil.which", return_value=None),
        patch("utils.funnel_tunnel.os.path.isfile", return_value=True),
        patch("utils.funnel_tunnel.os.access", return_value=True),
    ):
        assert find_tailscale_binary() == (
            "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        )


def test_find_tailscale_binary_prefers_path():
    with patch("utils.funnel_tunnel.shutil.which", return_value="/opt/homebrew/bin/tailscale"):
        assert find_tailscale_binary() == "/opt/homebrew/bin/tailscale"


def test_stop_funnel_invokes_reset():
    with patch("utils.funnel_tunnel.reset_funnel") as reset:
        stop_funnel()
    reset.assert_called_once()


def test_ensure_funnel_sets_web_url(monkeypatch):
    monkeypatch.delenv("WEB_URL", raising=False)
    with (
        patch("utils.funnel_tunnel.require_tailscale_binary", return_value="/bin/tailscale"),
        patch("utils.funnel_tunnel.start_funnel") as start,
        patch(
            "utils.funnel_tunnel.wait_for_funnel_url",
            return_value="https://host.tail.ts.net",
        ),
    ):
        url = ensure_funnel_web_url(7777)
    assert url == "https://host.tail.ts.net"
    assert os.environ["WEB_URL"] == "https://host.tail.ts.net"
    start.assert_called_once_with(7777, binary="/bin/tailscale")


def test_ensure_funnel_resets_on_wait_failure(monkeypatch):
    monkeypatch.delenv("WEB_URL", raising=False)
    with (
        patch("utils.funnel_tunnel.require_tailscale_binary", return_value="/bin/tailscale"),
        patch("utils.funnel_tunnel.start_funnel"),
        patch(
            "utils.funnel_tunnel.wait_for_funnel_url",
            side_effect=TimeoutError("no url"),
        ),
        patch("utils.funnel_tunnel.stop_funnel") as stop,
    ):
        with pytest.raises(TimeoutError):
            ensure_funnel_web_url(7777)
    stop.assert_called_once()


def test_is_funnel_healthy_false_wrong_port():
    with (
        patch("utils.funnel_tunnel.get_backend_state", return_value="Running"),
        patch(
            "utils.funnel_tunnel.get_funnel_status_json",
            return_value=_load("funnel_status_wrong_port.json"),
        ),
    ):
        assert is_funnel_healthy(7777) is False


def test_is_funnel_healthy_true_on_fixture():
    with (
        patch("utils.funnel_tunnel.get_backend_state", return_value="Running"),
        patch(
            "utils.funnel_tunnel.get_funnel_status_json",
            return_value=_load("funnel_status_on.json"),
        ),
    ):
        assert is_funnel_healthy(7777) is True


def test_restart_funnel_if_needed_noop_when_healthy():
    with patch("utils.funnel_tunnel.is_funnel_healthy", return_value=True):
        assert restart_funnel_if_needed(7777) is None


def test_restart_funnel_if_needed_repairs():
    with (
        patch("utils.funnel_tunnel.is_funnel_healthy", return_value=False),
        patch("utils.funnel_tunnel.stop_funnel") as stop,
        patch("utils.funnel_tunnel.start_funnel") as start,
        patch(
            "utils.funnel_tunnel.wait_for_funnel_url",
            return_value="https://recovered.ts.net",
        ),
    ):
        url = restart_funnel_if_needed(7777)
    assert url == "https://recovered.ts.net"
    stop.assert_called()
    start.assert_called_once_with(7777)


def test_start_funnel_resets_wrong_port_then_starts():
    from utils.funnel_tunnel import start_funnel

    wrong = _load("funnel_status_wrong_port.json")
    completed = MagicMock()
    completed.returncode = 0
    completed.stdout = ""
    completed.stderr = ""

    with (
        patch("utils.funnel_tunnel.get_backend_state", return_value="Running"),
        patch("utils.funnel_tunnel.get_funnel_status_json", return_value=wrong),
        patch("utils.funnel_tunnel.reset_funnel") as reset,
        patch("utils.funnel_tunnel._run", return_value=completed) as run,
    ):
        start_funnel(7777, binary="/bin/tailscale")
    reset.assert_called_once()
    cmd = run.call_args[0][0]
    assert "--bg" in cmd
    assert "7777" in cmd
