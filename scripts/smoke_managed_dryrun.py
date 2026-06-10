"""Live smoke test: one dry-run tick of fable_btc_perp_brain on the
Claude Managed Agents provider.

Usage: PYTHONPATH=. uv run python scripts/smoke_managed_dryrun.py
"""

import asyncio
import logging
import time

from dotenv import load_dotenv

load_dotenv(".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

USER = 7912068111


async def main() -> None:
    from condor.trading_agent.engine import TickEngine
    from condor.trading_agent.strategy import StrategyStore

    strategy = StrategyStore().get_by_slug("fable_btc_perp_brain")
    config = dict(strategy.default_config)
    config["execution_mode"] = "dry_run"

    engine = TickEngine(strategy=strategy, config=config, chat_id=USER, user_id=USER)
    print(f"=== SMOKE: dry-run tick for {engine.agent_id} (managed provider) ===")
    t0 = time.time()
    await engine._tick()
    print(f"=== SMOKE: tick complete in {time.time() - t0:.0f}s ===")

    state_path = strategy.agent_dir / "state" / "managed_agent.json"
    if state_path.exists():
        print("--- managed_agent.json ---")
        print(state_path.read_text())


if __name__ == "__main__":
    asyncio.run(main())
