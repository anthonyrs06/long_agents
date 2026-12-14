"""Atomic file write helpers.

Ported from upstream hummingbot/condor (condor/fsutil.py, OP-07 / ARCH-148):
- Unique temp file per writer in the target's directory (same-filesystem rename).
- Hidden temp name (.<target>.<random>.tmp) cleaned up on any failure.
- fsync on file and parent directory by default.
- Target's existing file mode preserved (0600 for new files).
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

__all__ = ["atomic_write_bytes", "atomic_write_text", "atomic_write_json", "read_json"]

_NEW_FILE_MODE = 0o600


def atomic_write_bytes(
    path: str | Path, data: bytes, *, fsync: bool = True, mkdir: bool = True
) -> None:
    """Create-or-replace ``path`` with ``data``, atomically."""
    path = Path(path)
    if mkdir:
        path.parent.mkdir(parents=True, exist_ok=True)

    mode = _target_mode(path)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(data)
            if fsync:
                handle.flush()
                os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    if fsync:
        _fsync_dir(path.parent)


def atomic_write_text(
    path: str | Path,
    text: str,
    *,
    encoding: str = "utf-8",
    fsync: bool = True,
    mkdir: bool = True,
) -> None:
    """:func:`atomic_write_bytes` for text. UTF-8 unless told otherwise."""
    atomic_write_bytes(path, text.encode(encoding), fsync=fsync, mkdir=mkdir)


def atomic_write_json(
    path: str | Path,
    data: Any,
    *,
    fsync: bool = True,
    mkdir: bool = True,
    **json_kw: Any,
) -> None:
    """:func:`atomic_write_text` over ``json.dumps(data, **json_kw)``."""
    atomic_write_text(path, json.dumps(data, **json_kw), fsync=fsync, mkdir=mkdir)


def read_json(path: str | Path, default: Any = None) -> Any:
    """Parse ``path`` as JSON; ``default`` only when the file does not exist."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    return json.loads(text)


def _target_mode(path: Path) -> int:
    """Permissions to publish with: the target's own, or ``0600`` if new."""
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return _NEW_FILE_MODE


def _fsync_dir(directory: Path) -> None:
    """Flush the rename itself. Best effort: not every filesystem allows it."""
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
