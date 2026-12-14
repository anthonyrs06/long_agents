"""Process logging with rotating file, faulthandler, and secret redaction.

Ported from upstream hummingbot/condor commits 922e5e94 (OP-05) and 1b94061:
- Size-rotated ``condor.log`` (10 MB x 6 files) under ``logs_dir()``.
- ``faulthandler`` pointed at ``faulthandler.log`` beside it.
- :class:`RedactingFormatter` on every root handler so Telegram bot tokens,
  URL passwords, Bearer/Basic headers, secret key-values, and ``?token=``
  credentials in WebSocket URLs are scrubbed before reaching stderr or disk.
"""

from __future__ import annotations

import faulthandler
import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

__all__ = [
    "LOG_FORMAT",
    "RedactingFormatter",
    "logs_dir",
    "redact",
    "setup_file_logging",
]

LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOG_FILENAME = "condor.log"
FAULT_FILENAME = "faulthandler.log"
MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 5

_REDACTED = "[REDACTED]"

# Telegram bot token: <bot id>:<35-ish url-safe chars>.
_BOT_TOKEN = re.compile(r"(?<!\d)(\d{6,12}):[A-Za-z0-9_-]{30,}")
# user:password@host in a URL.
_URL_USERINFO = re.compile(r"(://[^\s/:@]+):[^\s/@]+@")
# Authorization header values.
_BEARER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
# Secret key-value pairs (leaving bare ``token=SOL`` intact).
_SECRET_KV = re.compile(r"""(?ix)
    (
      ["']?
      \b(?:[a-z0-9_]*(?:password|passwd|passphrase|secret)[a-z0-9_]*
         |api[_-]?key|private[_-]?key|access[_-]?token|refresh[_-]?token
         |bot[_-]?token|auth[_-]?token|hub[_-]?token|telegram[_-]?token)
      ["']?
      \s*[:=]\s*
    )
    (?:"[^"]*"|'[^']*'|[^\s,;&)}\]]+)
    """)
# ?token=<credential> in a URL (e.g. hummingbot-api WS handshake). Narrow: 12+ chars
# so ?token=SOL stays readable.
_URL_QUERY_TOKEN = re.compile(r"([?&]token=)[A-Za-z0-9+/=%_.~-]{12,}")


def redact(text: str) -> str:
    """``text`` with bot tokens, URL passwords, query tokens, and secrets removed."""
    text = _BOT_TOKEN.sub(rf"\1:{_REDACTED}", text)
    text = _URL_USERINFO.sub(rf"\1:{_REDACTED}@", text)
    text = _BEARER.sub(rf"\1 {_REDACTED}", text)
    text = _URL_QUERY_TOKEN.sub(rf"\1{_REDACTED}", text)
    return _SECRET_KV.sub(rf"\1{_REDACTED}", text)


class RedactingFormatter(logging.Formatter):
    """A formatter whose output (including rendered tracebacks) passes through :func:`redact`."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def logs_dir() -> Path:
    """Where this deployment's log files live."""
    override = os.environ.get("CONDOR_LOGS_DIR", "").strip()
    if override:
        return Path(override)
    runtime_root = os.environ.get("CONDOR_RUNTIME_ROOT", "").strip()
    if runtime_root:
        return Path(runtime_root) / "logs"
    return Path(__file__).resolve().parent.parent / "logs"


_file_handler: RotatingFileHandler | None = None
_fault_file = None


def setup_file_logging(level: int = logging.INFO) -> Path | None:
    """Attach the rotating file handler, redaction, and faulthandler.

    Idempotent and never raises so an unwritable log directory never blocks boot.
    """
    global _file_handler, _fault_file
    root = logging.getLogger()

    for handler in root.handlers:
        if type(handler.formatter) is logging.Formatter or handler.formatter is None:
            handler.setFormatter(RedactingFormatter(LOG_FORMAT))

    if _file_handler is not None:
        return Path(_file_handler.baseFilename)

    directory = logs_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        handler = RotatingFileHandler(
            directory / LOG_FILENAME,
            maxBytes=MAX_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "File logging is off: could not open %s (%s)", directory, exc
        )
        return None

    handler.setLevel(level)
    handler.setFormatter(RedactingFormatter(LOG_FORMAT))
    root.addHandler(handler)
    _file_handler = handler

    try:
        _fault_file = open(directory / FAULT_FILENAME, "a", encoding="utf-8")
        faulthandler.enable(file=_fault_file, all_threads=True)
    except (OSError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("faulthandler is off: %s", exc)

    return Path(handler.baseFilename)


def _reset_for_tests() -> None:
    """Detach what :func:`setup_file_logging` attached."""
    global _file_handler, _fault_file
    if _file_handler is not None:
        logging.getLogger().removeHandler(_file_handler)
        _file_handler.close()
        _file_handler = None
    if _fault_file is not None:
        try:
            faulthandler.disable()
        finally:
            _fault_file.close()
            _fault_file = None
