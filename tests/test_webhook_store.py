"""TDD: strategy store CRUD + secret auth."""

from __future__ import annotations

import pytest

from condor.webhook.store import StrategyStore


def _payload(**overrides):
    base = {
        "strategy_id": "tv_btc",
        "name": "BTC TV",
        "server": "local",
        "connector_name": "hyperliquid_perpetual",
        "trading_pair": "BTC-USD",
        "leverage": 10,
        "notional_quote": 100,
        "take_profit": 0.02,
        "stop_loss": 0.01,
        "trailing_stop": {"activation_price": 0.015, "trailing_delta": 0.005},
        "on_opposite_signal": "close_and_flip",
    }
    base.update(overrides)
    return base


def test_create_list_authenticate_rotate(tmp_path):
    store = StrategyStore(tmp_path)
    strategy, secret = store.create(_payload())
    assert strategy.strategy_id == "tv_btc"
    assert secret
    assert strategy.secret == secret
    assert store.get("tv_btc").secret == secret
    assert store.list()[0].strategy_id == "tv_btc"
    assert store.authenticate("tv_btc", secret).name == "BTC TV"
    with pytest.raises(PermissionError):
        store.authenticate("tv_btc", "wrong")
    _, secret2 = store.rotate_secret("tv_btc")
    assert secret2 != secret
    assert store.get("tv_btc").secret == secret2
    store.authenticate("tv_btc", secret2)


def test_update_preserves_secret(tmp_path):
    store = StrategyStore(tmp_path)
    strategy, secret = store.create(_payload())
    updated = store.update("tv_btc", {"name": "Renamed", "dry_run": True})
    assert updated.name == "Renamed"
    assert updated.dry_run is True
    assert updated.secret == secret
    store.authenticate("tv_btc", secret)


def test_public_dict_includes_secret_for_ui():
    from condor.webhook.models import TrailingStop, WebhookStrategy

    s = WebhookStrategy(
        strategy_id="tv_x",
        name="X",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=5,
        notional_quote=50,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(0.015, 0.005),
        secret_hash="abc",
        secret="plain-secret-value",
    )
    pub = s.to_public_dict(include_secret_hint=True)
    assert pub["secret"] == "plain-secret-value"
    assert "secret_hash" not in pub
