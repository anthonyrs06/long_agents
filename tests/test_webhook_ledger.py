"""TDD: TradeLedger.read_events + CloseWatcher poll default."""

from __future__ import annotations

from condor.webhook.ledger import TradeLedger
from condor.webhook.watcher import CloseWatcher, _default_poll_sec


def test_read_events_empty(tmp_path):
    ledger = TradeLedger(tmp_path)
    assert ledger.read_events("missing") == []


def test_read_events_newest_first_and_limit(tmp_path):
    ledger = TradeLedger(tmp_path)
    for i in range(5):
        ledger.append_event("tv_btc", {"event": "entry", "n": i})
    events = ledger.read_events("tv_btc", limit=3)
    assert len(events) == 3
    assert [e["n"] for e in events] == [4, 3, 2]
    assert all("ts" in e for e in events)


def test_default_poll_sec_is_15s(monkeypatch, tmp_path):
    monkeypatch.delenv("WEBHOOK_WATCHER_POLL_SEC", raising=False)
    assert _default_poll_sec() == 15.0
    w = CloseWatcher(trades_root=tmp_path)
    assert w.poll_sec == 15.0


def test_poll_sec_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("WEBHOOK_WATCHER_POLL_SEC", "120")
    assert _default_poll_sec() == 120.0
    w = CloseWatcher(trades_root=tmp_path)
    assert w.poll_sec == 120.0
