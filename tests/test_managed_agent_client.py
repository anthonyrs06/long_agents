"""Tests for ManagedAgentClient -- Claude Managed Agents provider.

All Anthropic SDK calls are faked; no network access.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from condor.acp.client import (
    PromptDone,
    TextChunk,
    ToolCallEvent,
    ToolCallUpdate,
)
from condor.acp.managed_agent_client import (
    DEFAULT_MANAGED_MODEL,
    ManagedAgentClient,
    is_managed_agent_key,
    resolve_managed_model,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

def _ev(**kw):
    return SimpleNamespace(**kw)


def _text_block(text):
    return SimpleNamespace(type="text", text=text)


class _FakeStream:
    """Async-iterable stand-in for a static list (used for list() pagination)."""

    def __init__(self, events):
        self._events = list(events)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)

    async def close(self):
        pass


class _FakeEventStream:
    """SSE stand-in. Mirrors the real stream: any stale history first, then an
    echo of the user.message we send, then the scripted turn events."""

    def __init__(self, sdk):
        self._sdk = sdk
        self._queue = None

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._queue is None:
            # Block until prompt_stream() has sent its user.message
            while not self._sdk.user_message_ids:
                await asyncio.sleep(0)
            echo = _ev(type="user.message", id=self._sdk.user_message_ids[0], content=[])
            self._queue = list(self._sdk.stale_events) + [echo] + list(self._sdk._stream_events)
        if not self._queue:
            raise StopAsyncIteration
        return self._queue.pop(0)

    async def close(self):
        pass


class _FakeSDK:
    """Minimal async stand-in for anthropic.AsyncAnthropic covering Managed Agents."""

    def __init__(self, stream_events=None):
        self.created_agents: list[dict] = []
        self.created_sessions: list[dict] = []
        self.created_stores: list[dict] = []
        self.created_envs: list[dict] = []
        self.archived_agents: list[str] = []
        self.deleted_sessions: list[str] = []
        self.sent_events: list[dict] = []
        self.user_message_ids: list[str] = []
        self.stale_events: list = []
        self.existing_envs: list = []
        self.existing_stores: list = []
        self.session_status = "idle"
        self._stream_events = stream_events or []
        self._counter = 0
        self.beta = self._build_beta()

    def _next_id(self, prefix):
        self._counter += 1
        return f"{prefix}_{self._counter:03d}"

    def _build_beta(self):
        sdk = self

        class _Agents:
            async def create(self, **kw):
                sdk.created_agents.append(kw)
                return _ev(id=sdk._next_id("agent"))

            async def archive(self, agent_id, **kw):
                sdk.archived_agents.append(agent_id)
                return _ev(id=agent_id, archived_at="now")

        class _Envs:
            async def create(self, **kw):
                sdk.created_envs.append(kw)
                return _ev(id=sdk._next_id("env"), name=kw.get("name"))

            def list(self, **kw):
                return _FakeStream(list(sdk.existing_envs))

        class _Stores:
            async def create(self, **kw):
                sdk.created_stores.append(kw)
                return _ev(id=sdk._next_id("store"), name=kw.get("name"))

            def list(self, **kw):
                return _FakeStream(list(sdk.existing_stores))

        class _Events:
            async def send(self, session_id, *, events, **kw):
                sdk.sent_events.append({"session_id": session_id, "events": events})
                data = []
                for e in events:
                    evt = _ev(id=sdk._next_id("evt"), type=e.get("type"))
                    if e.get("type") == "user.message":
                        sdk.user_message_ids.append(evt.id)
                    data.append(evt)
                return _ev(data=data)

            def stream(self, session_id, **kw):
                return _FakeEventStream(sdk)

        class _Sessions:
            events = _Events()

            async def create(self, **kw):
                sdk.created_sessions.append(kw)
                return _ev(id=sdk._next_id("session"), status="idle")

            async def retrieve(self, session_id, **kw):
                return _ev(id=session_id, status=sdk.session_status, archived_at=None)

            async def delete(self, session_id, **kw):
                sdk.deleted_sessions.append(session_id)
                return _ev(id=session_id, type="session.deleted")

        return _ev(
            agents=_Agents(),
            environments=_Envs(),
            memory_stores=_Stores(),
            sessions=_Sessions(),
        )


class _FakeBridge:
    def __init__(self, result=("tool-ok", False)):
        self.started = False
        self.stopped = False
        self.calls: list[tuple[str, dict]] = []
        self.custom_tool_defs = [
            {"type": "custom", "name": "manage_executors", "description": "d",
             "input_schema": {"type": "object", "properties": {}}}
        ]
        self._result = result

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        return self._result


def _make_client(tmp_path, sdk=None, bridge=None, **kw):
    defaults = dict(
        model="claude-fable-5",
        system_prompt="You are a trading brain.",
        agent_name="Fable BTC Perp Brain",
        slug="fable_btc_perp_brain",
        agent_dir=tmp_path,
        sdk_client=sdk or _FakeSDK(),
        bridge=bridge or _FakeBridge(),
    )
    defaults.update(kw)
    return ManagedAgentClient(**defaults)


def _run_stream(client, text="tick"):
    async def go():
        events = []
        async for ev in client.prompt_stream(text):
            events.append(ev)
        return events
    return asyncio.run(go())


# ---------------------------------------------------------------------------
# agent_key routing helpers
# ---------------------------------------------------------------------------

def test_is_managed_agent_key():
    assert is_managed_agent_key("claude-managed")
    assert is_managed_agent_key("claude-managed:claude-fable-5")
    assert not is_managed_agent_key("claude-code")
    assert not is_managed_agent_key("anthropic:claude-sonnet-4-6")
    assert not is_managed_agent_key("")


def test_resolve_managed_model_prefers_inline_key():
    assert resolve_managed_model("claude-managed:claude-fable-5", "") == "claude-fable-5"


def test_resolve_managed_model_falls_back_to_config_then_default():
    assert resolve_managed_model("claude-managed", "claude-fable-5") == "claude-fable-5"
    assert resolve_managed_model("claude-managed", "") == DEFAULT_MANAGED_MODEL


# ---------------------------------------------------------------------------
# Provisioning + state persistence
# ---------------------------------------------------------------------------

def test_start_provisions_agent_env_store_session(tmp_path):
    sdk = _FakeSDK()
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())

    assert len(sdk.created_agents) == 1
    agent_kw = sdk.created_agents[0]
    assert agent_kw["model"] == "claude-fable-5"
    assert agent_kw["system"] == "You are a trading brain."
    tool_types = [t.get("type") for t in agent_kw["tools"]]
    assert "agent_toolset_20260401" in tool_types
    assert "custom" in tool_types

    assert len(sdk.created_envs) == 1
    assert len(sdk.created_stores) == 1
    assert len(sdk.created_sessions) == 1
    sess_kw = sdk.created_sessions[0]
    resources = sess_kw["resources"]
    assert resources[0]["type"] == "memory_store"
    assert resources[0]["access"] == "read_write"

    asyncio.run(client.stop())


def test_start_disables_web_tools(tmp_path):
    sdk = _FakeSDK()
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    toolset = next(t for t in sdk.created_agents[0]["tools"] if t.get("type") == "agent_toolset_20260401")
    disabled = {c["name"] for c in toolset.get("configs", []) if c.get("enabled") is False}
    assert {"web_search", "web_fetch"} <= disabled


def test_state_file_persisted_and_reused(tmp_path):
    sdk = _FakeSDK()
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    asyncio.run(client.stop())

    state_path = tmp_path / "state" / "managed_agent.json"
    assert state_path.exists()
    state = json.loads(state_path.read_text())
    assert state["agent_id"] == "agent_001"
    assert state["session_id"]
    assert state["memory_store_id"]

    # Second client with same fingerprint: no new agent, no new session
    sdk2 = _FakeSDK()
    client2 = _make_client(tmp_path, sdk=sdk2)
    asyncio.run(client2.start())
    asyncio.run(client2.stop())
    assert sdk2.created_agents == []
    assert sdk2.created_sessions == []


def test_changed_fingerprint_creates_new_agent_and_session(tmp_path):
    client = _make_client(tmp_path)
    asyncio.run(client.start())
    asyncio.run(client.stop())

    sdk2 = _FakeSDK()
    client2 = _make_client(tmp_path, sdk=sdk2, system_prompt="DIFFERENT")
    asyncio.run(client2.start())
    asyncio.run(client2.stop())
    assert len(sdk2.created_agents) == 1
    assert len(sdk2.created_sessions) == 1


def test_terminated_session_is_replaced(tmp_path):
    client = _make_client(tmp_path)
    asyncio.run(client.start())
    asyncio.run(client.stop())

    sdk2 = _FakeSDK()
    sdk2.session_status = "terminated"
    client2 = _make_client(tmp_path, sdk=sdk2)
    asyncio.run(client2.start())
    asyncio.run(client2.stop())
    assert len(sdk2.created_sessions) == 1


def test_experiment_mode_uses_ephemeral_session(tmp_path):
    sdk = _FakeSDK()
    client = _make_client(tmp_path, sdk=sdk, persist_session=False)
    asyncio.run(client.start())
    asyncio.run(client.stop())

    # Session created but NOT persisted to state
    assert len(sdk.created_sessions) == 1
    state = json.loads((tmp_path / "state" / "managed_agent.json").read_text())
    assert state.get("session_id") in (None, "")
    # Memory store still attached so dry runs build memory too
    assert sdk.created_sessions[0]["resources"][0]["type"] == "memory_store"


def test_existing_store_and_env_matched_by_name(tmp_path):
    sdk = _FakeSDK()
    sdk.existing_envs = [_ev(id="env_pre", name="condor-trading", archived_at=None)]
    sdk.existing_stores = [
        _ev(id="store_pre", name="condor-fable_btc_perp_brain-memory", archived_at=None)
    ]
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    asyncio.run(client.stop())
    assert sdk.created_envs == []
    assert sdk.created_stores == []
    assert sdk.created_sessions[0]["environment_id"] == "env_pre"
    assert sdk.created_sessions[0]["resources"][0]["memory_store_id"] == "store_pre"


# ---------------------------------------------------------------------------
# prompt_stream event mapping
# ---------------------------------------------------------------------------

def _idle(stop="end_turn"):
    return _ev(type="session.status_idle", id="evt_idle", stop_reason=_ev(type=stop))


def test_prompt_stream_maps_text_and_done(tmp_path):
    events = [
        _ev(type="session.status_running", id="evt_r"),
        _ev(type="agent.message", id="evt_m", content=[_text_block("FLAT — chop gate.")]),
        _idle(),
    ]
    sdk = _FakeSDK(stream_events=events)
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    out = _run_stream(client)
    asyncio.run(client.stop())

    texts = [e.text for e in out if isinstance(e, TextChunk)]
    assert texts == ["FLAT — chop gate."]
    assert isinstance(out[-1], PromptDone)
    assert out[-1].stop_reason == "end_turn"

    # the user.message was sent to the session
    sent = sdk.sent_events[0]["events"][0]
    assert sent["type"] == "user.message"
    assert sent["content"][0]["text"] == "tick"


def test_prompt_stream_dispatches_custom_tool_and_returns_result(tmp_path):
    events = [
        _ev(type="agent.custom_tool_use", id="ctu_1", name="manage_executors",
            input={"action": "list"}),
        _idle("requires_action"),
        _ev(type="agent.message", id="evt_m", content=[_text_block("done")]),
        _idle(),
    ]
    sdk = _FakeSDK(stream_events=events)
    bridge = _FakeBridge(result=("executor list...", False))
    client = _make_client(tmp_path, sdk=sdk, bridge=bridge)
    asyncio.run(client.start())
    out = _run_stream(client)
    asyncio.run(client.stop())

    assert bridge.calls == [("manage_executors", {"action": "list"})]

    tool_events = [e for e in out if isinstance(e, ToolCallEvent)]
    assert tool_events[0].title == "manage_executors"
    assert tool_events[0].status == "in_progress"
    updates = [e for e in out if isinstance(e, ToolCallUpdate)]
    assert updates[0].status == "completed"
    assert "executor list" in updates[0].output

    # tool result was sent back to the session
    result_events = [
        e for batch in sdk.sent_events for e in batch["events"]
        if e.get("type") == "user.custom_tool_result"
    ]
    assert len(result_events) == 1
    assert result_events[0]["custom_tool_use_id"] == "ctu_1"
    assert result_events[0]["is_error"] is False


def test_prompt_stream_permission_denial_blocks_tool(tmp_path):
    async def deny_all(tool_call, options):
        return {
            "outcome": {"outcome": "cancelled"},
            "block_reason": "execution_mode=dry_run blocks manage_executors(create)",
        }

    events = [
        _ev(type="agent.custom_tool_use", id="ctu_1", name="manage_executors",
            input={"action": "create", "executor_config": {}}),
        _ev(type="agent.message", id="evt_m", content=[_text_block("blocked, holding")]),
        _idle(),
    ]
    sdk = _FakeSDK(stream_events=events)
    bridge = _FakeBridge()
    client = _make_client(tmp_path, sdk=sdk, bridge=bridge, permission_callback=deny_all)
    asyncio.run(client.start())
    out = _run_stream(client)
    asyncio.run(client.stop())

    # Bridge never called
    assert bridge.calls == []
    blocked = [e for e in out if isinstance(e, ToolCallEvent) and e.status == "blocked"]
    assert len(blocked) == 1
    # Error result sent back so the model knows it was blocked
    result_events = [
        e for batch in sdk.sent_events for e in batch["events"]
        if e.get("type") == "user.custom_tool_result"
    ]
    assert result_events[0]["is_error"] is True
    assert "dry_run" in result_events[0]["content"][0]["text"]


def test_prompt_stream_session_error_yields_error_done(tmp_path):
    events = [
        _ev(type="session.error", id="evt_e",
            error=_ev(type="model_overloaded", message="overloaded")),
    ]
    sdk = _FakeSDK(stream_events=events)
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    out = _run_stream(client)
    asyncio.run(client.stop())
    assert isinstance(out[-1], PromptDone)
    assert out[-1].stop_reason == "error"


def test_prompt_stream_skips_stale_history_before_sent_message(tmp_path):
    """If the SSE stream replays history, events before our user.message are ignored."""
    sdk = _FakeSDK(stream_events=[
        _ev(type="agent.message", id="new_1", content=[_text_block("NEW")]),
        _idle(),
    ])
    sdk.stale_events = [
        _ev(type="agent.message", id="stale_1", content=[_text_block("OLD TICK")]),
        _idle(),  # stale idle from a previous turn -- must NOT end our stream
    ]
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    out = _run_stream(client)
    asyncio.run(client.stop())

    texts = [e.text for e in out if isinstance(e, TextChunk)]
    assert texts == ["NEW"]


def test_stop_leaves_session_alive_and_closes_bridge(tmp_path):
    sdk = _FakeSDK()
    bridge = _FakeBridge()
    client = _make_client(tmp_path, sdk=sdk, bridge=bridge)
    asyncio.run(client.start())
    asyncio.run(client.stop())
    assert bridge.stopped
    # Persistent session is NOT deleted -- it carries the conversation
    assert sdk.deleted_sessions == []
    # State still holds the session for the next tick
    state = json.loads((tmp_path / "state" / "managed_agent.json").read_text())
    assert state["session_id"]


# ---------------------------------------------------------------------------
# Hosted-resource cleanup
# ---------------------------------------------------------------------------

def test_stop_deletes_ephemeral_session(tmp_path):
    """Experiment sessions (persist_session=False) are deleted on stop."""
    sdk = _FakeSDK()
    client = _make_client(tmp_path, sdk=sdk, persist_session=False)
    asyncio.run(client.start())
    asyncio.run(client.stop())
    assert len(sdk.deleted_sessions) == 1
    assert sdk.deleted_sessions[0].startswith("session_")


def test_stop_survives_session_delete_failure(tmp_path):
    sdk = _FakeSDK()

    async def _boom(session_id, **kw):
        raise RuntimeError("api down")

    sdk.beta.sessions.delete = _boom
    bridge = _FakeBridge()
    client = _make_client(tmp_path, sdk=sdk, bridge=bridge, persist_session=False)
    asyncio.run(client.start())
    asyncio.run(client.stop())  # must not raise
    assert bridge.stopped


def test_changed_fingerprint_archives_superseded_agent(tmp_path):
    client = _make_client(tmp_path)
    asyncio.run(client.start())
    asyncio.run(client.stop())

    sdk2 = _FakeSDK()
    client2 = _make_client(tmp_path, sdk=sdk2, system_prompt="DIFFERENT")
    asyncio.run(client2.start())
    asyncio.run(client2.stop())
    # Old agent (agent_001 from the first SDK) archived when replaced
    assert sdk2.archived_agents == ["agent_001"]


def test_first_provision_archives_nothing(tmp_path):
    sdk = _FakeSDK()
    client = _make_client(tmp_path, sdk=sdk)
    asyncio.run(client.start())
    asyncio.run(client.stop())
    assert sdk.archived_agents == []


def test_archive_failure_does_not_block_provisioning(tmp_path):
    client = _make_client(tmp_path)
    asyncio.run(client.start())
    asyncio.run(client.stop())

    sdk2 = _FakeSDK()

    async def _boom(agent_id, **kw):
        raise RuntimeError("api down")

    sdk2.beta.agents.archive = _boom
    client2 = _make_client(tmp_path, sdk=sdk2, system_prompt="DIFFERENT")
    asyncio.run(client2.start())  # must not raise
    asyncio.run(client2.stop())
    assert len(sdk2.created_agents) == 1
