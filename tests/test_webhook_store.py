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
        "margin_quote": 10,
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
        margin_quote=10,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(0.015, 0.005),
        secret_hash="abc",
        secret="plain-secret-value",
    )
    pub = s.to_public_dict(include_secret_hint=True)
    assert pub["secret"] == "plain-secret-value"
    assert pub["margin_quote"] == 10
    assert pub["notional_quote"] == 50
    assert "secret_hash" not in pub


def test_create_and_update_preserve_zero_cooldown(tmp_path):
    store = StrategyStore(tmp_path)
    strategy, _ = store.create(_payload(cooldown_sec=0))
    assert strategy.cooldown_sec == 0
    reloaded = store.get("tv_btc")
    assert reloaded.cooldown_sec == 0
    raw = (tmp_path / "tv_btc.yml").read_text(encoding="utf-8")
    assert "cooldown_sec: 0" in raw
    updated = store.update("tv_btc", {"name": "Still zero", "cooldown_sec": 0})
    assert updated.cooldown_sec == 0
    assert store.get("tv_btc").cooldown_sec == 0


def test_strategy_from_dict_zero_cooldown_is_not_default_300():
    from condor.webhook.models import strategy_from_dict

    s = strategy_from_dict(_payload(cooldown_sec=0))
    assert s.cooldown_sec == 0


def test_create_persists_margin_quote(tmp_path):
    store = StrategyStore(tmp_path)
    strategy, _ = store.create(_payload(margin_quote=1.0, leverage=30))
    assert strategy.margin_quote == 1.0
    assert strategy.notional_quote == 30.0
    reloaded = store.get("tv_btc")
    assert reloaded.margin_quote == 1.0
    raw = (tmp_path / "tv_btc.yml").read_text(encoding="utf-8")
    assert "margin_quote: 1.0" in raw


def test_list_reports_broken_strategy_files(tmp_path):
    store = StrategyStore(tmp_path)
    store.create(_payload())
    bad = tmp_path / "orphan_tv.yml"
    bad.write_text("strategy_id: orphan_tv\nname: broken\n", encoding="utf-8")
    ok, broken = store.list_with_errors()
    assert [s.strategy_id for s in ok] == ["tv_btc"]
    assert len(broken) == 1
    assert broken[0].strategy_id == "orphan_tv"
    assert broken[0].error


def test_create_overwrites_unloadable_existing_file(tmp_path):
    store = StrategyStore(tmp_path)
    (tmp_path / "tv_btc.yml").write_text("strategy_id: tv_btc\nname: dead\n", encoding="utf-8")
    strategy, secret = store.create(_payload())
    assert strategy.strategy_id == "tv_btc"
    assert secret
    assert store.get("tv_btc").name == "BTC TV"


def test_create_rejects_loadable_duplicate(tmp_path):
    store = StrategyStore(tmp_path)
    store.create(_payload())
    with pytest.raises(FileExistsError):
        store.create(_payload())
