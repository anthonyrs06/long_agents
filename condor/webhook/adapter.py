"""Typed Hummingbot execution adapter with timeout and error classification."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

import aiohttp

from condor.fetchers.executors import create_executor as create_executor_api
from condor.fetchers.executors import fetch_all_executors
from condor.fetchers.executors import get_executor_detail as get_executor_detail_api
from condor.fetchers.executors import ensure_executor_stopped
from condor.fetchers.executors import stop_executor as stop_executor_api
from condor.webhook.config import WebhookSettings, load_webhook_settings
from condor.webhook.runtime import _get_client

log = logging.getLogger(__name__)

_TERMINATED = frozenset({"terminated", "completed", "failed", "stopped", "closed"})

StatusClass = str  # ok | transient | permanent | ambiguous

GetClientFn = Callable[[str], Awaitable[Any]]


@dataclass(frozen=True)
class NormalizedExecutor:
    executor_id: str
    controller_id: str
    status: str
    trading_pair: str | None = None
    side: int | None = None
    amount: float | None = None
    created_at: float | None = None
    close_type: str | None = None
    pnl: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CreateResult:
    status: StatusClass
    executor_id: str | None = None
    error: str | None = None
    raw: dict[str, Any] | None = None


@dataclass(frozen=True)
class StopResult:
    status: StatusClass
    error: str | None = None
    raw: dict[str, Any] | None = None


@runtime_checkable
class HummingbotExecutionAdapter(Protocol):
    async def list_executors(
        self, server: str, controller_id: str
    ) -> list[NormalizedExecutor]: ...

    async def create_executor(
        self, server: str, account_name: str, config: dict[str, Any]
    ) -> CreateResult: ...

    async def stop_executor(
        self, server: str, executor_id: str, keep_position: bool = False
    ) -> StopResult: ...

    async def get_executor(
        self, server: str, executor_id: str
    ) -> NormalizedExecutor | None: ...


def classify_error(exc: BaseException) -> StatusClass:
    """Classify an exception for submission / retry decisions.

    - Clear HTTP 4xx → permanent
    - HTTP 5xx → transient
    - Network failure before a connection is established → transient
    - Timeout / disconnect after a request may have been sent → ambiguous
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "ambiguous"

    if isinstance(exc, aiohttp.ClientResponseError):
        if 400 <= int(exc.status) < 500:
            return "permanent"
        if int(exc.status) >= 500:
            return "transient"
        return "transient"

    # Could not connect at all — safe to treat as pre-send / retryable.
    if isinstance(exc, aiohttp.ClientConnectorError):
        return "transient"

    # Connection was up; request may have been accepted.
    if isinstance(
        exc,
        (
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientPayloadError,
            aiohttp.ServerTimeoutError,
        ),
    ):
        return "ambiguous"

    if isinstance(exc, aiohttp.ClientConnectionError):
        # Generic connection errors after handshake are ambiguous for creates.
        return "ambiguous"

    if isinstance(exc, (ConnectionRefusedError, ConnectionResetError, BrokenPipeError)):
        if isinstance(exc, ConnectionRefusedError):
            return "transient"
        return "ambiguous"

    if isinstance(exc, OSError):
        # DNS / unreachable often surface as OSError subclasses before send.
        errno_name = getattr(exc, "errno", None)
        msg = str(exc).lower()
        if "refused" in msg or "name or service not known" in msg or "nodename" in msg:
            return "transient"
        if errno_name in {61, 111}:  # ECONNREFUSED (mac/linux)
            return "transient"
        return "ambiguous"

    return "transient"


def _executor_id(ex: dict[str, Any]) -> str:
    return str(ex.get("executor_id") or ex.get("id") or "")


def _controller_id(ex: dict[str, Any]) -> str:
    return str(
        (ex.get("config") or {}).get("controller_id")
        or ex.get("controller_id")
        or ""
    )


def _trading_pair(ex: dict[str, Any]) -> str | None:
    cfg = ex.get("config") or {}
    raw = cfg.get("trading_pair") or ex.get("trading_pair")
    return str(raw) if raw else None


def _side(ex: dict[str, Any]) -> int | None:
    from condor.webhook.sides import executor_side_from_dict

    return executor_side_from_dict(ex)


def _amount(ex: dict[str, Any]) -> float | None:
    cfg = ex.get("config") or {}
    for key in ("amount", "amount_quote", "order_amount"):
        val = cfg.get(key) if cfg.get(key) is not None else ex.get(key)
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                continue
    return None


def _created_at(ex: dict[str, Any]) -> float | None:
    for key in ("timestamp", "created_at", "start_timestamp", "started_at"):
        val = ex.get(key)
        if val is None:
            continue
        try:
            return float(val)
        except (TypeError, ValueError):
            continue
    return None


def _close_type(ex: dict[str, Any]) -> str | None:
    for key in ("close_type", "close_type_name", "exit_type"):
        val = ex.get(key)
        if val is not None:
            return str(val)
    return None


def _pnl(ex: dict[str, Any]) -> float | None:
    for key in (
        "net_pnl_quote",
        "pnl_quote",
        "realized_pnl_quote",
        "net_pnl",
        "pnl",
        "close_pnl",
    ):
        val = ex.get(key)
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                continue
    return None


def normalize_executor(ex: dict[str, Any]) -> NormalizedExecutor | None:
    eid = _executor_id(ex)
    if not eid:
        return None
    status = str(ex.get("status") or ex.get("executor_status") or "").lower()
    return NormalizedExecutor(
        executor_id=eid,
        controller_id=_controller_id(ex),
        status=status,
        trading_pair=_trading_pair(ex),
        side=_side(ex),
        amount=_amount(ex),
        created_at=_created_at(ex),
        close_type=_close_type(ex),
        pnl=_pnl(ex),
        raw=ex,
    )


def _extract_executor_id(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in ("executor_id", "id"):
        if result.get(key):
            return str(result[key])
    data = result.get("data")
    if isinstance(data, dict):
        for key in ("executor_id", "id"):
            if data.get(key):
                return str(data[key])
    return None


class DefaultHummingbotExecutionAdapter:
    """Concrete adapter wrapping Hummingbot clients with bounded timeouts."""

    def __init__(
        self,
        *,
        get_client_fn: GetClientFn | None = None,
        settings: WebhookSettings | None = None,
    ) -> None:
        self._get_client = get_client_fn or _get_client
        self._settings = settings or load_webhook_settings()

    @property
    def timeout_sec(self) -> float:
        return float(self._settings.hummingbot_timeout_sec)

    async def _with_timeout(self, coro: Awaitable[Any]) -> Any:
        return await asyncio.wait_for(coro, timeout=self.timeout_sec)

    async def list_executors(
        self, server: str, controller_id: str
    ) -> list[NormalizedExecutor]:
        client = await self._get_client(server)

        async def _fetch() -> list[dict[str, Any]]:
            try:
                items = await fetch_all_executors(client, controller_ids=[controller_id])
            except TypeError:
                items = await fetch_all_executors(client)
            return list(items or [])

        try:
            items = await self._with_timeout(_fetch())
        except Exception:
            log.exception("list_executors failed server=%s controller=%s", server, controller_id)
            raise

        out: list[NormalizedExecutor] = []
        for ex in items:
            if not isinstance(ex, dict):
                continue
            got = _controller_id(ex)
            if got != controller_id:
                log.warning(
                    "list_executors controller mismatch requested=%s got=%s eid=%s",
                    controller_id,
                    got,
                    str(ex.get("executor_id") or ex.get("id") or "")[:12],
                )
                continue
            norm = normalize_executor(ex)
            if norm is not None:
                out.append(norm)
        return out

    async def get_executor(
        self, server: str, executor_id: str
    ) -> NormalizedExecutor | None:
        client = await self._get_client(server)

        async def _fetch() -> dict[str, Any] | None:
            try:
                return await client.executors.get_executor(executor_id=executor_id)
            except Exception as exc:
                msg = str(exc).lower()
                if "404" in msg or "not found" in msg:
                    return None
                raise

        try:
            raw = await self._with_timeout(_fetch())
        except Exception:
            log.exception("get_executor failed server=%s id=%s", server, executor_id)
            raise
        if not isinstance(raw, dict):
            return None
        return normalize_executor(raw)

    async def create_executor(
        self, server: str, account_name: str, config: dict[str, Any]
    ) -> CreateResult:
        try:
            client = await self._get_client(server)
        except Exception as exc:
            # Client acquisition failures are pre-send.
            status = classify_error(exc)
            if status == "ambiguous":
                status = "transient"
            return CreateResult(status=status, error=str(exc)[:500])

        async def _create() -> Any:
            cid = str(config.get("controller_id") or "")
            try:
                kwargs: dict[str, Any] = {
                    "executor_config": config,
                    "account_name": account_name,
                }
                if cid:
                    kwargs["controller_id"] = cid
                return await client.executors.create_executor(**kwargs)
            except TypeError:
                if cid:
                    log.warning(
                        "create_executor client rejected controller_id kwarg; embedding only cid=%s",
                        cid[:40],
                    )
                try:
                    return await client.executors.create_executor(
                        executor_config=config,
                        account_name=account_name,
                    )
                except TypeError:
                    return await create_executor_api(
                        client, config, account_name=account_name
                    )

        try:
            result = await self._with_timeout(_create())
        except Exception as exc:
            status = classify_error(exc)
            # After POST begins, timeout/disconnect must never be safe-to-retry create.
            if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                status = "ambiguous"
            elif status == "transient" and isinstance(
                exc, (aiohttp.ClientConnectionError, ConnectionError, OSError)
            ) and not isinstance(exc, aiohttp.ClientConnectorError):
                status = "ambiguous"
            log.warning(
                "create_executor classified=%s server=%s error=%s",
                status,
                server,
                str(exc)[:200],
            )
            return CreateResult(status=status, error=str(exc)[:500])

        if isinstance(result, dict) and str(result.get("status") or "").lower() == "error":
            msg = str(result.get("message") or result.get("error") or "create failed")
            # Heuristic: validation messages from wrapper are permanent-ish; leave transient
            # only when clearly connectivity. Default permanent for structured error dicts
            # from create_executor_api which already caught the exception.
            lower = msg.lower()
            if any(x in lower for x in ("timeout", "timed out", "disconnect", "connection reset")):
                return CreateResult(status="ambiguous", error=msg, raw=result)
            if any(x in lower for x in ("connect", "refused", "unreachable", "503", "502", "500")):
                return CreateResult(status="transient", error=msg, raw=result)
            return CreateResult(status="permanent", error=msg, raw=result)

        eid = _extract_executor_id(result)
        if not eid:
            return CreateResult(
                status="ambiguous",
                error="create response missing executor_id",
                raw=result if isinstance(result, dict) else None,
            )
        expected_cid = str(config.get("controller_id") or "")
        returned_cid = ""
        if isinstance(result, dict):
            returned_cid = str(
                result.get("controller_id")
                or (result.get("config") or {}).get("controller_id")
                or ""
            )
        if expected_cid and returned_cid and returned_cid != expected_cid:
            log.warning(
                "create_executor controller mismatch expected=%s returned=%s eid=%s",
                expected_cid,
                returned_cid,
                eid[:12],
            )
        return CreateResult(
            status="ok",
            executor_id=eid,
            raw=result if isinstance(result, dict) else {"result": result},
        )

    async def stop_executor(
        self, server: str, executor_id: str, keep_position: bool = False
    ) -> StopResult:
        try:
            client = await self._get_client(server)
        except Exception as exc:
            status = classify_error(exc)
            if status == "ambiguous":
                status = "transient"
            return StopResult(status=status, error=str(exc)[:500])

        async def _stop() -> Any:
            return await ensure_executor_stopped(
                client, executor_id, keep_position=keep_position
            )

        try:
            result = await self._with_timeout(_stop())
        except Exception as exc:
            msg = str(exc).lower()
            if "404" in msg or "not found" in msg:
                return StopResult(status="ok", raw={"already_stopped": True})
            status = classify_error(exc)
            return StopResult(status=status, error=str(exc)[:500])

        if isinstance(result, dict) and result.get("already_stopped"):
            return StopResult(status="ok", raw=result)

        if isinstance(result, dict) and str(result.get("status") or "").lower() == "error":
            msg = str(result.get("message") or result.get("error") or "stop failed")
            lower = msg.lower()
            if "404" in lower or "not found" in lower:
                return StopResult(status="ok", raw={"already_stopped": True, **result})
            if any(x in lower for x in ("400", "403", "bad request", "permission")):
                return StopResult(status="permanent", error=msg, raw=result)
            return StopResult(status="transient", error=msg, raw=result)

        return StopResult(
            status="ok",
            raw=result if isinstance(result, dict) else {"result": result},
        )


def build_adapter(
    get_client_fn: GetClientFn | None = None,
    *,
    settings: WebhookSettings | None = None,
) -> DefaultHummingbotExecutionAdapter:
    """Factory matching runtime.py client acquisition patterns."""
    return DefaultHummingbotExecutionAdapter(
        get_client_fn=get_client_fn,
        settings=settings,
    )


# Re-export under names tests may patch
__all__ = [
    "CreateResult",
    "DefaultHummingbotExecutionAdapter",
    "HummingbotExecutionAdapter",
    "NormalizedExecutor",
    "StopResult",
    "build_adapter",
    "classify_error",
    "fetch_all_executors",
    "normalize_executor",
    "ensure_executor_stopped",
    "stop_executor_api",
]
