"""TDD: HummingbotExecutionAdapter timeout and error classification."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import multidict
import pytest
from yarl import URL

from condor.webhook.adapter import (
    CreateResult,
    HummingbotExecutionAdapter,
    StopResult,
    build_adapter,
    classify_error,
)
from condor.webhook.config import WebhookSettings


class _FakeResponseError(aiohttp.ClientResponseError):
    def __init__(self, status: int, message: str = "err"):
        headers = multidict.CIMultiDictProxy(multidict.CIMultiDict())
        request_info = aiohttp.RequestInfo(
            url=URL("http://hb/api"),
            method="POST",
            headers=headers,
            real_url=URL("http://hb/api"),
        )
        super().__init__(
            request_info=request_info,
            history=(),
            status=status,
            message=message,
        )


def test_classify_error_4xx_is_permanent():
    assert classify_error(_FakeResponseError(400, "validation")) == "permanent"
    assert classify_error(_FakeResponseError(422, "bad config")) == "permanent"


def test_classify_error_5xx_is_transient():
    assert classify_error(_FakeResponseError(500, "boom")) == "transient"
    assert classify_error(_FakeResponseError(503, "unavailable")) == "transient"


def test_classify_error_connect_refused_is_transient():
    try:
        key = aiohttp.client_reqrep.ConnectionKey(
            "localhost",
            80,
            is_ssl=False,
            ssl=None,
            proxy=None,
            proxy_auth=None,
            proxy_headers_hash=None,
        )
        exc: BaseException = aiohttp.ClientConnectorError(
            key, OSError("Connection refused")
        )
    except Exception:
        exc = ConnectionRefusedError("Connection refused")
    assert classify_error(exc) == "transient"


def test_classify_error_timeout_is_ambiguous():
    assert classify_error(asyncio.TimeoutError()) == "ambiguous"
    assert classify_error(TimeoutError("timed out")) == "ambiguous"


def test_classify_error_server_disconnect_after_send_is_ambiguous():
    assert classify_error(aiohttp.ServerDisconnectedError()) == "ambiguous"


def test_create_timeout_returns_ambiguous():
    async def slow_create(*_a, **_k):
        await asyncio.sleep(10)
        return {"executor_id": "late"}

    client = AsyncMock()
    client.executors.create_executor = slow_create

    async def get_client(_server: str):
        return client

    adapter = build_adapter(
        get_client_fn=get_client,
        settings=WebhookSettings(hummingbot_timeout_sec=0.05),
    )

    async def run():
        return await adapter.create_executor(
            "local",
            "master_account",
            {"trading_pair": "BTC-USD", "side": 1, "amount": 0.01},
        )

    result = asyncio.run(run())
    assert isinstance(result, CreateResult)
    assert result.status == "ambiguous"
    assert result.executor_id is None


def test_create_4xx_returns_permanent():
    async def bad_create(*_a, **_k):
        raise _FakeResponseError(400, "amount too small")

    client = AsyncMock()
    client.executors.create_executor = bad_create

    async def get_client(_server: str):
        return client

    adapter = build_adapter(get_client_fn=get_client)

    async def run():
        return await adapter.create_executor("local", "master_account", {"amount": 0})

    result = asyncio.run(run())
    assert result.status == "permanent"
    assert "amount" in (result.error or "").lower() or "400" in (result.error or "")


def test_create_5xx_returns_transient():
    async def boom(*_a, **_k):
        raise _FakeResponseError(502, "bad gateway")

    client = AsyncMock()
    client.executors.create_executor = boom

    async def get_client(_server: str):
        return client

    adapter = build_adapter(get_client_fn=get_client)
    result = asyncio.run(
        adapter.create_executor("local", "master_account", {"amount": 1})
    )
    assert result.status == "transient"


def test_create_ok_returns_executor_id():
    async def ok_create(*_a, **_k):
        return {"executor_id": "ex-123", "status": "running"}

    client = AsyncMock()
    client.executors.create_executor = ok_create

    async def get_client(_server: str):
        return client

    adapter = build_adapter(get_client_fn=get_client)
    result = asyncio.run(
        adapter.create_executor(
            "local", "master_account", {"trading_pair": "BTC-USD"}
        )
    )
    assert result.status == "ok"
    assert result.executor_id == "ex-123"


def test_list_executors_normalizes_and_filters_controller():
    async def fetch_all(client, **filters):
        return [
            {
                "executor_id": "a",
                "status": "RUNNING",
                "controller_id": "ctrl-1",
                "config": {
                    "trading_pair": "BTC-USD",
                    "side": 1,
                    "amount": 0.01,
                    "controller_id": "ctrl-1",
                },
                "timestamp": 1000.0,
            },
            {
                "id": "b",
                "executor_status": "terminated",
                "config": {"controller_id": "ctrl-2", "trading_pair": "ETH-USD"},
            },
            {
                "executor_id": "c",
                "status": "active",
                "controller_id": "ctrl-1",
                "config": {"trading_pair": "BTC-USD", "side": 2, "amount": 0.02},
            },
        ]

    client = object()

    async def get_client(_server: str):
        return client

    adapter = build_adapter(get_client_fn=get_client)
    import condor.webhook.adapter as adapter_mod

    original = adapter_mod.fetch_all_executors
    adapter_mod.fetch_all_executors = fetch_all
    try:
        items = asyncio.run(adapter.list_executors("local", "ctrl-1"))
    finally:
        adapter_mod.fetch_all_executors = original

    assert len(items) == 2
    assert {i.executor_id for i in items} == {"a", "c"}
    assert all(i.controller_id == "ctrl-1" for i in items)
    by_id = {i.executor_id: i for i in items}
    assert by_id["a"].trading_pair == "BTC-USD"
    assert by_id["a"].side == 1
    assert by_id["a"].amount == pytest.approx(0.01)


def test_stop_executor_ok_and_permanent():
    calls: list[dict[str, Any]] = []

    async def stop(client, executor_id, keep_position=False):
        calls.append({"id": executor_id, "keep": keep_position})
        if executor_id == "missing":
            raise _FakeResponseError(404, "not found")
        return {"status": "ok"}

    client = object()

    async def get_client(_server: str):
        return client

    adapter = build_adapter(get_client_fn=get_client)
    import condor.webhook.adapter as adapter_mod

    original = adapter_mod.ensure_executor_stopped
    adapter_mod.ensure_executor_stopped = stop
    try:

        async def run():
            ok = await adapter.stop_executor("local", "ex-1", keep_position=True)
            bad = await adapter.stop_executor("local", "missing")
            return ok, bad

        ok, bad = asyncio.run(run())
    finally:
        adapter_mod.ensure_executor_stopped = original

    assert isinstance(ok, StopResult)
    assert ok.status == "ok"
    assert calls[0]["keep"] is True
    assert bad.status == "ok"
    assert bad.raw and bad.raw.get("already_stopped") is True


def test_create_passes_top_level_controller_id():
    captured: dict[str, Any] = {}

    async def ok_create(*_a, **kwargs):
        captured.update(kwargs)
        return {"executor_id": "ex-cid", "status": "running"}

    client = AsyncMock()
    client.executors.create_executor = ok_create

    async def get_client(_server: str):
        return client

    adapter = build_adapter(get_client_fn=get_client)
    result = asyncio.run(
        adapter.create_executor(
            "local",
            "master_account",
            {
                "trading_pair": "BTC-USD",
                "controller_id": "tv_webhook_s1",
                "side": 1,
            },
        )
    )
    assert result.status == "ok"
    assert captured.get("controller_id") == "tv_webhook_s1"
    cfg = captured.get("executor_config") or {}
    assert cfg.get("controller_id") == "tv_webhook_s1"
    assert captured.get("account_name") == "master_account"


def test_build_adapter_returns_protocol_instance():
    adapter = build_adapter(get_client_fn=AsyncMock())
    assert isinstance(adapter, HummingbotExecutionAdapter)
    assert hasattr(adapter, "list_executors")
    assert hasattr(adapter, "create_executor")
    assert hasattr(adapter, "stop_executor")
