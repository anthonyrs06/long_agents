export interface TargetTrendPoint {
  time: number;
  value: number;
}

export interface TargetTrendSignal {
  time: number;
  direction: "up" | "down";
}

export interface TargetTrendOverlay {
  trendUpBand: TargetTrendPoint[];
  trendDnBand: TargetTrendPoint[];
  signals: TargetTrendSignal[];
}

const TT_BAND_COLUMNS = ["TT_trend_up_band", "TT_trend_dn_band"] as const;

function isValidPoint(time: unknown, value: unknown): time is number {
  return (
    typeof time === "number"
    && typeof value === "number"
    && Number.isFinite(time)
    && Number.isFinite(value)
    && value !== 0
  );
}

function seriesFromRows(
  rows: Record<string, unknown>[],
  column: string,
): TargetTrendPoint[] {
  return rows
    .map((row) => ({ time: row.timestamp as number, value: row[column] as number }))
    .filter((p) => isValidPoint(p.time, p.value));
}

function seriesFromColumnar(
  feat: Record<string, unknown>,
  column: string,
): TargetTrendPoint[] {
  const tsObj = feat.timestamp;
  const colObj = feat[column];
  if (Array.isArray(tsObj) && Array.isArray(colObj)) {
    return (tsObj as number[])
      .map((time, i) => ({ time, value: (colObj as number[])[i] }))
      .filter((p) => isValidPoint(p.time, p.value));
  }
  if (typeof tsObj === "object" && tsObj !== null) {
    const tsRecord = tsObj as Record<string, number>;
    const colRecord = (colObj ?? {}) as Record<string, number>;
    return Object.keys(tsRecord)
      .sort((a, b) => Number(a) - Number(b))
      .map((k) => ({ time: tsRecord[k], value: colRecord[k] }))
      .filter((p) => isValidPoint(p.time, p.value));
  }
  return [];
}

function signalsFromRows(rows: Record<string, unknown>[]): TargetTrendSignal[] {
  const signals: TargetTrendSignal[] = [];
  for (const row of rows) {
    const time = row.timestamp as number;
    if (row.TT_signal_up === 1) signals.push({ time, direction: "up" });
    if (row.TT_signal_dn === 1) signals.push({ time, direction: "down" });
  }
  return signals;
}

function signalsFromColumnar(feat: Record<string, unknown>): TargetTrendSignal[] {
  const tsObj = feat.timestamp;
  const upObj = feat.TT_signal_up;
  const dnObj = feat.TT_signal_dn;
  const signals: TargetTrendSignal[] = [];

  const pushSignals = (times: number[], ups: number[], dns: number[]) => {
    for (let i = 0; i < times.length; i += 1) {
      if (ups[i] === 1) signals.push({ time: times[i], direction: "up" });
      if (dns[i] === 1) signals.push({ time: times[i], direction: "down" });
    }
  };

  if (Array.isArray(tsObj) && Array.isArray(upObj) && Array.isArray(dnObj)) {
    pushSignals(tsObj as number[], upObj as number[], dnObj as number[]);
    return signals;
  }
  if (typeof tsObj === "object" && tsObj !== null) {
    const tsRecord = tsObj as Record<string, number>;
    const upRecord = (upObj ?? {}) as Record<string, number>;
    const dnRecord = (dnObj ?? {}) as Record<string, number>;
    const keys = Object.keys(tsRecord).sort((a, b) => Number(a) - Number(b));
    pushSignals(
      keys.map((k) => tsRecord[k]),
      keys.map((k) => upRecord[k] ?? 0),
      keys.map((k) => dnRecord[k] ?? 0),
    );
  }
  return signals;
}

export function hasTargetTrendFeatures(features: unknown): boolean {
  if (!features || typeof features !== "object") return false;
  if (Array.isArray(features)) {
    return features.length > 0 && "TT_trend" in (features[0] as object);
  }
  return "TT_trend" in (features as object);
}

export function extractTargetTrendOverlay(features: unknown): TargetTrendOverlay {
  const empty: TargetTrendOverlay = {
    trendUpBand: [],
    trendDnBand: [],
    signals: [],
  };
  if (!hasTargetTrendFeatures(features)) return empty;

  if (Array.isArray(features) && features.length > 0) {
    const rows = features as Record<string, unknown>[];
    return {
      trendUpBand: seriesFromRows(rows, "TT_trend_up_band"),
      trendDnBand: seriesFromRows(rows, "TT_trend_dn_band"),
      signals: signalsFromRows(rows),
    };
  }

  if (typeof features === "object" && features !== null && "timestamp" in features) {
    const feat = features as Record<string, unknown>;
    return {
      trendUpBand: seriesFromColumnar(feat, "TT_trend_up_band"),
      trendDnBand: seriesFromColumnar(feat, "TT_trend_dn_band"),
      signals: signalsFromColumnar(feat),
    };
  }

  return empty;
}

export function targetTrendHasData(overlay: TargetTrendOverlay): boolean {
  return TT_BAND_COLUMNS.some((key) => {
    const map: Record<string, TargetTrendPoint[]> = {
      TT_trend_up_band: overlay.trendUpBand,
      TT_trend_dn_band: overlay.trendDnBand,
    };
    return map[key]?.length > 0;
  }) || overlay.signals.length > 0;
}
