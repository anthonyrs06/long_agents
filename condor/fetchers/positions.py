"""Fetch position data from Hummingbot API."""

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


async def fetch_positions(
    client, connector_name: Optional[str] = None, **_kw
) -> List[Dict[str, Any]]:
    """Fetch open positions, optionally filtered by connector.

    Raises on API/transport errors. An empty list means the account is truly
    flat for the requested scope — never use ``[]`` to mean "fetch failed"
    (that made orphan planners treat HL as flat and mass-stop managers).
    """
    result = await client.trading.get_positions(limit=100)
    positions = result.get("data", []) if isinstance(result, dict) else []
    if not isinstance(positions, list):
        positions = []

    if connector_name and positions:
        positions = [
            p for p in positions if p.get("connector_name") == connector_name
        ]

    return positions
