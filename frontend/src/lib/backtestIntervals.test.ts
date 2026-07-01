import { describe, expect, it } from "vitest";

import {
  barsInRange,
  minDaysForTargetTrend,
  suggestPresetForInterval,
  TT_WARMUP_BARS,
  validateBacktestRange,
  validateResolutionCompatibility,
} from "./backtestIntervals";

describe("backtestIntervals", () => {
  const now = Math.floor(Date.now() / 1000);

  it("computes min days for 1h warmup", () => {
    expect(minDaysForTargetTrend("1h")).toBe(25);
  });

  it("rejects 1W range with 1h strategy when TT enabled", () => {
    const end = now;
    const start = end - 7 * 86400;
    const msg = validateBacktestRange(start, end, "1h", true);
    expect(msg).toContain("25 days");
    expect(barsInRange(start, end, "1h")).toBeLessThan(TT_WARMUP_BARS);
  });

  it("allows 1M range with 1h strategy when TT enabled", () => {
    const end = now;
    const start = end - 30 * 86400;
    expect(validateBacktestRange(start, end, "1h", true)).toBeNull();
    expect(barsInRange(start, end, "1h")).toBeGreaterThanOrEqual(TT_WARMUP_BARS);
  });

  it("rejects simulation coarser than strategy", () => {
    expect(validateResolutionCompatibility("15m", "1h")).toMatch(/finer/);
    expect(validateResolutionCompatibility("15m", "1m")).toBeNull();
  });

  it("suggests 1M preset for 1h strategy", () => {
    expect(suggestPresetForInterval("1h")).toBe("1M");
    expect(suggestPresetForInterval("15m")).toBe("1W");
  });
});
