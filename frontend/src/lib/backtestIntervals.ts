/**
 * Matches min_target_trend_bars(10) in hummingbot-api target_trend.py
 * (400-bar ATR(200)+SMA(200) warmup + 200-bar RMA convergence buffer)
 */
export const TT_WARMUP_BARS = 600;

const INTERVAL_SECONDS: Record<string, number> = {
  "1m": 60,
  "5m": 300,
  "15m": 900,
  "1h": 3600,
};

export function intervalToSeconds(interval: string): number | null {
  return INTERVAL_SECONDS[interval] ?? null;
}

export function barsInRange(
  startTs: number,
  endTs: number,
  interval: string,
): number {
  const seconds = intervalToSeconds(interval);
  if (!seconds || endTs <= startTs) return 0;
  return Math.floor((endTs - startTs) / seconds);
}

export function minDaysForTargetTrend(interval: string): number {
  const seconds = intervalToSeconds(interval);
  if (!seconds) return 0;
  return Math.ceil((TT_WARMUP_BARS * seconds) / 86400);
}

export function daysInRange(startTs: number, endTs: number): number {
  if (endTs <= startTs) return 0;
  return Math.max(1, Math.ceil((endTs - startTs) / 86400));
}

export function validateResolutionCompatibility(
  strategyInterval: string,
  simulationResolution: string,
): string | null {
  const strategySeconds = intervalToSeconds(strategyInterval);
  const simSeconds = intervalToSeconds(simulationResolution);
  if (!strategySeconds || !simSeconds) {
    return "Unsupported interval. Use 1m, 5m, 15m, or 1h.";
  }
  if (simSeconds > strategySeconds) {
    return "Simulation must be finer than strategy timeframe (use 1m).";
  }
  return null;
}

export function validateBacktestRange(
  startTs: number,
  endTs: number,
  interval: string,
  ttEnabled: boolean,
): string | null {
  if (startTs >= endTs) {
    return "Start date must be before end date.";
  }
  const now = Math.floor(Date.now() / 1000);
  if (startTs > now) {
    return "Start date cannot be in the future.";
  }
  if (endTs > now + 300) {
    return "End date cannot be in the future.";
  }

  if (!ttEnabled) return null;

  const bars = barsInRange(startTs, endTs, interval);
  if (bars < TT_WARMUP_BARS) {
    const haveDays = daysInRange(startTs, endTs);
    const needDays = minDaysForTargetTrend(interval);
    return (
      `${interval} strategy needs at least ${needDays} days for Target Trend warmup ` +
      `(you have ${haveDays} days, ~${bars} bars).`
    );
  }
  return null;
}

export function suggestPresetForInterval(interval: string): string | null {
  const needDays = minDaysForTargetTrend(interval);
  if (needDays <= 1) return "1D";
  if (needDays <= 7) return "1W";
  if (needDays <= 30) return "1M";
  return "3M";
}
