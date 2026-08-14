"""Wait until Hyperliquid (exchange) net is flat before opening the flip side.

Hummingbot Active status clears before the exchange finishes flattening.
Waiting only on HB Active creates a 6–14s hedge / double-notional window.
Fail closed (return False) when positions cannot be fetched or net is ambiguous.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

from condor.webhook.orphan_policy import net_amount_for_pair

log = logging.getLogger(__name__)

FetchPositionsFn = Callable[[], Awaitable[list[dict[str, Any]]]]
ListOpenFn = Callable[[], Awaitable[list[dict[str, Any]]]]


async def wait_until_exchange_flat(
    *,
    connector_name: str,
    trading_pair: str,
    fetch_positions: FetchPositionsFn | None,
    list_open_executors: ListOpenFn | None = None,
    timeout_sec: float = 30.0,
    poll_sec: float = 0.5,
    dust: float = 1e-8,
) -> bool:
    """Poll until |HL net| < dust for connector+pair.

    ``list_open_executors`` is optional and unused for the flat gate (kept for
    call-site compatibility / future logging). Exchange net is authoritative.

    Returns False on timeout, fetch error, missing fetcher, or ambiguous net.
    """
    if fetch_positions is None:
        log.error(
            "wait_until_exchange_flat: no fetch_positions — fail closed (%s %s)",
            connector_name,
            trading_pair,
        )
        return False

    deadline = time.time() + float(timeout_sec)
    while time.time() < deadline:
        try:
            positions = await fetch_positions()
        except Exception:
            log.exception(
                "wait_until_exchange_flat: position fetch failed — fail closed"
            )
            return False

        net = net_amount_for_pair(
            positions or [],
            connector_name=connector_name,
            trading_pair=trading_pair,
        )
        if net is None:
            log.warning(
                "wait_until_exchange_flat: ambiguous net for %s %s — fail closed",
                connector_name,
                trading_pair,
            )
            return False
        if abs(float(net)) < dust:
            return True
        await asyncio.sleep(poll_sec)

    log.warning(
        "wait_until_exchange_flat: timeout still net≠0 for %s %s",
        connector_name,
        trading_pair,
    )
    return False
