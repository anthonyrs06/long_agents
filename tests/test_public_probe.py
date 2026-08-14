"""TDD: public webhook health probe helper."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from utils.public_probe import probe_public_health


def test_probe_public_health_true_on_200():
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("utils.public_probe.urllib.request.urlopen", return_value=mock_resp) as urlopen:
        assert probe_public_health("https://example.ngrok-free.app") is True
        called = urlopen.call_args[0][0]
        assert called == "https://example.ngrok-free.app/api/v1/webhooks/health/live"


def test_probe_public_health_strips_trailing_slash():
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("utils.public_probe.urllib.request.urlopen", return_value=mock_resp) as urlopen:
        probe_public_health("https://example.ngrok-free.app/")
        assert urlopen.call_args[0][0].endswith("/api/v1/webhooks/health/live")
        assert "//api" not in urlopen.call_args[0][0].replace("https://", "")


def test_probe_public_health_false_on_non_200():
    mock_resp = MagicMock()
    mock_resp.status = 503
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("utils.public_probe.urllib.request.urlopen", return_value=mock_resp):
        assert probe_public_health("https://example.ngrok-free.app") is False


def test_probe_public_health_false_on_network_error():
    with patch(
        "utils.public_probe.urllib.request.urlopen",
        side_effect=OSError("connection refused"),
    ):
        assert probe_public_health("https://example.ngrok-free.app") is False
