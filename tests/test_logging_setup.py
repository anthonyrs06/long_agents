"""Rotating log file, faulthandler, and secret redaction (OP-05 + 1b94061).

Ported from upstream hummingbot/condor commits 922e5e94 and 1b94061.
"""

import faulthandler
import logging
import sys
from logging.handlers import RotatingFileHandler

import pytest

from condor import logging_setup
from condor.logging_setup import RedactingFormatter, redact, setup_file_logging

FAKE_BOT_TOKEN = "123456789" + ":" + "AAH" + "x" * 32


@pytest.fixture(autouse=True)
def _detach(tmp_path, monkeypatch):
    monkeypatch.setenv("CONDOR_LOGS_DIR", str(tmp_path / "logs"))
    root = logging.getLogger()
    formatters = [(h, h.formatter) for h in root.handlers]
    logging_setup._reset_for_tests()
    yield
    logging_setup._reset_for_tests()
    for handler, formatter in formatters:
        handler.setFormatter(formatter)


def test_a_rotating_file_handler_is_configured(tmp_path):
    log_file = setup_file_logging()

    assert log_file == tmp_path / "logs" / "condor.log"
    handlers = [
        h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)
    ]
    assert len(handlers) == 1
    assert handlers[0].maxBytes > 0 and handlers[0].backupCount > 0

    logging.getLogger("condor.test").warning("written to disk")
    handlers[0].flush()
    assert "written to disk" in log_file.read_text()


def test_setup_is_idempotent():
    first = setup_file_logging()
    second = setup_file_logging()
    assert first == second
    handlers = [
        h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)
    ]
    assert len(handlers) == 1


def test_faulthandler_writes_to_a_file_beside_the_log():
    log_file = setup_file_logging()
    assert faulthandler.is_enabled()
    assert (log_file.parent / "faulthandler.log").exists()


def test_an_unwritable_log_directory_does_not_stop_the_boot(tmp_path, monkeypatch):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file")
    monkeypatch.setenv("CONDOR_LOGS_DIR", str(blocker / "logs"))

    assert setup_file_logging() is None


def test_a_bot_token_never_reaches_the_file():
    log_file = setup_file_logging()
    logging.getLogger("condor.test").error(
        "POST https://api.telegram.org/bot%s/getUpdates failed", FAKE_BOT_TOKEN
    )
    for h in logging.getLogger().handlers:
        h.flush()
    content = log_file.read_text()
    assert FAKE_BOT_TOKEN not in content
    assert "[REDACTED]" in content


@pytest.mark.parametrize(
    "line, secret",
    [
        (f"bot{FAKE_BOT_TOKEN}", FAKE_BOT_TOKEN),
        ('{"api_secret": "s3cr3tvalue", "pair": "SOL-USDC"}', "s3cr3tvalue"),
        ("connecting to http://admin:hunter2@localhost:8000/x", "hunter2"),
        ("header Authorization: Bearer abcdef123456ghijkl", "abcdef123456ghijkl"),
        ("hub_token: tok_live_abcdef", "tok_live_abcdef"),
        (
            "401, message='Invalid response status', "
            "url='ws://hbapi:8000/ws/market-data?token=YWRtaW46c2VjcmV0cGFzcw=='",
            "YWRtaW46c2VjcmV0cGFzcw==",
        ),
        (
            "ws://hbapi:8000/ws/executors?account=master&token=YWRtaW46c2VjcmV0cGFzcw%3D%3D",
            "YWRtaW46c2VjcmV0cGFzcw",
        ),
        ("web_jwt_secret=deadbeefcafe", "deadbeefcafe"),
        ("webhook_secret=whsec_supersecret123", "whsec_supersecret123"),
    ],
)
def test_secret_shapes_are_redacted(line, secret):
    out = redact(line)
    assert secret not in out
    assert "[REDACTED]" in out


@pytest.mark.parametrize(
    "line",
    [
        "swap token=SOL amount=1.5 on jupiter",
        "GET /pools?token=SOL&quote=USDC",
        "tokens: ['SOL', 'USDC'] for pool 8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj",
        "executor 7f3a closed at 12:34:56 pnl=$1,204.50",
        "Dashboard on http://127.0.0.1:8080 — reachable on the tailnet only.",
    ],
)
def test_ordinary_trading_lines_are_left_alone(line):
    assert redact(line) == line


def test_the_formatter_redacts_the_traceback_too():
    formatter = RedactingFormatter("%(message)s")
    try:
        raise ValueError(f"token {FAKE_BOT_TOKEN} rejected")
    except ValueError:
        record = logging.LogRecord(
            "x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info()
        )
    assert FAKE_BOT_TOKEN not in formatter.format(record)


def test_apscheduler_is_quieted_by_main():
    import main  # noqa: F401 - the level is set at import

    assert logging.getLogger("apscheduler").level == logging.WARNING
