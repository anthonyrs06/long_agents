"""Big Beluga Target Trend on HEIKIN ASHI candles with optional RSI confluence.

Variant of ``target_trend_v1``: the Target Trend channel (and, optionally, RSI)
is computed on Heikin-Ashi-transformed candles — smoother regime, fewer whipsaw
flips, flips confirming slightly later than raw. Executor fills still happen at
RAW market prices via the engine's backtesting resolution data; HA affects only
which bars emit signals.

Entry: confirmed TT flip in the flip direction, gated (when ``rsi_enabled``) by
RSI being inside the configured band at the signal bar. Exit: fixed take-profit
(default 0.003333 price = +10% margin ROI at 30x), optional stop-loss, and
optional close-on-opposite-flip.

Additive like ``target_trend_v1``: delegates to the shared ``target_trend.py``
indicator and ``target_trend_signals.py`` helpers; the Heikin Ashi recursion
matches Condor's ``condor.trading_agent.indicators.heikin_ashi`` (shared test
fixtures: first bar seeds haOpen=(open+close)/2).
"""

from decimal import Decimal
from typing import List, Optional

import bots.runtime_patches  # noqa: F401
import numpy as np
import pandas as pd
import pandas_ta as ta  # noqa: F401
from pydantic import Field, field_validator
from pydantic_core.core_schema import ValidationInfo

from hummingbot.core.data_type.common import TradeType
from hummingbot.data_feed.candles_feed.candles_base import CandlesBase
from hummingbot.data_feed.candles_feed.data_types import CandlesConfig
from hummingbot.strategy_v2.backtesting.backtesting_data_provider import BacktestingDataProvider
from hummingbot.strategy_v2.controllers.directional_trading_controller_base import (
    DirectionalTradingControllerBase,
    DirectionalTradingControllerConfigBase,
)
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction, StopExecutorAction

from .target_trend import apply_target_trend, drop_unconfirmed_candles, min_target_trend_bars
from .target_trend_signals import executors_to_close_on_flip, flip_signal_series

HEIKIN_ASHI = "heikin_ashi"
STANDARD = "standard"


def heikin_ashi_df(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of an OHLCV frame with o/h/l/c replaced by Heikin Ashi values.

    Standard recursion (TradingView / Pine convention):
        haClose = (open + high + low + close) / 4
        haOpen  = (prevHaOpen + prevHaClose) / 2   (first bar: (open+close)/2)
        haHigh  = max(high, haOpen, haClose)
        haLow   = min(low, haOpen, haClose)

    HA bar N depends on HA bar N-1, so the whole series is transformed from the
    earliest bar. Timestamps/volume pass through untouched.
    """
    out = df.copy()
    if out.empty:
        return out
    o = out["open"].astype(float).to_numpy()
    h = out["high"].astype(float).to_numpy()
    l = out["low"].astype(float).to_numpy()
    c = out["close"].astype(float).to_numpy()

    ha_close = (o + h + l + c) / 4.0
    ha_open = np.empty_like(ha_close)
    ha_open[0] = (o[0] + c[0]) / 2.0
    for i in range(1, len(ha_close)):
        ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2.0

    out["open"] = ha_open
    out["high"] = np.maximum.reduce([h, ha_open, ha_close])
    out["low"] = np.minimum.reduce([l, ha_open, ha_close])
    out["close"] = ha_close
    return out


class TargetTrendHAV1ControllerConfig(DirectionalTradingControllerConfigBase):
    controller_name: str = "target_trend_ha_v1"
    candles_connector: str = Field(
        default=None,
        json_schema_extra={
            "prompt": "Enter the connector for the candles data, leave empty to use the same exchange as the connector: ",
            "prompt_on_new": True,
        },
    )
    candles_trading_pair: str = Field(
        default=None,
        json_schema_extra={
            "prompt": "Enter the trading pair for the candles data, leave empty to use the same trading pair as the connector: ",
            "prompt_on_new": True,
        },
    )
    interval: str = Field(
        default="15m",
        json_schema_extra={
            "prompt": "Enter the candle interval (e.g., 5m, 15m, 1h): ",
            "prompt_on_new": True,
        },
    )
    tt_length: int = Field(
        default=10,
        json_schema_extra={
            "prompt": "Target Trend SMA band length: ",
            "prompt_on_new": True,
        },
    )
    candle_type: str = Field(
        default=HEIKIN_ASHI,
        json_schema_extra={
            "prompt": 'Candle basis for Target Trend: "heikin_ashi" or "standard": ',
            "prompt_on_new": True,
        },
    )
    exit_on_opposite_signal: bool = Field(
        default=True,
        json_schema_extra={
            "prompt": "Close an open position when the trend flips the other way? ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    # --- Optional RSI confluence: a flip only enters when RSI is inside the band ---
    rsi_enabled: bool = Field(
        default=False,
        json_schema_extra={
            "prompt": "Require RSI confluence for flip entries? ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    rsi_length: int = Field(
        default=14,
        json_schema_extra={
            "prompt": "RSI length: ",
            "prompt_on_new": True,
        },
    )
    rsi_candle_type: str = Field(
        default=HEIKIN_ASHI,
        json_schema_extra={
            "prompt": 'Candle basis for RSI: "heikin_ashi" or "standard": ',
            "prompt_on_new": True,
        },
    )
    rsi_long_min: float = Field(
        default=0.0, ge=0, le=100,
        json_schema_extra={
            "prompt": "Min RSI to allow a LONG flip entry (0 = no floor): ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    rsi_long_max: float = Field(
        default=100.0, ge=0, le=100,
        json_schema_extra={
            "prompt": "Max RSI to allow a LONG flip entry (100 = no ceiling): ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    rsi_short_min: float = Field(
        default=0.0, ge=0, le=100,
        json_schema_extra={
            "prompt": "Min RSI to allow a SHORT flip entry (0 = no floor): ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    rsi_short_max: float = Field(
        default=100.0, ge=0, le=100,
        json_schema_extra={
            "prompt": "Max RSI to allow a SHORT flip entry (100 = no ceiling): ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    # Override the base defaults: 0.003333 price take-profit (= +10% margin ROI
    # at 30x — the ROI/leverage convention Condor's scripts and UI use).
    stop_loss: Optional[Decimal] = Field(
        default=None,
        json_schema_extra={
            "prompt": "Enter the stop loss (as a price decimal, e.g., 0.006667 for -20% margin at 30x), leave empty for none: ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )
    take_profit: Optional[Decimal] = Field(
        default=Decimal("0.003333"), gt=0,
        json_schema_extra={
            "prompt": "Enter the take profit (as a price decimal, e.g., 0.003333 for +10% margin at 30x): ",
            "prompt_on_new": True,
            "is_updatable": True,
        },
    )

    @field_validator("candles_connector", mode="before")
    @classmethod
    def set_candles_connector(cls, v, validation_info: ValidationInfo):
        if v is None or v == "":
            return validation_info.data.get("connector_name")
        return v

    @field_validator("candles_trading_pair", mode="before")
    @classmethod
    def set_candles_trading_pair(cls, v, validation_info: ValidationInfo):
        if v is None or v == "":
            return validation_info.data.get("trading_pair")
        return v

    @field_validator("candle_type", "rsi_candle_type", mode="before")
    @classmethod
    def validate_candle_type(cls, v):
        v = (v or HEIKIN_ASHI).strip().lower()
        if v not in (HEIKIN_ASHI, STANDARD):
            raise ValueError(f'candle_type must be "{HEIKIN_ASHI}" or "{STANDARD}", got "{v}"')
        return v


class TargetTrendHAV1Controller(DirectionalTradingControllerBase):
    def __init__(self, config: TargetTrendHAV1ControllerConfig, *args, **kwargs):
        self.config = config
        tt_bars = min_target_trend_bars(length=config.tt_length)
        self.max_records = max(tt_bars, config.rsi_length + 20)
        super().__init__(config, *args, **kwargs)

    def get_candles_config(self) -> List[CandlesConfig]:
        return [
            CandlesConfig(
                connector=self.config.candles_connector,
                trading_pair=self.config.candles_trading_pair,
                interval=self.config.interval,
                max_records=self.max_records,
            )
        ]

    def _rsi_series(self, raw_df: pd.DataFrame, ha_df: Optional[pd.DataFrame]) -> Optional[pd.Series]:
        basis = ha_df if (self.config.rsi_candle_type == HEIKIN_ASHI and ha_df is not None) else raw_df
        if self.config.rsi_candle_type == HEIKIN_ASHI and ha_df is None:
            basis = heikin_ashi_df(raw_df)
        return ta.rsi(basis["close"].astype(float), length=self.config.rsi_length)

    def _apply_rsi_gate(self, signal: pd.Series, rsi: Optional[pd.Series]) -> pd.Series:
        """Zero out flip signals whose RSI falls outside the configured band.

        NaN RSI (warm-up) fails the gate — no trading on unknown confluence.
        """
        if rsi is None:
            return pd.Series(0, index=signal.index, dtype="int64")
        long_ok = (rsi >= self.config.rsi_long_min) & (rsi <= self.config.rsi_long_max)
        short_ok = (rsi >= self.config.rsi_short_min) & (rsi <= self.config.rsi_short_max)
        gated = signal.copy()
        gated = gated.mask((signal > 0) & ~long_ok.fillna(False), 0)
        gated = gated.mask((signal < 0) & ~short_ok.fillna(False), 0)
        return gated

    async def update_processed_data(self):
        df = self.market_data_provider.get_candles_df(
            connector_name=self.config.candles_connector,
            trading_pair=self.config.candles_trading_pair,
            interval=self.config.interval,
            max_records=self.max_records,
        )
        # Pine barstate.isconfirmed: live feeds include the forming candle, which
        # must not drive signals. Backtesting candles are already closed.
        if not isinstance(self.market_data_provider, BacktestingDataProvider):
            df = drop_unconfirmed_candles(
                df,
                CandlesBase.interval_to_seconds.get(self.config.interval),
                self.market_data_provider.time(),
            )

        ha_df = heikin_ashi_df(df) if self.config.candle_type == HEIKIN_ASHI else None
        signal_df = ha_df if ha_df is not None else df

        signal_df = apply_target_trend(signal_df, length=self.config.tt_length)
        signal = flip_signal_series(signal_df)

        if self.config.rsi_enabled:
            rsi = self._rsi_series(df, ha_df)
            if rsi is not None:
                signal_df["rsi"] = rsi.values
            signal = self._apply_rsi_gate(signal, rsi)

        signal_df["signal"] = signal.values

        self.processed_data["signal"] = int(signal_df["signal"].iloc[-1]) if len(signal_df) else 0
        self.processed_data["features"] = signal_df

    def stop_actions_proposal(self) -> List[ExecutorAction]:
        """Close positions on an opposite flip (the base class never exits early).

        Uses the UNGATED flip direction: RSI confluence gates entries, but an
        opposite regime flip should always release an open position.
        """
        if not self.config.exit_on_opposite_signal:
            return []
        features = self.processed_data.get("features")
        if features is None or not len(features):
            return []
        raw_flip = int(flip_signal_series(features).iloc[-1])
        if raw_flip == 0:
            return []
        active = [
            (executor.id, "BUY" if executor.side == TradeType.BUY else "SELL")
            for executor in self.executors_info
            if executor.is_active
        ]
        executor_ids = executors_to_close_on_flip(raw_flip, active)
        return [
            StopExecutorAction(controller_id=self.config.id, executor_id=executor_id, keep_position=False)
            for executor_id in executor_ids
        ]
