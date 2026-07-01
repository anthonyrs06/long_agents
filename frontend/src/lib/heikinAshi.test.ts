import { describe, expect, it } from "vitest";

import type { CandleData } from "./api";
import { toHeikinAshi } from "./heikinAshi";

function candle(
  timestamp: number,
  open: number,
  high: number,
  low: number,
  close: number,
  volume = 100,
): CandleData {
  return { timestamp, open, high, low, close, volume };
}

describe("toHeikinAshi", () => {
  it("returns empty array for empty input", () => {
    expect(toHeikinAshi([])).toEqual([]);
  });

  it("seeds the first bar with haOpen=(open+close)/2 and haClose=(o+h+l+c)/4", () => {
    const [ha] = toHeikinAshi([candle(1, 100, 110, 90, 104)]);
    expect(ha.open).toBeCloseTo((100 + 104) / 2); // 102
    expect(ha.close).toBeCloseTo((100 + 110 + 90 + 104) / 4); // 101
    expect(ha.high).toBeCloseTo(110); // max(high, haOpen, haClose)
    expect(ha.low).toBeCloseTo(90); // min(low, haOpen, haClose)
  });

  it("matches a hand-computed 3-bar sequence", () => {
    const raw = [
      candle(1, 10, 12, 9, 11),
      candle(2, 11, 14, 10, 13),
      candle(3, 13, 15, 12, 14),
    ];
    const ha = toHeikinAshi(raw);

    // Bar 1: haOpen=(10+11)/2=10.5, haClose=(10+12+9+11)/4=10.5
    expect(ha[0].open).toBeCloseTo(10.5);
    expect(ha[0].close).toBeCloseTo(10.5);
    expect(ha[0].high).toBeCloseTo(12);
    expect(ha[0].low).toBeCloseTo(9);

    // Bar 2: haOpen=(10.5+10.5)/2=10.5, haClose=(11+14+10+13)/4=12
    expect(ha[1].open).toBeCloseTo(10.5);
    expect(ha[1].close).toBeCloseTo(12);
    expect(ha[1].high).toBeCloseTo(14); // max(14, 10.5, 12)
    expect(ha[1].low).toBeCloseTo(10); // min(10, 10.5, 12)

    // Bar 3: haOpen=(10.5+12)/2=11.25, haClose=(13+15+12+14)/4=13.5
    expect(ha[2].open).toBeCloseTo(11.25);
    expect(ha[2].close).toBeCloseTo(13.5);
    expect(ha[2].high).toBeCloseTo(15); // max(15, 11.25, 13.5)
    expect(ha[2].low).toBeCloseTo(11.25); // min(12, 11.25, 13.5)
  });

  it("produces green bodies with lows at haOpen in a strong uptrend", () => {
    const raw = [
      candle(1, 100, 102, 100, 102),
      candle(2, 102, 104, 102, 104),
      candle(3, 104, 106, 104, 106),
      candle(4, 106, 108, 106, 108),
    ];
    const ha = toHeikinAshi(raw);
    for (let i = 1; i < ha.length; i++) {
      expect(ha[i].close).toBeGreaterThan(ha[i].open); // green
      // flat bottom: in a monotonic rise the HA low equals the HA open
      expect(ha[i].low).toBeCloseTo(ha[i].open);
    }
  });

  it("preserves timestamps and volume, and does not mutate the input", () => {
    const raw = [candle(11, 10, 12, 9, 11, 555), candle(22, 11, 14, 10, 13, 777)];
    const snapshot = JSON.parse(JSON.stringify(raw));
    const ha = toHeikinAshi(raw);

    expect(ha.map((c) => c.timestamp)).toEqual([11, 22]);
    expect(ha.map((c) => c.volume)).toEqual([555, 777]);
    expect(raw).toEqual(snapshot);
    expect(ha[0]).not.toBe(raw[0]);
  });
});
