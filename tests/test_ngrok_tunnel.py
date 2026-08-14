"""Tests for utils.ngrok_tunnel — auto-start ngrok and inject WEB_URL."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from utils import ngrok_tunnel
from utils.ngrok_tunnel import (
    build_ngrok_command,
    ensure_ngrok_web_url,
    is_tunnel_healthy,
    parse_public_url,
    require_reserved_domain,
    restart_ngrok_if_needed,
    stop_ngrok,
    wait_for_public_url,
)


def test_build_ngrok_command_ephemeral():
    assert build_ngrok_command(7777) == ["ngrok", "http", "7777"]


def test_build_ngrok_command_with_domain():
    assert build_ngrok_command(7777, domain="foo.ngrok-free.app") == [
        "ngrok",
        "http",
        "--url=foo.ngrok-free.app",
        "7777",
    ]


def test_parse_public_url_prefers_https():
    payload = {
        "tunnels": [
            {"public_url": "http://abc.ngrok-free.app", "proto": "http"},
            {"public_url": "https://abc.ngrok-free.app", "proto": "https"},
        ]
    }
    assert parse_public_url(payload) == "https://abc.ngrok-free.app"


def test_parse_public_url_falls_back_to_http():
    payload = {"tunnels": [{"public_url": "http://abc.ngrok-free.app", "proto": "http"}]}
    assert parse_public_url(payload) == "http://abc.ngrok-free.app"


def test_parse_public_url_empty():
    assert parse_public_url({"tunnels": []}) is None
    assert parse_public_url({}) is None


def test_wait_for_public_url_success():
    tunnels = {
        "tunnels": [{"public_url": "https://xyz.ngrok-free.app", "proto": "https"}]
    }
    body = json.dumps(tunnels).encode()

    mock_resp = MagicMock()
    mock_resp.read.return_value = body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("utils.ngrok_tunnel.urllib.request.urlopen", return_value=mock_resp):
        assert wait_for_public_url(timeout=1.0, poll_interval=0.01) == (
            "https://xyz.ngrok-free.app"
        )


def test_wait_for_public_url_timeout():
    with patch(
        "utils.ngrok_tunnel.urllib.request.urlopen",
        side_effect=OSError("connection refused"),
    ):
        with pytest.raises(TimeoutError, match="ngrok"):
            wait_for_public_url(timeout=0.05, poll_interval=0.01)


def test_require_reserved_domain_returns_domain(monkeypatch):
    monkeypatch.setenv("NGROK_DOMAIN", "foo.ngrok-free.app")
    monkeypatch.delenv("NGROK_ALLOW_EPHEMERAL", raising=False)
    assert require_reserved_domain() == "foo.ngrok-free.app"


def test_require_reserved_domain_raises_without_domain_or_escape(monkeypatch):
    monkeypatch.delenv("NGROK_DOMAIN", raising=False)
    monkeypatch.delenv("NGROK_ALLOW_EPHEMERAL", raising=False)
    with pytest.raises(RuntimeError, match="NGROK_DOMAIN"):
        require_reserved_domain()


def test_require_reserved_domain_allows_ephemeral_escape(monkeypatch, caplog):
    monkeypatch.delenv("NGROK_DOMAIN", raising=False)
    monkeypatch.setenv("NGROK_ALLOW_EPHEMERAL", "true")
    with caplog.at_level("WARNING"):
        assert require_reserved_domain() is None
    assert any("NGROK_ALLOW_EPHEMERAL" in r.message for r in caplog.records)


def test_ensure_disabled_returns_none(monkeypatch):
    monkeypatch.delenv("NGROK_AUTO", raising=False)
    monkeypatch.setenv("NGROK_AUTO", "false")
    assert ensure_ngrok_web_url(7777) is None


def test_ensure_requires_reserved_domain(monkeypatch):
    monkeypatch.setenv("NGROK_AUTO", "true")
    monkeypatch.delenv("NGROK_DOMAIN", raising=False)
    monkeypatch.delenv("NGROK_ALLOW_EPHEMERAL", raising=False)
    with pytest.raises(RuntimeError, match="NGROK_DOMAIN"):
        ensure_ngrok_web_url(7777)


def test_ensure_sets_web_url(monkeypatch):
    monkeypatch.setenv("NGROK_AUTO", "true")
    monkeypatch.setenv("NGROK_ALLOW_EPHEMERAL", "true")
    monkeypatch.delenv("NGROK_DOMAIN", raising=False)
    monkeypatch.delenv("WEB_URL", raising=False)

    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.stderr = None

    with (
        patch("utils.ngrok_tunnel.shutil.which", return_value="/usr/local/bin/ngrok"),
        patch("utils.ngrok_tunnel.subprocess.Popen", return_value=fake_proc),
        patch(
            "utils.ngrok_tunnel.wait_for_public_url",
            return_value="https://auto.ngrok-free.app",
        ),
    ):
        url = ensure_ngrok_web_url(7777)

    assert url == "https://auto.ngrok-free.app"
    assert os.environ["WEB_URL"] == "https://auto.ngrok-free.app"


def test_ensure_sets_web_url_with_reserved_domain(monkeypatch):
    monkeypatch.setenv("NGROK_AUTO", "true")
    monkeypatch.setenv("NGROK_DOMAIN", "stable.ngrok-free.app")
    monkeypatch.delenv("NGROK_ALLOW_EPHEMERAL", raising=False)
    monkeypatch.delenv("WEB_URL", raising=False)

    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.stderr = None

    with (
        patch("utils.ngrok_tunnel.shutil.which", return_value="/usr/local/bin/ngrok"),
        patch("utils.ngrok_tunnel.subprocess.Popen", return_value=fake_proc) as popen,
        patch(
            "utils.ngrok_tunnel.wait_for_public_url",
            return_value="https://stable.ngrok-free.app",
        ),
    ):
        url = ensure_ngrok_web_url(7777)

    assert url == "https://stable.ngrok-free.app"
    assert os.environ["WEB_URL"] == "https://stable.ngrok-free.app"
    cmd = popen.call_args[0][0]
    assert "--url=stable.ngrok-free.app" in cmd


def test_ensure_missing_binary_raises(monkeypatch):
    monkeypatch.setenv("NGROK_AUTO", "true")
    monkeypatch.setenv("NGROK_DOMAIN", "foo.ngrok-free.app")
    with patch("utils.ngrok_tunnel.shutil.which", return_value=None):
        with pytest.raises(RuntimeError, match="ngrok not found"):
            ensure_ngrok_web_url(7777)


def test_stop_ngrok_terminates():
    proc = MagicMock()
    proc.poll.return_value = None
    stop_ngrok(proc)
    proc.terminate.assert_called_once()
    proc.wait.assert_called()


def test_is_tunnel_healthy_false_when_no_proc():
    ngrok_tunnel._proc = None
    assert is_tunnel_healthy() is False


def test_is_tunnel_healthy_false_when_proc_dead():
    proc = MagicMock()
    proc.poll.return_value = 1
    ngrok_tunnel._proc = proc
    assert is_tunnel_healthy() is False
    ngrok_tunnel._proc = None


def test_is_tunnel_healthy_true_when_api_ok():
    proc = MagicMock()
    proc.poll.return_value = None
    ngrok_tunnel._proc = proc
    tunnels = {
        "tunnels": [{"public_url": "https://ok.ngrok-free.app", "proto": "https"}]
    }
    body = json.dumps(tunnels).encode()
    mock_resp = MagicMock()
    mock_resp.read.return_value = body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("utils.ngrok_tunnel.urllib.request.urlopen", return_value=mock_resp):
        assert is_tunnel_healthy() is True
    ngrok_tunnel._proc = None


def test_restart_ngrok_if_needed_noop_when_healthy(monkeypatch):
    monkeypatch.setenv("NGROK_AUTO", "true")
    with patch("utils.ngrok_tunnel.is_tunnel_healthy", return_value=True):
        assert restart_ngrok_if_needed(7777) is None


def test_restart_ngrok_if_needed_restarts(monkeypatch):
    monkeypatch.setenv("NGROK_AUTO", "true")
    monkeypatch.setenv("NGROK_ALLOW_EPHEMERAL", "true")
    monkeypatch.delenv("NGROK_DOMAIN", raising=False)
    dead = MagicMock()
    dead.poll.return_value = 1
    ngrok_tunnel._proc = dead
    new_proc = MagicMock()
    new_proc.poll.return_value = None
    new_proc.stderr = None

    with (
        patch("utils.ngrok_tunnel.is_tunnel_healthy", return_value=False),
        patch("utils.ngrok_tunnel.stop_ngrok") as stop,
        patch("utils.ngrok_tunnel.start_ngrok", return_value=new_proc) as start,
        patch(
            "utils.ngrok_tunnel.wait_for_public_url",
            return_value="https://recovered.ngrok-free.app",
        ),
    ):
        url = restart_ngrok_if_needed(7777)

    assert url == "https://recovered.ngrok-free.app"
    assert os.environ["WEB_URL"] == "https://recovered.ngrok-free.app"
    stop.assert_called()
    start.assert_called_once_with(7777, domain=None)
    ngrok_tunnel._proc = None


def test_dev_reload_env_defaults_false(monkeypatch):
    """CONDOR_DEV_RELOAD must be explicitly truthy; default is off (production-safe)."""
    from main import _dev_reload_enabled

    monkeypatch.delenv("CONDOR_DEV_RELOAD", raising=False)
    assert _dev_reload_enabled() is False
    monkeypatch.setenv("CONDOR_DEV_RELOAD", "false")
    assert _dev_reload_enabled() is False
    monkeypatch.setenv("CONDOR_DEV_RELOAD", "true")
    assert _dev_reload_enabled() is True
    monkeypatch.setenv("CONDOR_DEV_RELOAD", "1")
    assert _dev_reload_enabled() is True
