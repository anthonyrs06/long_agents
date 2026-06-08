import { describe, expect, it } from "vitest";

import {
  extractTargetTrendOverlay,
  hasTargetTrendFeatures,
  targetTrendHasData,
} from "./targetTrend";

describe("targetTrend", () => {
  it("detects TT columns in row features", () => {
    expect(hasTargetTrendFeatures([{ TT_trend: 1, timestamp: 1 }])).toBe(true);
    expect(hasTargetTrendFeatures([{ timestamp: 1 }])).toBe(false);
  });

  it("extracts bands and signals from columnar features", () => {
    const overlay = extractTargetTrendOverlay({
      timestamp: { "0": 100, "1": 200 },
      TT_trend: { "0": -1, "1": 1 },
      TT_trend_up_band: { "0": 0, "1": 99.5 },
      TT_trend_dn_band: { "0": 101.2, "1": 0 },
      TT_signal_up: { "0": 0, "1": 1 },
      TT_signal_dn: { "0": 1, "1": 0 },
    });

    expect(overlay.trendUpBand).toEqual([{ time: 200, value: 99.5 }]);
    expect(overlay.trendDnBand).toEqual([{ time: 100, value: 101.2 }]);
    expect(overlay.signals).toEqual([
      { time: 100, direction: "down" },
      { time: 200, direction: "up" },
    ]);
    expect(targetTrendHasData(overlay)).toBe(true);
  });

  it("returns empty overlay when TT columns are missing", () => {
    const overlay = extractTargetTrendOverlay({ timestamp: [1, 2], close: [3, 4] });
    expect(overlay.trendUpBand).toEqual([]);
    expect(overlay.signals).toEqual([]);
    expect(targetTrendHasData(overlay)).toBe(false);
  });
});
