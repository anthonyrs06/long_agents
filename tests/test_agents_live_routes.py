"""Tests for GET /agents/{slug}/live and /agents/{slug}/memory."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import condor.web.routes.agents as agents_routes
from condor.trading_agent import live_feed
from condor.web.auth import get_current_user
from condor.web.models import WebUser


@pytest.fixture
def client(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(agents_routes.router)
    app.dependency_overrides[get_current_user] = lambda: WebUser(
        id=1, username="test", role="admin"
    )

    strategy = SimpleNamespace(slug="fable", agent_dir=tmp_path, name="Fable")
    monkeypatch.setattr(
        agents_routes, "_get_strategy_by_slug", lambda slug: strategy
    )
    live_feed.reset()
    return TestClient(app), tmp_path


def _fake_engine(running=True, paused=False):
    return SimpleNamespace(
        is_running=running,
        _paused=paused,
        _last_tick_at=1718000000.0,
        get_info=lambda: {
            "agent_id": "fable_1",
            "session_num": 1,
            "status": "paused" if paused else ("running" if running else "stopped"),
            "tick_count": 7,
            "frequency_sec": 300,
            "agent_key": "claude-managed",
            "execution_mode": "loop",
            "daily_pnl": 0.0,
        },
    )


def test_live_with_running_engine(client, monkeypatch):
    tc, tmp_path = client
    monkeypatch.setattr(
        agents_routes, "_get_engines_for_slug", lambda slug: [_fake_engine()]
    )
    live_feed.emit("fable", "tick_start", tick=7, mode="loop")
    live_feed.emit("fable", "text", text="thinking...")

    resp = tc.get("/agents/fable/live")
    assert resp.status_code == 200
    body = resp.json()
    assert body["engine"]["running"] is True
    assert body["engine"]["paused"] is False
    assert body["engine"]["tick_count"] == 7
    assert body["engine"]["frequency_sec"] == 300
    assert body["engine"]["agent_key"] == "claude-managed"
    assert body["managed"] is None
    assert [e["type"] for e in body["events"]] == ["tick_start", "text"]


def test_live_without_engine(client, monkeypatch):
    tc, _ = client
    monkeypatch.setattr(agents_routes, "_get_engines_for_slug", lambda slug: [])

    resp = tc.get("/agents/fable/live")
    assert resp.status_code == 200
    body = resp.json()
    assert body["engine"] is None
    assert body["events"] == []


def test_live_includes_managed_state(client, monkeypatch):
    tc, tmp_path = client
    monkeypatch.setattr(agents_routes, "_get_engines_for_slug", lambda slug: [])
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "managed_agent.json").write_text(
        json.dumps({"agent_id": "agent_abc", "session_id": "sess_1", "memory_store_id": "ms_1"})
    )

    body = tc.get("/agents/fable/live").json()
    assert body["managed"]["agent_id"] == "agent_abc"
    assert body["managed"]["memory_store_id"] == "ms_1"


def test_live_since_seq_filters_events(client, monkeypatch):
    tc, _ = client
    monkeypatch.setattr(agents_routes, "_get_engines_for_slug", lambda slug: [])
    for i in range(4):
        live_feed.emit("fable", "t", i=i)

    body = tc.get("/agents/fable/live?since_seq=2").json()
    assert [e["seq"] for e in body["events"]] == [3, 4]


# ── /memory ──


class _FakeMemories:
    def __init__(self):
        now = "2026-06-11T10:00:00Z"
        self._items = [
            SimpleNamespace(id="m1", type="memory", path="/memories/playbooks.md", updated_at=now),
            SimpleNamespace(id="m2", type="memory", path="/memories/mistakes.md", updated_at=now),
            SimpleNamespace(id="p1", type="memory_prefix", path="/memories/sub"),
        ]
        self._content = {"m1": "## Playbooks\n- breakout", "m2": "## Mistakes\n- chased chop"}

    def list(self, memory_store_id, depth=10, order_by="path"):
        # Real API rejects depth without order_by=path
        assert order_by == "path"
        items = self._items

        class _Iter:
            def __aiter__(self):
                async def gen():
                    for it in items:
                        yield it
                return gen()

        return _Iter()

    async def retrieve(self, memory_id, *, memory_store_id, view="full"):
        item = next(i for i in self._items if i.id == memory_id)
        return SimpleNamespace(
            path=item.path,
            content=self._content[memory_id],
            updated_at=item.updated_at,
        )


def _fake_sdk():
    return SimpleNamespace(
        beta=SimpleNamespace(
            memory_stores=SimpleNamespace(memories=_FakeMemories())
        )
    )


def test_memory_not_available_without_state(client, monkeypatch):
    tc, _ = client
    resp = tc.get("/agents/fable/memory")
    assert resp.status_code == 200
    assert resp.json() == {"available": False, "documents": []}


def test_memory_lists_documents(client, monkeypatch):
    tc, tmp_path = client
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "managed_agent.json").write_text(
        json.dumps({"memory_store_id": "ms_1"})
    )
    monkeypatch.setattr(agents_routes, "_get_anthropic_sdk", _fake_sdk)
    agents_routes._PERF_CACHE.clear()

    resp = tc.get("/agents/fable/memory")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    docs = {d["path"]: d for d in body["documents"]}
    assert docs["/memories/playbooks.md"]["content"].startswith("## Playbooks")
    assert docs["/memories/mistakes.md"]["updated_at"]
    # Prefixes (directories) are not documents
    assert len(body["documents"]) == 2


def test_memory_is_cached(client, monkeypatch):
    tc, tmp_path = client
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "managed_agent.json").write_text(
        json.dumps({"memory_store_id": "ms_1"})
    )
    calls = {"n": 0}

    def counting_sdk():
        calls["n"] += 1
        return _fake_sdk()

    monkeypatch.setattr(agents_routes, "_get_anthropic_sdk", counting_sdk)
    agents_routes._PERF_CACHE.clear()

    tc.get("/agents/fable/memory")
    tc.get("/agents/fable/memory")
    assert calls["n"] == 1
