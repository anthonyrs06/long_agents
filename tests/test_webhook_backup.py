"""TDD: webhook SQLite backup helpers."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from condor.webhook.backup import run_backup, verify_backup
from condor.webhook.repository import WebhookRepository


@pytest.fixture
def repo(tmp_path: Path) -> WebhookRepository:
    r = WebhookRepository(tmp_path / "webhooks.db")
    r.open()
    yield r
    r.close()


def test_run_backup_writes_timestamped_file(repo: WebhookRepository, tmp_path: Path):
    dest = tmp_path / "backups"
    path = run_backup(repo, dest)
    assert path.exists()
    assert path.parent == dest
    assert path.name.startswith("webhooks-")
    assert path.suffix == ".db"
    assert verify_backup(path) is True


def test_verify_backup_rejects_corrupt_file(tmp_path: Path):
    bad = tmp_path / "corrupt.db"
    bad.write_bytes(b"not a sqlite database")
    assert verify_backup(bad) is False


def test_backup_roundtrip_preserves_alerts(repo: WebhookRepository, tmp_path: Path):
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:a1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy", "alert_id": "a1"},
        now=time.time(),
    )
    path = run_backup(repo, tmp_path / "backups")
    assert verify_backup(path)

    restored = WebhookRepository(tmp_path / "restored.db")
    # Copy backup into new path and open
    restored.db_path.write_bytes(path.read_bytes())
    restored.open()
    try:
        row = restored.get_alert(accepted.request_id)
        assert row is not None
        assert row["idempotency_key"] == "s1:a1"
    finally:
        restored.close()
