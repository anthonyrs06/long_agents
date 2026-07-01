import type { CandleData } from "./api";

/**
 * Transform regular OHLC candles into Heikin Ashi candles.
 *
 * Standard recursion (matches TradingView / Pine):
 *   haClose = (open + high + low + close) / 4
 *   haOpen  = (prevHaOpen + prevHaClose) / 2   (first bar: (open + close) / 2)
 *   haHigh  = max(high, haOpen, haClose)
 *   haLow   = min(low, haOpen, haClose)
 *
 * HA bar N depends on HA bar N-1, so always transform the full series from
 * the earliest bar — single-bar transforms are incorrect by construction.
 * Timestamps and volume pass through untouched; the input is not mutated.
 */
export function toHeikinAshi(candles: CandleData[]): CandleData[] {
  const out: CandleData[] = [];
  let prevOpen = 0;
  let prevClose = 0;

  for (let i = 0; i < candles.length; i++) {
    const c = candles[i];
    const haClose = (c.open + c.high + c.low + c.close) / 4;
    const haOpen = i === 0 ? (c.open + c.close) / 2 : (prevOpen + prevClose) / 2;
    out.push({
      timestamp: c.timestamp,
      open: haOpen,
      high: Math.max(c.high, haOpen, haClose),
      low: Math.min(c.low, haOpen, haClose),
      close: haClose,
      volume: c.volume,
    });
    prevOpen = haOpen;
    prevClose = haClose;
  }
  return out;
}
