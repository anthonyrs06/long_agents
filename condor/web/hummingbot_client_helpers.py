from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import aiohttp
from fastapi import HTTPException

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Removed from rsi_v1 after Target Trend Pine v5 rewrite (fixed internal ATR).
DEPRECATED_RSI_V1_TT_KEYS = frozenset({
    "tt_target_multiplier",
    "tt_atr_length",
    "tt_atr_smooth",
    "tt_atr_scale",
})


def strip_deprecated_controller_fields(config: dict[str, Any]) -> dict[str, Any]:
    """Drop legacy TT ATR keys that pydantic rejects on current rsi_v1."""
    if not config:
        return config
    return {k: v for k, v in config.items() if k not in DEPRECATED_RSI_V1_TT_KEYS}


def http_error_from_client(exc: Exception) -> HTTPException:
    if isinstance(exc, aiohttp.ClientResponseError):
        detail = exc.message or str(exc)
        url = getattr(getattr(exc, "request_info", None), "url", None)
        if exc.status == 404:
            detail = (
                f"Resource not found on hummingbot-api"
                f"{f' ({url})' if url else ''}: {detail}"
            )
        return HTTPException(status_code=exc.status, detail=detail)
    return HTTPException(status_code=502, detail=str(exc))


def _is_transient_client_error(exc: Exception) -> bool:
    if isinstance(exc, aiohttp.ClientResponseError):
        return exc.status == 404
    if isinstance(
        exc,
        (
            aiohttp.ClientConnectionError,
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientOSError,
        ),
    ):
        return True
    return False


async def with_hummingbot_client_retry(
    cm: Any,
    server_name: str,
    operation: Callable[[Any], Awaitable[T]],
    *,
    retries: int = 3,
) -> T:
    """Run an API call, refreshing the cached client on transient hummingbot-api errors."""
    last_exc: Exception | None = None
    client = await cm.get_client(server_name)
    for attempt in range(retries):
        try:
            return await operation(client)
        except HTTPException:
            raise
        except Exception as exc:
            last_exc = exc
            if _is_transient_client_error(exc) and attempt < retries - 1:
                logger.warning(
                    "hummingbot-api transient error for '%s' (attempt %s/%s): %s; reconnecting",
                    server_name,
                    attempt + 1,
                    retries,
                    exc,
                )
                await cm.invalidate_client(server_name)
                client = await cm.get_client(server_name)
                continue
            raise http_error_from_client(exc) from exc
    if last_exc:
        raise http_error_from_client(last_exc)
    raise HTTPException(status_code=502, detail="hummingbot-api request failed")
