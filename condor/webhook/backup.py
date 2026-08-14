"""Helpers for online SQLite backup of the webhook durable inbox."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from condor.webhook.repository import WebhookRepository


def run_backup(repo: WebhookRepository, dest_dir: Path | str) -> Path:
    """Backup ``repo`` into ``dest_dir`` with a timestamped filename.

    Returns the path written via :meth:`WebhookRepository.backup_to`.
    """
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = dest / f"webhooks-{stamp}.db"
    return repo.backup_to(target)


def verify_backup(path: Path | str) -> bool:
    """Open a backup file and run ``PRAGMA integrity_check``."""
    db_path = Path(path)
    if not db_path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return bool(row) and str(row[0]).lower() == "ok"
