import { beforeAll, describe, expect, it } from "vitest";

import type { ExecutorInfo } from "./api";
import {
  computeExecutorOverlay,
  computeTrailWindow,
  overlayScalePrices,
  readBarrierPercents,
  type OverlayCandle,
} from "./executor-overlays";

beforeAll(() => {
  // overlay helpers call getThemeColors → getComputedStyle
  Object.defineProperty(globalThis, "getComputedStyle", {
    value: () => ({ getPropertyValue: () => "" }),
    configurable: true,
  });
  Object.defineProperty(globalThis, "document", {
    value: { documentElement: {} },
    configurable: true,
  });
});

function baseExecutor(overrides: Partial<ExecutorInfo> = {}): ExecutorInfo {
  return {
    id: "ex-1",
    type: "position",
    connector: "hyperliquid_perpetual",
    trading_pair: "BTC-USD",
    side: "buy",
    status: "active",
    close_type: "",
    pnl: 0,
    volume: 20,
    timestamp: 1_700_000_000,
    controller_id: "tv_webhook",
    cum_fees_quote: 0,
    net_pnl_pct: 0,
    entry_price: 100,
    current_price: 100,
    close_timestamp: 0,
    custom_info: { side: "buy", current_position_average_price: 100 },
    config: {
      leverage: 20,
      triple_barrier_config: {
        take_profit: 0.01,
        stop_loss: 0.02,
        trailing_stop: { activation_price: 0.005, trailing_delta: 0.00125 },
      },
    },
    ...overrides,
  };
}

describe("readBarrierPercents", () => {
  it("reads nested triple_barrier_config", () => {
    const b = readBarrierPercents({
      triple_barrier_config: {
        take_profit: 0.01,
        stop_loss: 0.02,
        trailing_stop: { activation_price: 0.005, trailing_delta: 0.00125 },
      },
    });
    expect(b.takeProfit).toBeCloseTo(0.01);
    expect(b.stopLoss).toBeCloseTo(0.02);
    expect(b.trailingActivation).toBeCloseTo(0.005);
    expect(b.trailingDelta).toBeCloseTo(0.00125);
  });

  it("falls back to flat config keys", () => {
    const b = readBarrierPercents({
      take_profit: 0.03,
      stop_loss: 0.04,
      trailing_stop_activation_price_delta: 0.01,
      trailing_stop: { trailing_delta: 0.002 },
    });
    expect(b.takeProfit).toBeCloseTo(0.03);
    expect(b.stopLoss).toBeCloseTo(0.04);
    expect(b.trailingActivation).toBeCloseTo(0.01);
    expect(b.trailingDelta).toBeCloseTo(0.002);
  });
});

describe("computeTrailWindow", () => {
  it("shows activation-to-delta band when not armed", () => {
    const w = computeTrailWindow({
      side: "buy",
      entry: 100,
      activationPct: 0.01,
      deltaPct: 0.005,
      netPnlPct: 0.002,
      candles: [],
      startSec: 1_700_000_000,
      endSec: 1_700_000_600,
    });
    expect(w).not.toBeNull();
    expect(w!.armed).toBe(false);
    expect(w!.top).toBeCloseTo(101); // activation
    expect(w!.bottom).toBeCloseTo(101 * (1 - 0.005)); // activation * (1 - delta)
  });

  it("ratchets from candle high when armed", () => {
    const candles: OverlayCandle[] = [
      { time: 1_700_000_100, high: 103, low: 99 },
      { time: 1_700_000_200, high: 105, low: 102 },
    ];
    const w = computeTrailWindow({
      side: "buy",
      entry: 100,
      activationPct: 0.01,
      deltaPct: 0.005,
      netPnlPct: 0.02,
      candles,
      startSec: 1_700_000_000,
      endSec: 1_700_000_600,
    });
    expect(w!.armed).toBe(true);
    expect(w!.top).toBeCloseTo(105);
    expect(w!.bottom).toBeCloseTo(105 * (1 - 0.005));
  });
});

describe("computeExecutorOverlay trailing", () => {
  it("emits TS activation price line from nested config", () => {
    const o = computeExecutorOverlay(baseExecutor(), []);
    const ts = o.priceLines.find((l) => l.label.startsWith("TS"));
    expect(ts?.price).toBeCloseTo(100.5); // 100 * (1 + 0.005)
    expect(o.trailWindow).toBeDefined();
    expect(o.trailWindow?.armed).toBe(false);
  });

  it("does not scale to unarmed trail far from candles", () => {
    const candles: OverlayCandle[] = [{ time: 1_700_000_100, high: 100.12, low: 99.88 }];
    const o = computeExecutorOverlay(baseExecutor({ net_pnl_pct: 0.002 }), candles);
    const prices = overlayScalePrices(o, candles);
    expect(o.trailWindow?.armed).toBe(false);
    expect(prices.some((p) => Math.abs(p - 100.5) < 1e-6)).toBe(false);
    expect(Math.max(...prices)).toBeLessThan(100.5);
    expect(Math.min(...prices)).toBeGreaterThan(98.5);
  });

  it("scales to trail when armed", () => {
    const candles: OverlayCandle[] = [{ time: 1_700_000_100, high: 101.4, low: 100.6 }];
    const o = computeExecutorOverlay(baseExecutor({ net_pnl_pct: 0.01 }), candles);
    const prices = overlayScalePrices(o, candles);
    expect(o.trailWindow?.armed).toBe(true);
    expect(Math.max(...prices)).toBeGreaterThanOrEqual(o.trailWindow!.top - 1e-9);
  });

  it("marks trailing armed from net_pnl_pct", () => {
    const o = computeExecutorOverlay(
      baseExecutor({ net_pnl_pct: 0.01 }),
      [{ time: 1_700_000_100, high: 102, low: 100 }],
    );
    expect(o.trailWindow?.armed).toBe(true);
  });

  it("labels signal_flip close as SF", () => {
    const o = computeExecutorOverlay(
      baseExecutor({
        status: "terminated",
        close_type: "signal_flip",
        close_timestamp: 1_700_000_600,
        current_price: 101,
      }),
      [],
    );
    const close = o.markers.find((m) => m.shape === "circle");
    expect(close?.text).toBe("SF");
  });

  it("labels live mark as Current, not Close", () => {
    const o = computeExecutorOverlay(
      baseExecutor({ status: "running", current_price: 100.2, net_pnl_pct: 0.002 }),
      [],
    );
    expect(o.priceLines.some((l) => l.label === "Close")).toBe(false);
    const cur = o.priceLines.find((l) => l.label === "Current");
    expect(cur?.price).toBeCloseTo(100.2);
  });
});
