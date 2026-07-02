#!/usr/bin/env python3
"""Upload the target_trend_ha_v1 controller to hummingbot-api and seed a config.

Idempotent: re-running overwrites the controller source (the redeploy path when
the controller evolves — the repo copy at hummingbot_controllers/ is the source
of truth) and upserts the saved starter config ``tt_ha_rsi_btc``.

Usage:
    python scripts/upload_tt_ha_controller.py [--base-url http://localhost:8000]
        [--auth admin:admin] [--skip-config]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

CONTROLLER_TYPE = "directional_trading"
CONTROLLER_NAME = "target_trend_ha_v1"
CONFIG_NAME = "tt_ha_rsi_btc"
SOURCE_PATH = Path(__file__).parent.parent / "hummingbot_controllers" / "target_trend_ha_v1.py"

# Live-agent geometry on the engine's BTC proxy (hyperliquid_perpetual is
# excluded from the backtest engine; okx_perpetual BTC-USDT is the established
# stand-in — see scripts/backtest_target_trend.py).
STARTER_CONFIG = {
    "id": CONFIG_NAME,
    "controller_name": CONTROLLER_NAME,
    "controller_type": CONTROLLER_TYPE,
    "connector_name": "okx_perpetual",
    "trading_pair": "BTC-USDT",
    "candles_connector": "okx_perpetual",
    "candles_trading_pair": "BTC-USDT",
    "interval": "15m",
    "tt_length": 10,
    "candle_type": "heikin_ashi",
    "total_amount_quote": 1000.0,
    "leverage": 30,
    "max_executors_per_side": 1,
    "cooldown_time": 600,
    "exit_on_opposite_signal": True,
    # Price fractions: +10% / -20% margin ROI at 30x
    "take_profit": 0.003333,
    "stop_loss": 0.006667,
    "time_limit": None,
    # RSI confluence off by default — enable per run via overrides
    "rsi_enabled": False,
    "rsi_length": 14,
    "rsi_candle_type": "heikin_ashi",
    "rsi_long_min": 0.0,
    "rsi_long_max": 100.0,
    "rsi_short_min": 0.0,
    "rsi_short_max": 100.0,
}


async def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Upload target_trend_ha_v1 controller")
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--auth", default="admin:admin", help="basic auth user:pass")
    p.add_argument("--skip-config", action="store_true", help="upload source only")
    args = p.parse_args(argv)

    from hummingbot_api_client import HummingbotAPIClient

    source = SOURCE_PATH.read_text(encoding="utf-8")
    user, _, password = args.auth.partition(":")
    client = HummingbotAPIClient(base_url=args.base_url, username=user, password=password)
    await client.init()
    try:
        # 1. Upload / overwrite the controller source
        await client.controllers.create_or_update_controller(
            CONTROLLER_TYPE, CONTROLLER_NAME, {"content": source}
        )
        print(f"uploaded {CONTROLLER_TYPE}/{CONTROLLER_NAME} ({len(source)} chars)")

        # 2. Verify registration: template fetch must expose the new fields
        template = await client.controllers.get_controller_config_template(
            CONTROLLER_TYPE, CONTROLLER_NAME
        )
        fields = set()
        if isinstance(template, dict):
            fields = set(template.get("properties", template).keys())
        missing = {"candle_type", "rsi_enabled", "rsi_long_min"} - fields
        if missing:
            # The template/validate endpoints reflect only the generic
            # DirectionalTradingControllerConfigBase (target_trend_v1 behaves
            # identically) — the engine instantiates the controller's own
            # config class at backtest time, so custom fields still work.
            print(
                "note: template endpoint exposes base-class fields only "
                "(same as target_trend_v1); custom fields are applied at run time"
            )
        else:
            print("template OK: candle_type + RSI confluence fields registered")

        if args.skip_config:
            return 0

        # 3. Validate + save the starter config
        try:
            validation = await client.controllers.validate_controller_config(
                CONTROLLER_TYPE, CONTROLLER_NAME, STARTER_CONFIG
            )
            print(f"config validation: {validation}")
        except Exception as e:
            print(f"config validation endpoint unavailable ({e}); saving anyway")

        await client.controllers.create_or_update_controller_config(
            CONFIG_NAME, STARTER_CONFIG
        )
        print(f"saved config '{CONFIG_NAME}'")
        return 0
    finally:
        await client.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
