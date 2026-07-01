import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Calendar,
  CheckCircle2,
  ChevronDown,
  Circle,
  FlaskConical,
  HardDrive,
  Info,
  Maximize2,
  Minimize2,
  Pin,
  PinOff,
  Play,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { IChartApi } from "lightweight-charts";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { useServer } from "@/hooks/useServer";
import { useTheme } from "@/hooks/useTheme";
import { api, type BacktestAnalysis } from "@/lib/api";
import {
  barsInRange,
  minDaysForTargetTrend,
  suggestPresetForInterval,
  validateBacktestRange,
  validateResolutionCompatibility,
} from "@/lib/backtestIntervals";
import {
  barrierToPositionPct,
  formatTpSlHint,
  positionPctToBarrier,
} from "@/lib/tpSl";
import {
  extractTargetTrendOverlay,
  hasTargetTrendFeatures,
  targetTrendHasData,
  type TargetTrendOverlay,
} from "@/lib/targetTrend";

// -- Helpers --

function tsToSeconds(ts: number): number {
  return ts > 1e12 ? Math.floor(ts / 1000) : ts;
}

function snapToCandle(time: number, candleTimes: number[]): number {
  if (candleTimes.length === 0) return time;
  let lo = 0;
  let hi = candleTimes.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (candleTimes[mid] < time) lo = mid + 1;
    else hi = mid;
  }
  if (lo > 0) {
    const diffLo = Math.abs(candleTimes[lo] - time);
    const diffPrev = Math.abs(candleTimes[lo - 1] - time);
    return diffPrev < diffLo ? candleTimes[lo - 1] : candleTimes[lo];
  }
  return candleTimes[lo];
}

function formatUsd(val: number) {
  if (Math.abs(val) >= 1_000_000) return "$" + (val / 1_000_000).toFixed(2) + "M";
  if (Math.abs(val) >= 10_000) return "$" + (val / 1_000).toFixed(1) + "K";
  return val.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
  });
}

function formatPnl(val: number) {
  return (val >= 0 ? "+" : "") + formatUsd(val);
}

function pnlColor(val: number) {
  return val >= 0 ? "var(--color-green)" : "var(--color-red)";
}

function formatPct(val: number) {
  return (val >= 0 ? "+" : "") + (val * 100).toFixed(2) + "%";
}

function tsToDateTime(ts: number): string {
  return new Date(ts * 1000).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function tsToShortDate(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
  });
}

function dateToStartTs(dateStr: string): number {
  const [y, m, d] = dateStr.split("-").map(Number);
  return Math.floor(new Date(y, m - 1, d, 0, 0, 0, 0).getTime() / 1000);
}

function dateToEndTs(dateStr: string): number {
  const [y, m, d] = dateStr.split("-").map(Number);
  return Math.floor(new Date(y, m - 1, d, 23, 59, 59, 999).getTime() / 1000);
}

function toDateInputValue(ts: number): string {
  const d = new Date(ts * 1000);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

const RANGE_PRESETS: { label: string; days: number }[] = [
  { label: "1D", days: 1 },
  { label: "1W", days: 7 },
  { label: "1M", days: 30 },
  { label: "3M", days: 90 },
];

const RESOLUTIONS = ["1m", "5m", "15m", "1h"] as const;
const FEE_TYPES = ["maker", "taker"] as const;
type FeeType = (typeof FEE_TYPES)[number];

function parseFeePercent(value: string): number {
  const parsed = parseFloat(value);
  return Number.isFinite(parsed) ? parsed / 100 : 0;
}

function formatMetricPct(value: number): string {
  return Number.isFinite(value) ? formatPct(value) : "\u2014";
}

function formatMetricUsd(value: number): string {
  return Number.isFinite(value) ? formatUsd(value) : "\u2014";
}

function formatMetricFixed(value: number, digits: number): string {
  return Number.isFinite(value) ? value.toFixed(digits) : "\u2014";
}

function getConnectorBacktestWarning(connector: string): string | null {
  const normalized = connector.toLowerCase();
  if (normalized.includes("binance")) {
    return "Binance is geo-blocked in many regions. Use okx_perpetual for backtests.";
  }
  if (normalized.includes("hyperliquid")) {
    return "Hyperliquid is not supported by the backtest engine. Use okx_perpetual as a proxy.";
  }
  return null;
}

function resolveTradeCost(
  makerFee: number,
  takerFee: number,
  entryFeeType: FeeType,
  exitFeeType: FeeType,
): number {
  const entryRate = entryFeeType === "maker" ? makerFee : takerFee;
  const exitRate = exitFeeType === "maker" ? makerFee : takerFee;
  return (entryRate + exitRate) / 2;
}

const CLOSE_TYPE_BY_VALUE: Record<number, string> = {
  1: "TIME_LIMIT",
  2: "STOP_LOSS",
  3: "TAKE_PROFIT",
  4: "EXPIRED",
  5: "EARLY_STOP",
  6: "TRAILING_STOP",
  7: "INSUFFICIENT_BALANCE",
  8: "FAILED",
  9: "COMPLETED",
  10: "POSITION_HOLD",
};

function normalizeCloseType(value: unknown): string {
  if (typeof value === "number") {
    return CLOSE_TYPE_BY_VALUE[value] ?? String(value);
  }
  if (typeof value === "string") {
    const cleaned = value.replace(/^CloseType\./, "").toUpperCase();
    const asNum = Number(value);
    if (Number.isFinite(asNum) && CLOSE_TYPE_BY_VALUE[asNum]) {
      return CLOSE_TYPE_BY_VALUE[asNum];
    }
    return cleaned;
  }
  return String(value ?? "");
}

function resolveEntryNotionalQuote(
  config: Record<string, unknown>,
  entryPrice: number,
  rawFilledQuote: number,
  isClosed: boolean,
): number {
  const amount = numField(config.amount, 0);
  if (amount > 0 && entryPrice > 0) {
    return amount * entryPrice;
  }
  const totalQuote = numField(config.total_amount_quote, 0);
  const maxPerSide = Math.max(numField(config.max_executors_per_side, 1), 1);
  if (totalQuote > 0) {
    return totalQuote / maxPerSide;
  }
  // Backtest simulator doubles filled_amount_quote at close (entry + exit volume).
  if (rawFilledQuote > 0 && isClosed) {
    return rawFilledQuote / 2;
  }
  return rawFilledQuote;
}

function numField(value: unknown, fallback: number): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return fallback;
}

function isSupportedResolution(value: string): value is (typeof RESOLUTIONS)[number] {
  return (RESOLUTIONS as readonly string[]).includes(value);
}

const STATUS_STYLES: Record<string, { bg: string; text: string }> = {
  pending: { bg: "var(--color-yellow)", text: "#000" },
  running: { bg: "var(--color-primary)", text: "#000" },
  completed: { bg: "var(--color-green)", text: "#000" },
  failed: { bg: "var(--color-red)", text: "#fff" },
};

const CLOSE_TYPE_LABELS: Record<string, { label: string; color: string }> = {
  TAKE_PROFIT: { label: "TP", color: "#26a69a" },
  STOP_LOSS: { label: "SL", color: "#ef5350" },
  TIME_LIMIT: { label: "TL", color: "#78909c" },
  TRAILING_STOP: { label: "TS", color: "#ab47bc" },
  EARLY_STOP: { label: "ES", color: "#e0e0e0" },
  POSITION_HOLD: { label: "PH", color: "#42a5f5" },
};

// -- Chart config --

function chartOptions(isDark: boolean) {
  return {
    layout: {
      background: { color: "transparent" },
      textColor: isDark ? "#6b7994" : "#64748b",
      fontSize: 11,
    },
    grid: {
      vertLines: { color: isDark ? "#1c254133" : "#e2e8f033" },
      horzLines: { color: isDark ? "#1c254133" : "#e2e8f033" },
    },
    rightPriceScale: { borderColor: "transparent" },
    timeScale: { borderColor: "transparent", timeVisible: true, secondsVisible: false },
    crosshair: {
      horzLine: { color: isDark ? "#6b7994" : "#94a3b8", style: 2 as const, width: 1 as const, labelBackgroundColor: isDark ? "#1c2541" : "#e2e8f0" },
      vertLine: { color: isDark ? "#6b7994" : "#94a3b8", style: 2 as const, width: 1 as const, labelBackgroundColor: isDark ? "#1c2541" : "#e2e8f0" },
    },
  };
}

function executorLineStyle(
  ex: ExecutorData,
  LineStyle: { Solid: number; Dashed: number; Dotted: number },
): { color: string; lineWidth: number; lineStyle: number } {
  const ct = ex.closeType;

  if (ct === "POSITION_HOLD") {
    return {
      color: ex.side === "BUY" ? "#42a5f5" : "#ab47bc",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
    };
  }
  if (ct === "EARLY_STOP") {
    return { color: "#e0e0e0", lineWidth: 1, lineStyle: LineStyle.Dashed };
  }
  if (ct === "STOP_LOSS") {
    return { color: "#ff6d00", lineWidth: 2, lineStyle: LineStyle.Solid };
  }
  const color = ex.netPnlQuote >= 0 ? "#26a69a" : "#ef5350";
  return { color, lineWidth: 2, lineStyle: LineStyle.Solid };
}

// -- Backtest Chart --

function BacktestChart({
  data,
  rsiLongThreshold,
  rsiShortThreshold,
}: {
  data: BacktestData;
  rsiLongThreshold?: number;
  rsiShortThreshold?: number;
}) {
  const priceRef = useRef<HTMLDivElement>(null);
  const rsiRef = useRef<HTMLDivElement>(null);
  const pnlRef = useRef<HTMLDivElement>(null);
  const posRef = useRef<HTMLDivElement>(null);
  const chartsRef = useRef<IChartApi[]>([]);
  const { theme } = useTheme();

  const hasRsi = data.rsiSeries.length > 0;
  const hasTargetTrend = targetTrendHasData(data.targetTrend);
  const hasPositionHeld = data.positionHeldTimeseries.length > 0;
  const hasPnl = data.pnlTimeseries.length > 0 || data.executors.length > 0;

  // Compute final values for badges
  const finalPnl = data.pnlTimeseries.length > 0
    ? data.pnlTimeseries[data.pnlTimeseries.length - 1].totalPnl
    : null;
  const finalPosition = data.positionHeldTimeseries.length > 0
    ? data.positionHeldTimeseries[data.positionHeldTimeseries.length - 1].netAmount
    : null;

  useEffect(() => {
    if (!priceRef.current || data.candles.length === 0) return;
    const isDark = theme !== "light";
    let ro: ResizeObserver | undefined;
    let isSyncing = false;

    (async () => {
      const mod = await import("lightweight-charts");
      if (!priceRef.current) return;

      for (const c of chartsRef.current) {
        try { c.remove(); } catch { /* ok */ }
      }
      chartsRef.current = [];

      type TS = import("lightweight-charts").UTCTimestamp;
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const ts = (v: number): any => tsToSeconds(v) as TS;

      const containerWidth = priceRef.current.clientWidth;

      const priceHeight = hasRsi
        ? (hasPositionHeld ? 300 : hasPnl ? 320 : 360)
        : (hasPositionHeld ? 350 : hasPnl ? 380 : 450);

      // Row 1: Price + Executors
      const priceChart = mod.createChart(priceRef.current, {
        ...chartOptions(isDark),
        width: containerWidth,
        height: priceHeight,
      });
      chartsRef.current.push(priceChart);

      const candleSeries = priceChart.addSeries(mod.CandlestickSeries, {
        upColor: "#26a69a",
        downColor: "#ef5350",
        borderUpColor: "#26a69a",
        borderDownColor: "#ef5350",
        wickUpColor: "#26a69a",
        wickDownColor: "#ef5350",
      });
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      candleSeries.setData(data.candles.map((c) => ({
        time: ts(c.time),
        open: c.open, high: c.high, low: c.low, close: c.close,
      })));

      const addOverlayLine = (
        points: { time: number; value: number }[],
        color: string,
        lineWidth: 1 | 2 = 1,
        lineStyle: number = mod.LineStyle.Solid,
      ) => {
        if (points.length === 0) return;
        const series = priceChart.addSeries(mod.LineSeries, {
          color,
          lineWidth,
          lineStyle,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        series.setData(
          points
            .filter((p) => typeof p.value === "number" && !Number.isNaN(p.value))
            .map((p) => ({ time: ts(p.time), value: p.value })),
        );
      };

      if (hasTargetTrend) {
        const tt = data.targetTrend;
        addOverlayLine(tt.trendUpBand, "rgba(38,166,154,0.85)", 2);
        addOverlayLine(tt.trendDnBand, "rgba(239,83,80,0.85)", 2);
      }

      const candleTimes = data.candles.map((c) => tsToSeconds(c.time)).sort((a, b) => a - b);
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const tradeMarkers: any[] = [];
      for (const ex of data.executors) {
        if (!ex.timestamp || ex.filledAmountQuote <= 0 || ex.entryPrice <= 0) continue;
        const isBuy = ex.side === "BUY";
        const entryT = snapToCandle(tsToSeconds(ex.timestamp), candleTimes);
        tradeMarkers.push({
          time: ts(entryT),
          position: isBuy ? "belowBar" : "aboveBar",
          shape: isBuy ? "arrowUp" : "arrowDown",
          color: isBuy ? "#26a69a" : "#ef5350",
          text: isBuy ? "L" : "S",
        });
        if (ex.closeTimestamp > 0) {
          const exitT = snapToCandle(tsToSeconds(ex.closeTimestamp), candleTimes);
          const ct = ex.closeType;
          const closeLabel = CLOSE_TYPE_LABELS[ct]?.label ?? ct.slice(0, 2);
          tradeMarkers.push({
            time: ts(exitT),
            position: isBuy ? "aboveBar" : "belowBar",
            shape: "circle",
            color: ex.netPnlQuote >= 0 ? "#26a69a" : "#ef5350",
            text: closeLabel,
          });
        }
      }
      if (hasTargetTrend) {
        for (const sig of data.targetTrend.signals) {
          const sigT = snapToCandle(tsToSeconds(sig.time), candleTimes);
          tradeMarkers.push({
            time: ts(sigT),
            position: sig.direction === "up" ? "belowBar" : "aboveBar",
            shape: sig.direction === "up" ? "arrowUp" : "arrowDown",
            color: sig.direction === "up" ? "#00bcd4" : "#e040fb",
            text: sig.direction === "up" ? "TT▲" : "TT▼",
          });
        }
      }
      if (tradeMarkers.length > 0) {
        tradeMarkers.sort((a: { time: number }, b: { time: number }) => a.time - b.time);
        try {
          mod.createSeriesMarkers(candleSeries, tradeMarkers);
        } catch {
          try {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            (candleSeries as any).setMarkers(tradeMarkers);
          } catch { /* markers not supported */ }
        }
      }

      // Executor overlays
      for (const ex of data.executors) {
        if (!ex.timestamp || !ex.closeTimestamp) continue;
        const entryT = ts(ex.timestamp);
        const exitT = ts(ex.closeTimestamp);
        const wasFilled = ex.filledAmountQuote > 0;

        if (wasFilled && ex.entryPrice > 0) {
          const exitP = ex.closePrice > 0 ? ex.closePrice : ex.entryPrice;
          const style = executorLineStyle(ex, mod.LineStyle);
          const seg = priceChart.addSeries(mod.LineSeries, {
            color: style.color,
            lineWidth: style.lineWidth as 1 | 2 | 3 | 4,
            lineStyle: style.lineStyle,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          seg.setData([
            { time: entryT, value: ex.entryPrice },
            { time: exitT, value: exitP },
          ]);
        } else if (ex.entryPrice > 0) {
          const seg = priceChart.addSeries(mod.LineSeries, {
            color: "rgba(255,255,255,0.4)",
            lineWidth: 1,
            lineStyle: mod.LineStyle.Dashed,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          seg.setData([
            { time: entryT, value: ex.entryPrice },
            { time: exitT, value: ex.entryPrice },
          ]);
        }
      }

      priceChart.timeScale().fitContent();

      // Row 2: RSI
      let rsiChart: IChartApi | undefined;
      if (hasRsi && rsiRef.current) {
        rsiChart = mod.createChart(rsiRef.current, {
          ...chartOptions(isDark),
          width: containerWidth,
          height: 120,
        });
        chartsRef.current.push(rsiChart);

        const rsiSeries = rsiChart.addSeries(mod.LineSeries, {
          color: "#42a5f5",
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: true,
          crosshairMarkerVisible: false,
          autoscaleInfoProvider: () => ({
            priceRange: { minValue: 0, maxValue: 100 },
          }),
        });
        rsiSeries.setData(
          data.rsiSeries
            .filter((p) => typeof p.value === "number" && !Number.isNaN(p.value))
            .map((p) => ({ time: ts(p.time), value: p.value })),
        );

        const rsiStart = ts(data.rsiSeries[0].time);
        const rsiEnd = ts(data.rsiSeries[data.rsiSeries.length - 1].time);
        const thresholdLine = (value: number, color: string) => {
          const line = rsiChart!.addSeries(mod.LineSeries, {
            color,
            lineWidth: 1,
            lineStyle: mod.LineStyle.Dashed,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
            autoscaleInfoProvider: () => ({
              priceRange: { minValue: 0, maxValue: 100 },
            }),
          });
          line.setData([
            { time: rsiStart, value },
            { time: rsiEnd, value },
          ]);
        };
        if (rsiLongThreshold != null) {
          thresholdLine(rsiLongThreshold, "rgba(38,166,154,0.55)");
        }
        if (rsiShortThreshold != null) {
          thresholdLine(rsiShortThreshold, "rgba(239,83,80,0.55)");
        }

        rsiChart.timeScale().fitContent();
      }

      // Row 3: Cumulative PnL
      let pnlChart: IChartApi | undefined;
      if (hasPnl && pnlRef.current) {
        pnlChart = mod.createChart(pnlRef.current, {
          ...chartOptions(isDark),
          width: containerWidth,
          height: hasPositionHeld ? 160 : 200,
        });
        chartsRef.current.push(pnlChart);

        if (data.pnlTimeseries.length > 0) {
          const totalSeries = pnlChart.addSeries(mod.AreaSeries, {
            lineColor: "#ffd54f",
            topColor: "rgba(255,213,79,0.25)",
            bottomColor: "rgba(255,213,79,0.02)",
            lineWidth: 2,
          });
          totalSeries.setData(data.pnlTimeseries.map((p) => ({ time: ts(p.time), value: p.totalPnl })));

          if (data.pnlTimeseries.some((p) => p.executorRealizedPnl !== 0)) {
            const s = pnlChart.addSeries(mod.LineSeries, {
              color: "#26a69a", lineWidth: 1, lineStyle: mod.LineStyle.Dashed,
              priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
            });
            s.setData(data.pnlTimeseries.map((p) => ({ time: ts(p.time), value: p.executorRealizedPnl })));
          }
          if (data.pnlTimeseries.some((p) => p.positionRealizedPnl !== 0)) {
            const s = pnlChart.addSeries(mod.LineSeries, {
              color: "#42a5f5", lineWidth: 1, lineStyle: mod.LineStyle.Dashed,
              priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
            });
            s.setData(data.pnlTimeseries.map((p) => ({ time: ts(p.time), value: p.positionRealizedPnl })));
          }
          if (data.pnlTimeseries.some((p) => p.positionUnrealizedPnl !== 0)) {
            const s = pnlChart.addSeries(mod.LineSeries, {
              color: "#ab47bc", lineWidth: 1, lineStyle: mod.LineStyle.Dashed,
              priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
            });
            s.setData(data.pnlTimeseries.map((p) => ({ time: ts(p.time), value: p.positionUnrealizedPnl })));
          }
        } else {
          const closed = data.executors
            .filter((e) => e.closeTimestamp && e.filledAmountQuote > 0 && e.closeType !== "POSITION_HOLD")
            .sort((a, b) => a.closeTimestamp - b.closeTimestamp);
          if (closed.length > 0) {
            const series = pnlChart.addSeries(mod.AreaSeries, {
              lineColor: "#ffd54f",
              topColor: "rgba(255,213,79,0.25)",
              bottomColor: "rgba(255,213,79,0.02)",
              lineWidth: 2,
            });
            let cum = 0;
            series.setData(closed.map((ex) => {
              cum += ex.netPnlQuote;
              return { time: ts(ex.closeTimestamp), value: cum };
            }));
          }
        }
        pnlChart.timeScale().fitContent();
      }

      // Row 4: Position Held
      let posChart: IChartApi | undefined;
      if (hasPositionHeld && posRef.current) {
        posChart = mod.createChart(posRef.current, {
          ...chartOptions(isDark),
          width: containerWidth,
          height: 140,
        });
        chartsRef.current.push(posChart);

        const pts = data.positionHeldTimeseries;

        const longSeries = posChart.addSeries(mod.AreaSeries, {
          lineColor: "#26a69a",
          topColor: "rgba(38,166,154,0.3)",
          bottomColor: "rgba(38,166,154,0.02)",
          lineWidth: 1,
        });
        longSeries.setData(pts.map((p) => ({ time: ts(p.time), value: p.longAmount })));

        if (pts.some((p) => p.shortAmount > 0)) {
          const shortSeries = posChart.addSeries(mod.AreaSeries, {
            lineColor: "#ef5350",
            topColor: "rgba(239,83,80,0.02)",
            bottomColor: "rgba(239,83,80,0.3)",
            lineWidth: 1,
            invertFilledArea: true,
          });
          shortSeries.setData(pts.map((p) => ({ time: ts(p.time), value: -p.shortAmount })));
        }

        const netSeries = posChart.addSeries(mod.LineSeries, {
          color: "#e0e0e0", lineWidth: 1,
          priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
        });
        netSeries.setData(pts.map((p) => ({ time: ts(p.time), value: p.netAmount })));

        posChart.timeScale().fitContent();
      }

      // Sync time scales
      const allCharts = chartsRef.current;
      for (let i = 0; i < allCharts.length; i++) {
        allCharts[i].timeScale().subscribeVisibleLogicalRangeChange((range) => {
          if (isSyncing || !range) return;
          isSyncing = true;
          for (let j = 0; j < allCharts.length; j++) {
            if (j !== i) {
              allCharts[j].timeScale().setVisibleLogicalRange(range);
            }
          }
          isSyncing = false;
        });
      }

      for (let i = 0; i < allCharts.length; i++) {
        allCharts[i].subscribeCrosshairMove((param) => {
          if (isSyncing) return;
          isSyncing = true;
          for (let j = 0; j < allCharts.length; j++) {
            if (j !== i) {
              if (!param.time) {
                allCharts[j].clearCrosshairPosition();
              }
            }
          }
          isSyncing = false;
        });
      }

      ro = new ResizeObserver((entries) => {
        const w = entries[0]?.contentRect?.width;
        if (w) {
          for (const c of chartsRef.current) {
            c.applyOptions({ width: w });
          }
        }
      });
      ro.observe(priceRef.current!);
    })();

    return () => {
      ro?.disconnect();
      for (const c of chartsRef.current) {
        try { c.remove(); } catch { /* ok */ }
      }
      chartsRef.current = [];
    };
  }, [data, theme, hasPnl, hasPositionHeld, hasRsi, hasTargetTrend, rsiLongThreshold, rsiShortThreshold]);

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-4 space-y-0">
      {/* Price chart header */}
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <h4 className="text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
            Price &amp; Executors
          </h4>
          <span className="text-[10px] text-[var(--color-text-muted)] opacity-60">USD</span>
        </div>
        <div className="flex flex-wrap gap-3 text-[10px]">
          <span className="flex items-center gap-1">
            <span className="inline-block w-0 h-0 border-l-[4px] border-r-[4px] border-b-[6px] border-l-transparent border-r-transparent border-b-[#26a69a]" />
            Long entry
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block w-0 h-0 border-l-[4px] border-r-[4px] border-t-[6px] border-l-transparent border-r-transparent border-t-[#ef5350]" />
            Short entry
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block w-2 h-2 rounded-full bg-[#78909c]" />
            Exit
          </span>
          {hasTargetTrend && (
            <>
              <span className="flex items-center gap-1">
                <span className="inline-block w-3 h-0.5 bg-[#26a69a]" />
                TT bull band
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block w-3 h-0.5 bg-[#ef5350]" />
                TT bear band
              </span>
              <span className="flex items-center gap-1 text-[#00bcd4]">TT▲/▼ signal</span>
            </>
          )}
        </div>
      </div>
      <div ref={priceRef} />

      {/* RSI chart */}
      {hasRsi && (
        <>
          <div className="pt-2 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="text-[10px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
                {data.rsiLabel || "RSI"}
              </span>
              {(rsiLongThreshold != null || rsiShortThreshold != null) && (
                <span className="text-[10px] text-[var(--color-text-muted)] opacity-60">
                  {rsiLongThreshold != null && `long ${rsiLongThreshold}`}
                  {rsiLongThreshold != null && rsiShortThreshold != null && " · "}
                  {rsiShortThreshold != null && `short ${rsiShortThreshold}`}
                </span>
              )}
            </div>
            <div className="flex gap-3 text-[10px] text-[var(--color-text-muted)]">
              <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-[#42a5f5]" /> RSI</span>
              {rsiLongThreshold != null && (
                <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-[#26a69a]/55 border-dashed" /> Long</span>
              )}
              {rsiShortThreshold != null && (
                <span className="flex items-center gap-1"><span className="inline-block w-3 h-0.5 bg-[#ef5350]/55 border-dashed" /> Short</span>
              )}
            </div>
          </div>
          <div ref={rsiRef} />
        </>
      )}

      {/* PnL chart */}
      {hasPnl && (
        <>
          <div className="pt-2 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="text-[10px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide">Cumulative PnL</span>
              <span className="text-[10px] text-[var(--color-text-muted)] opacity-60">USD</span>
            </div>
            {finalPnl !== null && (
              <span
                className="text-[11px] font-semibold tabular-nums px-1.5 py-0.5 rounded"
                style={{
                  color: finalPnl >= 0 ? "var(--color-green)" : "var(--color-red)",
                  backgroundColor: finalPnl >= 0 ? "rgba(38,166,154,0.1)" : "rgba(239,83,80,0.1)",
                }}
              >
                {formatPnl(finalPnl)}
              </span>
            )}
          </div>
          <div ref={pnlRef} />
        </>
      )}

      {/* Position chart */}
      {hasPositionHeld && (
        <>
          <div className="pt-2 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="text-[10px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide">Position Held</span>
              <span className="text-[10px] text-[var(--color-text-muted)] opacity-60">QTY</span>
            </div>
            {finalPosition !== null && (
              <span
                className="text-[11px] font-semibold tabular-nums px-1.5 py-0.5 rounded"
                style={{
                  color: finalPosition >= 0 ? "var(--color-green)" : "var(--color-red)",
                  backgroundColor: finalPosition >= 0 ? "rgba(38,166,154,0.1)" : "rgba(239,83,80,0.1)",
                }}
              >
                {finalPosition >= 0 ? "+" : ""}{finalPosition.toFixed(4)}
              </span>
            )}
          </div>
          <div ref={posRef} />
        </>
      )}
    </div>
  );
}

// -- Main Component --

export function BacktestingTab() {
  const { server } = useServer();
  const queryClient = useQueryClient();

  // Form state
  const [configId, setConfigId] = useState("");
  const [signalInterval, setSignalInterval] = useState<string>("15m");
  const [simulationResolution, setSimulationResolution] = useState<string>("1m");
  const [makerFee, setMakerFee] = useState("0.01");
  const [takerFee, setTakerFee] = useState("0.045");
  const [entryFeeType, setEntryFeeType] = useState<FeeType>("taker");
  const [exitFeeType, setExitFeeType] = useState<FeeType>("taker");
  const [rsiLength, setRsiLength] = useState(14);
  const [rsiLongThreshold, setRsiLongThreshold] = useState(20);
  const [rsiShortThreshold, setRsiShortThreshold] = useState(70);
  const [ttEnabled, setTtEnabled] = useState(true);
  const [ttLength, setTtLength] = useState(10);
  const [ttSignalMode, setTtSignalMode] = useState<"flip" | "state" | "off">("flip");
  const [ttRequireRsi, setTtRequireRsi] = useState(false);
  const [leverage, setLeverage] = useState(5);
  const [marginQuote, setMarginQuote] = useState(1000);
  const [stopLossPct, setStopLossPct] = useState(10);
  const [takeProfitPct, setTakeProfitPct] = useState(10);
  const [startDate, setStartDate] = useState(() =>
    toDateInputValue(Math.floor(Date.now() / 1000) - 30 * 86400),
  );
  const [endDate, setEndDate] = useState(() =>
    toDateInputValue(Math.floor(Date.now() / 1000)),
  );
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [configDropdownOpen, setConfigDropdownOpen] = useState(false);
  const [configSearch, setConfigSearch] = useState("");
  const [activePreset, setActivePreset] = useState<string | null>("1M");
  const [advancedSimOpen, setAdvancedSimOpen] = useState(false);
  const [pinnedTaskId, setPinnedTaskId] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [strategyConfigLoadedId, setStrategyConfigLoadedId] = useState<string | null>(null);

  // Available configs
  const { data: configsData } = useQuery({
    queryKey: ["available-configs", server],
    queryFn: () => api.getAvailableConfigs(server!),
    enabled: !!server,
  });

  const { data: configDetail, isLoading: configDetailLoading } = useQuery({
    queryKey: ["config-detail", server, configId],
    queryFn: () => api.getConfigDetail(server!, configId),
    enabled: !!server && !!configId,
  });

  // Task list
  const {
    data: tasks,
    isLoading: tasksLoading,
  } = useQuery({
    queryKey: ["backtest-tasks", server],
    queryFn: () => api.listBacktestTasks(server!),
    enabled: !!server,
    refetchInterval: 5000,
  });

  // Selected task detail
  const { data: selectedTask, isLoading: selectedTaskLoading } = useQuery({
    queryKey: ["backtest-task", server, selectedTaskId],
    queryFn: () => api.getBacktestTask(server!, selectedTaskId!),
    enabled: !!server && !!selectedTaskId,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (status === "pending" || status === "running") return 2000;
      return false;
    },
  });

  // Pinned task detail (for comparison)
  const { data: pinnedTask } = useQuery({
    queryKey: ["backtest-task", server, pinnedTaskId],
    queryFn: () => api.getBacktestTask(server!, pinnedTaskId!),
    enabled: !!server && !!pinnedTaskId && pinnedTaskId !== selectedTaskId,
  });

  // Auto-select first completed task
  useEffect(() => {
    if (!selectedTaskId && tasks && tasks.length > 0) {
      const completed = tasks.find((t) => t.status === "completed");
      setSelectedTaskId(completed?.task_id ?? tasks[0].task_id);
    }
  }, [tasks, selectedTaskId]);

  // Toast auto-dismiss
  useEffect(() => {
    if (toast) {
      const t = setTimeout(() => setToast(null), 3000);
      return () => clearTimeout(t);
    }
  }, [toast]);

  // Auto-select default config when list loads
  useEffect(() => {
    if (configId || !configsData?.configs.length) return;
    const preferred = configsData.configs.find((c) => c.id === "hl_btc_rsi_70_20");
    setConfigId(preferred?.id ?? configsData.configs[0].id);
  }, [configsData, configId]);

  useEffect(() => {
    setStrategyConfigLoadedId(null);
  }, [configId]);

  // Populate strategy settings once per config selection (avoid refetch wiping edits).
  useEffect(() => {
    if (!configId || !configDetail?.config) return;
    if (strategyConfigLoadedId === configId) return;
    const cfg = configDetail.config;
    const interval = String(cfg.interval ?? "15m");
    if (isSupportedResolution(interval)) {
      setSignalInterval(interval);
    }
    setSimulationResolution("1m");
    if (cfg.rsi_length !== undefined) {
      setRsiLength(numField(cfg.rsi_length, 14));
    }
    if (cfg.rsi_long_threshold !== undefined) {
      setRsiLongThreshold(numField(cfg.rsi_long_threshold, 20));
    }
    if (cfg.rsi_short_threshold !== undefined) {
      setRsiShortThreshold(numField(cfg.rsi_short_threshold, 70));
    }
    if (cfg.tt_enabled !== undefined) {
      setTtEnabled(cfg.tt_enabled === true || cfg.tt_enabled === "true");
    }
    if (cfg.tt_length !== undefined) {
      setTtLength(numField(cfg.tt_length, 10));
    }
    if (cfg.tt_signal_mode === "flip" || cfg.tt_signal_mode === "state" || cfg.tt_signal_mode === "off") {
      setTtSignalMode(cfg.tt_signal_mode);
    }
    if (cfg.tt_require_rsi !== undefined) {
      setTtRequireRsi(cfg.tt_require_rsi === true || cfg.tt_require_rsi === "true");
    }
    const cfgLeverage = numField(cfg.leverage, 5);
    if (cfg.leverage !== undefined) {
      setLeverage(cfgLeverage);
    }
    if (cfg.total_amount_quote !== undefined) {
      const notional = numField(cfg.total_amount_quote, 1000);
      setMarginQuote(notional / Math.max(cfgLeverage, 1));
    }
    if (cfg.stop_loss !== undefined) {
      setStopLossPct(barrierToPositionPct(numField(cfg.stop_loss, 0.03), cfgLeverage));
    }
    if (cfg.take_profit !== undefined) {
      setTakeProfitPct(barrierToPositionPct(numField(cfg.take_profit, 0.02), cfgLeverage));
    }
    setStrategyConfigLoadedId(configId);
  }, [configId, configDetail, strategyConfigLoadedId]);

  const isDirectionalConfig =
    configDetail?.controller_type === "directional_trading" ||
    configDetail?.controller_name === "rsi_v1";

  const buildConfigOverrides = useCallback(() => {
    const overrides: Record<string, unknown> = {
      interval: signalInterval,
    };
    if (configDetail?.controller_name === "rsi_v1") {
      overrides.rsi_length = rsiLength;
      overrides.rsi_long_threshold = rsiLongThreshold;
      overrides.rsi_short_threshold = rsiShortThreshold;
      overrides.tt_enabled = ttEnabled;
      overrides.tt_length = ttLength;
      overrides.tt_signal_mode = ttSignalMode;
      overrides.tt_require_rsi = ttRequireRsi;
    }
    if (isDirectionalConfig) {
      overrides.leverage = leverage;
      overrides.total_amount_quote = marginQuote * Math.max(leverage, 1);
      overrides.stop_loss = positionPctToBarrier(stopLossPct, leverage);
      overrides.take_profit = positionPctToBarrier(takeProfitPct, leverage);
    }
    return overrides;
  }, [
    signalInterval,
    rsiLength,
    rsiLongThreshold,
    rsiShortThreshold,
    ttEnabled,
    ttLength,
    ttSignalMode,
    ttRequireRsi,
    leverage,
    marginQuote,
    stopLossPct,
    takeProfitPct,
    configDetail?.controller_name,
    isDirectionalConfig,
  ]);

  const buildSavedConfigPatch = useCallback(() => ({
    ...buildConfigOverrides(),
    backtesting_resolution: simulationResolution,
  }), [buildConfigOverrides, simulationResolution]);

  const parsedMakerFee = parseFeePercent(makerFee);
  const parsedTakerFee = parseFeePercent(takerFee);
  const effectiveTradeCost = resolveTradeCost(
    parsedMakerFee,
    parsedTakerFee,
    entryFeeType,
    exitFeeType,
  );
  const entryFeeRate = entryFeeType === "maker" ? parsedMakerFee : parsedTakerFee;
  const exitFeeRate = exitFeeType === "maker" ? parsedMakerFee : parsedTakerFee;
  const roundTripFeePct = (entryFeeRate + exitFeeRate) * 100;
  const makerFeePctLabel = parseFloat(makerFee || "0");
  const takerFeePctLabel = parseFloat(takerFee || "0");
  const entryFeePctLabel = entryFeeType === "maker" ? makerFeePctLabel : takerFeePctLabel;
  const exitFeePctLabel = exitFeeType === "maker" ? makerFeePctLabel : takerFeePctLabel;
  const positionNotionalQuote = marginQuote * Math.max(leverage, 1);

  // Submit mutation
  const backtestRangeValidation = useMemo(() => {
    const startTs = dateToStartTs(startDate);
    const endTs = dateToEndTs(endDate);
    const warmupError = validateBacktestRange(startTs, endTs, signalInterval, ttEnabled);
    if (warmupError) return warmupError;
    return validateResolutionCompatibility(signalInterval, simulationResolution);
  }, [startDate, endDate, signalInterval, simulationResolution, ttEnabled]);

  const suggestedPreset = useMemo(
    () => (ttEnabled ? suggestPresetForInterval(signalInterval) : null),
    [signalInterval, ttEnabled],
  );

  const warmupHint = useMemo(() => {
    if (!ttEnabled) return null;
    const needDays = minDaysForTargetTrend(signalInterval);
    const startTs = dateToStartTs(startDate);
    const endTs = dateToEndTs(endDate);
    const bars = barsInRange(startTs, endTs, signalInterval);
    return `${signalInterval} needs ~${needDays} days (${bars} bars in range)`;
  }, [signalInterval, startDate, endDate, ttEnabled]);

  const submitMutation = useMutation({
    mutationFn: () => {
      if (backtestRangeValidation) {
        throw new Error(backtestRangeValidation);
      }
      return api.submitBacktest(server!, {
        config_id: configId,
        start_time: dateToStartTs(startDate),
        end_time: dateToEndTs(endDate),
        backtesting_resolution: simulationResolution,
        trade_cost: effectiveTradeCost,
        maker_fee: parsedMakerFee,
        taker_fee: parsedTakerFee,
        entry_fee_type: entryFeeType,
        exit_fee_type: exitFeeType,
        config_overrides: buildConfigOverrides(),
      });
    },
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ["backtest-tasks", server] });
      if (data.task_id) setSelectedTaskId(data.task_id);
      setToast("Backtest submitted successfully");
    },
  });

  const saveSettingsMutation = useMutation({
    mutationFn: () =>
      api.updateConfig(server!, configId, buildSavedConfigPatch()),
    onSuccess: () => {
      setStrategyConfigLoadedId(null);
      queryClient.invalidateQueries({ queryKey: ["available-configs", server] });
      queryClient.invalidateQueries({ queryKey: ["config-detail", server, configId] });
      setToast("Settings saved for future runs");
    },
  });

  const analyzeMutation = useMutation({
    mutationFn: ({ force = false }: { force?: boolean } = {}) =>
      api.analyzeBacktest(server!, selectedTaskId!, {
        pinned_task_id:
          pinnedTaskId && pinnedTaskId !== selectedTaskId ? pinnedTaskId : undefined,
        force,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["backtest-task", server, selectedTaskId] });
      setToast("AI analysis complete");
    },
  });

  // Delete mutation
  const deleteMutation = useMutation({
    mutationFn: (taskId: string) => api.deleteBacktestTask(server!, taskId),
    onSuccess: (_, taskId) => {
      if (selectedTaskId === taskId) setSelectedTaskId(null);
      if (pinnedTaskId === taskId) setPinnedTaskId(null);
      queryClient.invalidateQueries({ queryKey: ["backtest-tasks", server] });
    },
  });

  const applyPreset = useCallback((label: string, days: number) => {
    const now = Math.floor(Date.now() / 1000);
    setEndDate(toDateInputValue(now));
    setStartDate(toDateInputValue(now - days * 86400));
    setActivePreset(label);
  }, []);

  // Clear active preset when dates are manually changed
  const handleStartDateChange = useCallback((val: string) => {
    setStartDate(val);
    setActivePreset(null);
  }, []);
  const handleEndDateChange = useCallback((val: string) => {
    setEndDate(val);
    setActivePreset(null);
  }, []);

  const rawTaskResults = selectedTask?.result as Record<string, unknown> | undefined;
  const processed = rawTaskResults ? extractResults(rawTaskResults) : null;

  // Pinned task processed data for comparison
  const pinnedRawResults = pinnedTask?.result as Record<string, unknown> | undefined;
  const pinnedProcessed = pinnedRawResults ? extractResults(pinnedRawResults) : null;

  // Extract config info from a task for display
  const getTaskConfigInfo = useCallback((task: Record<string, unknown>) => {
    const config = (task.config ?? {}) as Record<string, unknown>;
    const innerConfig = (config.config ?? {}) as Record<string, unknown>;
    return {
      controllerName: String(innerConfig.controller_name ?? config.controller_name ?? ""),
      configId: String(innerConfig.id ?? config.config_id ?? ""),
      tradingPair: String(innerConfig.trading_pair ?? config.trading_pair ?? ""),
      connector: String(innerConfig.connector_name ?? config.connector_name ?? ""),
      strategyTimeframe: String(innerConfig.interval ?? config.interval ?? ""),
      simulationResolution: String(config.backtesting_resolution ?? ""),
      ttSignalMode: String(innerConfig.tt_signal_mode ?? config.tt_signal_mode ?? ""),
      ttRequireRsi:
        innerConfig.tt_require_rsi === true ||
        innerConfig.tt_require_rsi === "true" ||
        config.tt_require_rsi === true ||
        config.tt_require_rsi === "true",
      startTime: (config.start_time as number) ?? 0,
      endTime: (config.end_time as number) ?? 0,
    };
  }, []);

  if (!server)
    return <p className="text-[var(--color-text-muted)]">Select a server</p>;

  const selectedConfig = configsData?.configs.find((c) => c.id === configId);

  // Group configs by controller_name
  const groupedConfigs = configsData?.configs
    .filter((c) => {
      if (!configSearch) return true;
      const q = configSearch.toLowerCase();
      return (
        c.id.toLowerCase().includes(q) ||
        (c.controller_name ?? "").toLowerCase().includes(q) ||
        (c.connector_name ?? "").toLowerCase().includes(q) ||
        (c.trading_pair ?? "").toLowerCase().includes(q)
      );
    })
    .reduce<Record<string, typeof configsData.configs>>((acc, c) => {
      const group = c.controller_name ?? "Other";
      if (!acc[group]) acc[group] = [];
      acc[group].push(c);
      return acc;
    }, {});

  // Reason why button is disabled
  const connectorWarning = selectedConfig
    ? getConnectorBacktestWarning(selectedConfig.connector_name ?? "")
    : null;

  const disabledReason = !configId
    ? "Select a controller config first"
    : backtestRangeValidation
      ? backtestRangeValidation
      : configDetailLoading
        ? "Loading config settings..."
        : configId && !configDetail
          ? "Loading config settings..."
          : strategyConfigLoadedId !== configId
            ? "Loading config settings..."
            : submitMutation.isPending
              ? "Backtest is being submitted..."
              : null;

  return (
    <div className="space-y-5">
      {/* Toast notification */}
      {toast && (
        <div className="fixed top-4 right-4 z-50 flex items-center gap-2 rounded-lg border border-[var(--color-green)]/30 bg-[var(--color-green)]/10 px-4 py-2.5 text-sm text-[var(--color-green)] shadow-lg backdrop-blur-sm animate-in fade-in slide-in-from-top-2">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          {toast}
        </div>
      )}

      {/* Config Panel */}
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-4">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-end">
          {/* Left: Config selector (wider) */}
          <div className="lg:w-[340px] lg:shrink-0">
            <label className="mb-1.5 block text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
              Controller Config
            </label>
            <div className="relative">
              <button
                onClick={() => setConfigDropdownOpen((o) => !o)}
                className="flex w-full items-center justify-between rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-3 py-2 text-sm transition-colors hover:border-[var(--color-primary)]/50 focus:border-[var(--color-primary)] focus:outline-none"
              >
                <div className="min-w-0 flex-1 text-left">
                  {selectedConfig ? (
                    <div>
                      <div className="font-medium truncate">{selectedConfig.id}</div>
                      <div className="text-[10px] text-[var(--color-text-muted)] truncate">
                        {selectedConfig.controller_name} &middot; {selectedConfig.connector_name} &middot; {selectedConfig.trading_pair}
                      </div>
                    </div>
                  ) : (
                    <span className="text-[var(--color-text-muted)]">Select a config...</span>
                  )}
                </div>
                <ChevronDown className={`h-4 w-4 shrink-0 ml-2 text-[var(--color-text-muted)] transition-transform ${configDropdownOpen ? "rotate-180" : ""}`} />
              </button>
              {configDropdownOpen && configsData && (
                <>
                  <div className="fixed inset-0 z-10" onClick={() => { setConfigDropdownOpen(false); setConfigSearch(""); }} />
                  <div className="absolute left-0 top-full z-20 mt-1 w-[420px] max-w-[90vw] rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] shadow-xl">
                    <div className="p-2 border-b border-[var(--color-border)]">
                      <input
                        type="text"
                        value={configSearch}
                        onChange={(e) => setConfigSearch(e.target.value)}
                        placeholder="Search configs..."
                        autoFocus
                        className="w-full rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-1.5 text-sm focus:border-[var(--color-primary)] focus:outline-none"
                      />
                    </div>
                    <div className="max-h-72 overflow-auto">
                      {configsData.configs.length === 0 && (
                        <div className="px-3 py-4 text-xs text-center text-[var(--color-text-muted)]">
                          No configs available
                        </div>
                      )}
                      {groupedConfigs && Object.entries(groupedConfigs).map(([group, configs]) => (
                        <div key={group}>
                          <div className="sticky top-0 bg-[var(--color-bg)] px-3 py-1.5 text-[10px] font-semibold text-[var(--color-text-muted)] uppercase tracking-wider border-b border-[var(--color-border)]">
                            {group}
                          </div>
                          {configs.map((c) => (
                            <button
                              key={c.id}
                              onClick={() => {
                                setConfigId(c.id);
                                setConfigDropdownOpen(false);
                                setConfigSearch("");
                              }}
                              className={`flex w-full flex-col gap-0.5 px-3 py-2.5 text-left transition-colors hover:bg-[var(--color-surface-hover)] ${
                                c.id === configId ? "bg-[var(--color-primary)]/10" : ""
                              }`}
                            >
                              <span className={`text-sm font-medium truncate ${c.id === configId ? "text-[var(--color-primary)]" : ""}`}>
                                {c.id}
                              </span>
                              <span className="text-[11px] text-[var(--color-text-muted)] truncate">
                                {c.connector_name} &middot; {c.trading_pair}
                              </span>
                            </button>
                          ))}
                        </div>
                      ))}
                    </div>
                  </div>
                </>
              )}
            </div>
            {connectorWarning && (
              <p className="mt-2 text-[11px] text-amber-400/90 leading-snug">
                {connectorWarning}
              </p>
            )}
          </div>

          {/* Middle: Parameters group */}
          <div className="flex flex-1 flex-wrap items-end gap-4">
            {/* Time range */}
            <div>
              <label className="mb-1.5 block text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
                Time Range
              </label>
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5">
                  <Calendar className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-muted)]" />
                  <input
                    type="date"
                    value={startDate}
                    onChange={(e) => handleStartDateChange(e.target.value)}
                    className="min-w-0 flex-1 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2 py-1.5 text-sm focus:border-[var(--color-primary)] focus:outline-none"
                  />
                  <span className="text-xs text-[var(--color-text-muted)]">to</span>
                  <input
                    type="date"
                    value={endDate}
                    onChange={(e) => handleEndDateChange(e.target.value)}
                    className="min-w-0 flex-1 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2 py-1.5 text-sm focus:border-[var(--color-primary)] focus:outline-none"
                  />
                </div>
                <div className="flex rounded-md border border-[var(--color-border)] overflow-hidden w-fit">
                  {RANGE_PRESETS.map(({ label, days }) => (
                    <button
                      key={label}
                      onClick={() => applyPreset(label, days)}
                      className={`px-2.5 py-1 text-xs font-medium transition-colors ${
                        activePreset === label
                          ? "bg-[var(--color-primary)]/15 text-[var(--color-primary)]"
                          : suggestedPreset === label && backtestRangeValidation
                            ? "bg-amber-500/15 text-amber-400"
                            : "text-[var(--color-text-muted)] hover:bg-[var(--color-surface-hover)] hover:text-[var(--color-text)]"
                      }`}
                      title={
                        suggestedPreset === label && backtestRangeValidation
                          ? `Try ${label} for ${signalInterval} Target Trend warmup`
                          : undefined
                      }
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Strategy timeframe (RSI + Target Trend candles) */}
            <div>
              <label className="mb-1.5 block text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
                Strategy Timeframe
              </label>
              <p className="mb-1.5 text-[10px] text-[var(--color-text-muted)]">
                Candle size for RSI and Target Trend signals
              </p>
              <div className="flex rounded-md border border-[var(--color-border)] overflow-hidden w-fit">
                {RESOLUTIONS.map((r) => (
                  <button
                    key={`signal-${r}`}
                    onClick={() => setSignalInterval(r)}
                    className={`px-3 py-2 text-xs font-medium transition-colors ${
                      signalInterval === r
                        ? "bg-[var(--color-primary)] text-white"
                        : "bg-[var(--color-bg)] text-[var(--color-text-muted)] hover:bg-[var(--color-surface-hover)]"
                    }`}
                  >
                    {r}
                  </button>
                ))}
              </div>
              {warmupHint && (
                <p className="mt-1.5 text-[10px] text-[var(--color-text-muted)]">{warmupHint}</p>
              )}
            </div>

            {/* Advanced: simulation resolution (defaults to 1m) */}
            <div>
              <button
                type="button"
                onClick={() => setAdvancedSimOpen((open) => !open)}
                className="mb-1.5 flex items-center gap-1 text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide hover:text-[var(--color-text)]"
              >
                <ChevronDown
                  className={`h-3.5 w-3.5 transition-transform ${advancedSimOpen ? "rotate-180" : ""}`}
                />
                Advanced
              </button>
              {advancedSimOpen && (
                <div>
                  <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                    Simulation Resolution (default 1m for TP/SL fidelity)
                  </label>
                  <div className="flex rounded-md border border-[var(--color-border)] overflow-hidden w-fit">
                    {RESOLUTIONS.map((r) => (
                      <button
                        key={`sim-${r}`}
                        onClick={() => setSimulationResolution(r)}
                        className={`px-3 py-2 text-xs font-medium transition-colors ${
                          simulationResolution === r
                            ? "bg-[var(--color-primary)] text-white"
                            : "bg-[var(--color-bg)] text-[var(--color-text-muted)] hover:bg-[var(--color-surface-hover)]"
                        }`}
                      >
                        {r}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {/* Trading fees */}
            <div>
              <label className="mb-1.5 block text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
                Trading Fees
              </label>
              <div className="flex flex-wrap items-end gap-3">
                <div>
                  <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Maker %</label>
                  <div className="flex items-center gap-1">
                    <input
                      type="number"
                      step="0.001"
                      min="0"
                      value={makerFee}
                      onChange={(e) => setMakerFee(e.target.value)}
                      className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                    />
                    <span className="text-xs text-[var(--color-text-muted)]">%</span>
                  </div>
                </div>
                <div>
                  <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Taker %</label>
                  <div className="flex items-center gap-1">
                    <input
                      type="number"
                      step="0.001"
                      min="0"
                      value={takerFee}
                      onChange={(e) => setTakerFee(e.target.value)}
                      className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                    />
                    <span className="text-xs text-[var(--color-text-muted)]">%</span>
                  </div>
                </div>
                <div>
                  <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Entry</label>
                  <select
                    value={entryFeeType}
                    onChange={(e) => setEntryFeeType(e.target.value as FeeType)}
                    className="rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm focus:border-[var(--color-primary)] focus:outline-none"
                  >
                    {FEE_TYPES.map((feeType) => (
                      <option key={`entry-${feeType}`} value={feeType}>
                        {feeType}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Exit</label>
                  <select
                    value={exitFeeType}
                    onChange={(e) => setExitFeeType(e.target.value as FeeType)}
                    className="rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm focus:border-[var(--color-primary)] focus:outline-none"
                  >
                    {FEE_TYPES.map((feeType) => (
                      <option key={`exit-${feeType}`} value={feeType}>
                        {feeType}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
              <p className="mt-1.5 text-[10px] text-[var(--color-text-muted)]">
                Round-trip {roundTripFeePct.toFixed(3)}%
                {" "}(entry {entryFeePctLabel}% + exit {exitFeePctLabel}%)
              </p>
            </div>
          </div>

          {/* Right: Run button */}
          <div className="relative group lg:shrink-0 flex flex-col gap-2">
            <button
              onClick={() => submitMutation.mutate()}
              disabled={!!disabledReason}
              className="flex items-center gap-2 rounded-lg bg-[var(--color-primary)] px-6 py-2.5 text-sm font-semibold text-white transition-all hover:brightness-110 disabled:opacity-40 disabled:cursor-not-allowed shadow-sm shadow-[var(--color-primary)]/20"
            >
              {submitMutation.isPending ? (
                <Circle className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              Run Backtest
            </button>
            {isDirectionalConfig && (
              <button
                onClick={() => saveSettingsMutation.mutate()}
                disabled={!configId || saveSettingsMutation.isPending}
                className="rounded-lg border border-[var(--color-border)] px-6 py-2 text-sm font-medium text-[var(--color-text)] transition-colors hover:bg-[var(--color-surface-hover)] disabled:opacity-40"
              >
                {saveSettingsMutation.isPending ? "Saving..." : "Save Settings"}
              </button>
            )}
            {/* Tooltip on disabled */}
            {disabledReason && (
              <div className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 hidden group-hover:block">
                <div className="whitespace-nowrap rounded-md bg-[var(--color-bg)] border border-[var(--color-border)] px-2.5 py-1.5 text-xs text-[var(--color-text-muted)] shadow-lg">
                  <div className="flex items-center gap-1.5">
                    <Info className="h-3 w-3 shrink-0" />
                    {disabledReason}
                  </div>
                  <div className="absolute top-full left-1/2 -translate-x-1/2 -mt-px">
                    <div className="border-4 border-transparent border-t-[var(--color-border)]" />
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>

        {isDirectionalConfig && (
          <div className="mt-4 border-t border-[var(--color-border)] pt-4">
            <label className="mb-3 block text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
              Strategy Settings
            </label>
            <div className="flex flex-wrap gap-4">
              {configDetail?.controller_name === "rsi_v1" && (
                <>
                  <div>
                    <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                      RSI Period
                    </label>
                    <input
                      type="number"
                      min={2}
                      max={100}
                      value={rsiLength}
                      onChange={(e) => setRsiLength(Number(e.target.value))}
                      className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                      Long below
                    </label>
                    <input
                      type="number"
                      min={1}
                      max={99}
                      value={rsiLongThreshold}
                      onChange={(e) => setRsiLongThreshold(Number(e.target.value))}
                      className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                      Short above
                    </label>
                    <input
                      type="number"
                      min={1}
                      max={99}
                      value={rsiShortThreshold}
                      onChange={(e) => setRsiShortThreshold(Number(e.target.value))}
                      className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                    />
                  </div>
                  <div className="w-full border-t border-[var(--color-border)] pt-3 mt-1">
                    <p className="mb-2 text-[10px] font-medium uppercase tracking-wide text-[var(--color-text-muted)]">
                      Target Trend (Big Beluga)
                    </p>
                    <div className="flex flex-wrap gap-4">
                      <label className="flex items-center gap-2 text-xs text-[var(--color-text-muted)]">
                        <input
                          type="checkbox"
                          checked={ttEnabled}
                          onChange={(e) => setTtEnabled(e.target.checked)}
                          className="rounded border-[var(--color-border)]"
                        />
                        Enable Target Trend
                      </label>
                      <div>
                        <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                          Trend length
                        </label>
                        <input
                          type="number"
                          min={2}
                          max={200}
                          value={ttLength}
                          onChange={(e) => setTtLength(Number(e.target.value))}
                          disabled={!ttEnabled}
                          className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none disabled:opacity-50"
                        />
                      </div>
                      <div>
                        <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                          Signal mode
                        </label>
                        <select
                          value={ttSignalMode}
                          onChange={(e) => setTtSignalMode(e.target.value as "flip" | "state" | "off")}
                          disabled={!ttEnabled}
                          className="rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm focus:border-[var(--color-primary)] focus:outline-none disabled:opacity-50"
                        >
                          <option value="flip">Flip (triangles)</option>
                          <option value="state">State (trend regime)</option>
                          <option value="off">Off (RSI only)</option>
                        </select>
                      </div>
                      <label className="flex items-center gap-2 text-xs text-[var(--color-text-muted)]">
                        <input
                          type="checkbox"
                          checked={ttRequireRsi}
                          onChange={(e) => setTtRequireRsi(e.target.checked)}
                          disabled={!ttEnabled || ttSignalMode === "off"}
                          className="rounded border-[var(--color-border)] disabled:opacity-50"
                        />
                        Require RSI confluence
                      </label>
                    </div>
                    <p className="mt-2 text-[10px] text-[var(--color-text-muted)]">
                      Flip: enter on TT▲/▼ · State: enter when RSI threshold + bullish/bearish trend · Exits use TP/SL below
                    </p>
                  </div>
                </>
              )}
              <div>
                <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                  Stop Loss % (margin)
                </label>
                <input
                  type="number"
                  min={0.01}
                  max={1000}
                  step={0.01}
                  value={stopLossPct}
                  onChange={(e) => setStopLossPct(Number(e.target.value))}
                  className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                />
                <p className="mt-1 text-[10px] text-[var(--color-text-muted)]">
                  {formatTpSlHint(stopLossPct, leverage, marginQuote)}
                </p>
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                  Take Profit % (margin)
                </label>
                <input
                  type="number"
                  min={0.01}
                  max={1000}
                  step={0.01}
                  value={takeProfitPct}
                  onChange={(e) => setTakeProfitPct(Number(e.target.value))}
                  className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                />
                <p className="mt-1 text-[10px] text-[var(--color-text-muted)]">
                  {formatTpSlHint(takeProfitPct, leverage, marginQuote)}
                </p>
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                  Leverage
                </label>
                <input
                  type="number"
                  min={1}
                  max={125}
                  step={1}
                  value={leverage}
                  onChange={(e) => setLeverage(Number(e.target.value))}
                  className="w-24 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-[10px] text-[var(--color-text-muted)]">
                  Margin (USD)
                </label>
                <input
                  type="number"
                  min={1}
                  step={1}
                  value={marginQuote}
                  onChange={(e) => setMarginQuote(Number(e.target.value))}
                  className="w-28 rounded-md border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-sm tabular-nums focus:border-[var(--color-primary)] focus:outline-none"
                />
                <p className="mt-1 text-[10px] text-[var(--color-text-muted)]">
                  Position size {formatUsd(positionNotionalQuote)} ({formatUsd(marginQuote)} × {leverage}x)
                </p>
              </div>
            </div>
          </div>
        )}
      </div>

      {saveSettingsMutation.isError && (
        <div className="rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red)]/10 px-3 py-2 text-xs text-[var(--color-red)]">
          {(saveSettingsMutation.error as Error).message}
        </div>
      )}

      {submitMutation.isError && (
        <div className="rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red)]/10 px-3 py-2 text-xs text-[var(--color-red)]">
          {(submitMutation.error as Error).message}
        </div>
      )}

      {/* Tasks + Results */}
      <div className="grid gap-4 lg:grid-cols-[300px_1fr]">
        {/* Task list sidebar */}
        <div className="space-y-2">
          <h3 className="text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
            Tasks {tasks && tasks.length > 0 && `(${tasks.length})`}
          </h3>
          <p className="text-[10px] text-[var(--color-text-muted)] leading-snug">
            Compare timeframes: run → pin → change strategy timeframe or TT/RSI settings → run again.
          </p>

          {tasksLoading && (
            <div className="flex items-center gap-2 py-4 text-xs text-[var(--color-text-muted)]">
              <Circle className="h-3.5 w-3.5 animate-spin" /> Loading...
            </div>
          )}

          {!tasksLoading && (!tasks || tasks.length === 0) && (
            <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-6 text-center text-xs text-[var(--color-text-muted)]">
              No backtest tasks yet
            </div>
          )}

          {tasks?.map((task) => {
            const style = STATUS_STYLES[task.status] ?? STATUS_STYLES.pending;
            const isSelected = task.task_id === selectedTaskId;
            const isPinned = task.task_id === pinnedTaskId;

            // Extract config info from task if available
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            const taskInfo = getTaskConfigInfo(task as any);

            // Try to get quick PnL from task result for completed tasks
            let quickPnl: number | null = null;
            if (task.status === "completed") {
              // eslint-disable-next-line @typescript-eslint/no-explicit-any
              const r = (task as any).result;
              if (r) {
                const metrics = (r.results && typeof r.results === "object") ? r.results : r;
                quickPnl = typeof metrics?.net_pnl_quote === "number"
                  ? metrics.net_pnl_quote
                  : null;
              }
            }

            return (
              <button
                key={task.task_id}
                onClick={() => setSelectedTaskId(task.task_id)}
                className={`group flex w-full items-start gap-2 rounded-lg border px-3 py-2.5 text-left text-sm transition-colors ${
                  isSelected
                    ? "border-[var(--color-primary)]/50 bg-[var(--color-primary)]/5"
                    : "border-[var(--color-border)] bg-[var(--color-surface)] hover:border-[var(--color-primary)]/30"
                }`}
              >
                <div className="min-w-0 flex-1">
                  {/* Row 1: Status + config name */}
                  <div className="flex items-center gap-2">
                    <span
                      className="inline-flex rounded-full px-1.5 py-0.5 text-[10px] font-semibold uppercase leading-none shrink-0"
                      style={{ backgroundColor: style.bg, color: style.text }}
                    >
                      {task.status}
                    </span>
                    {taskInfo.configId ? (
                      <span className="text-xs font-medium truncate">{taskInfo.configId}</span>
                    ) : (
                      <code className="truncate text-xs text-[var(--color-text-muted)]">
                        {task.task_id.slice(0, 8)}
                      </code>
                    )}
                    {task.saved && (
                      <HardDrive className="h-3 w-3 text-[var(--color-primary)] shrink-0" />
                    )}
                  </div>

                  {/* Row 2: Details line */}
                  {(taskInfo.tradingPair || taskInfo.strategyTimeframe || taskInfo.ttSignalMode || taskInfo.startTime > 0) && (
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--color-text-muted)]">
                      {taskInfo.tradingPair && (
                        <span className="font-medium">{taskInfo.tradingPair}</span>
                      )}
                      {taskInfo.strategyTimeframe && (
                        <>
                          <span>&middot;</span>
                          <span>TF {taskInfo.strategyTimeframe}</span>
                        </>
                      )}
                      {taskInfo.ttSignalMode && (
                        <>
                          <span>&middot;</span>
                          <span>TT {taskInfo.ttSignalMode}</span>
                        </>
                      )}
                      {taskInfo.ttRequireRsi && (
                        <>
                          <span>&middot;</span>
                          <span>RSI gate</span>
                        </>
                      )}
                      {taskInfo.simulationResolution && taskInfo.simulationResolution !== "1m" && (
                        <>
                          <span>&middot;</span>
                          <span>sim {taskInfo.simulationResolution}</span>
                        </>
                      )}
                      {taskInfo.startTime > 0 && taskInfo.endTime > 0 && (
                        <>
                          <span>&middot;</span>
                          <span>{tsToShortDate(taskInfo.startTime)}-{tsToShortDate(taskInfo.endTime)}</span>
                        </>
                      )}
                    </div>
                  )}

                  {/* Row 3: Quick PnL for completed */}
                  {quickPnl !== null && (
                    <div className="mt-1">
                      <span
                        className="text-xs font-semibold tabular-nums"
                        style={{ color: pnlColor(quickPnl) }}
                      >
                        {formatPnl(quickPnl)}
                      </span>
                    </div>
                  )}
                </div>

                {/* Action buttons */}
                <div className="flex flex-col gap-1 shrink-0">
                  {task.status === "completed" && (
                    <button
                      onClick={(e) => {
                        e.stopPropagation();
                        setPinnedTaskId(isPinned ? null : task.task_id);
                      }}
                      className={`rounded p-0.5 transition-all ${
                        isPinned
                          ? "text-[var(--color-primary)]"
                          : "text-[var(--color-text-muted)] opacity-0 group-hover:opacity-100 hover:text-[var(--color-primary)]"
                      }`}
                      title={isPinned ? "Unpin (remove from comparison)" : "Pin for comparison"}
                    >
                      {isPinned ? <PinOff className="h-3.5 w-3.5" /> : <Pin className="h-3.5 w-3.5" />}
                    </button>
                  )}
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      deleteMutation.mutate(task.task_id);
                    }}
                    className="rounded p-0.5 text-[var(--color-text-muted)] opacity-0 transition-all hover:text-[var(--color-red)] group-hover:opacity-100"
                    title="Delete task"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </button>
            );
          })}
        </div>

        {/* Results panel */}
        <div className="space-y-4">
          {selectedTask?.status === "pending" || selectedTask?.status === "running" ? (
            <div className="flex flex-col items-center justify-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] py-16">
              <Circle className="h-6 w-6 animate-spin text-[var(--color-primary)] mb-3" />
              <p className="text-sm text-[var(--color-text-muted)]">
                Backtest {selectedTask.status}...
              </p>
            </div>
          ) : selectedTask?.status === "failed" ? (
            <div className="rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red)]/5 p-4">
              <div className="flex items-center gap-2 text-sm font-medium text-[var(--color-red)]">
                <X className="h-4 w-4" />
                Backtest Failed
              </div>
              {selectedTask.error && (
                <p className="mt-2 text-xs text-[var(--color-text-muted)]">{selectedTask.error}</p>
              )}
            </div>
          ) : selectedTask?.status === "completed" ? (
            processed ? (
              <BacktestResults
                data={processed}
                taskConfig={selectedTask?.config as Record<string, unknown> | undefined}
                pinnedData={pinnedProcessed}
                pinnedConfig={pinnedTask?.config as Record<string, unknown> | undefined}
                analysis={selectedTask?.analysis as BacktestAnalysis | undefined}
                onAnalyze={(force) => analyzeMutation.mutate({ force })}
                isAnalyzing={analyzeMutation.isPending}
                analyzeError={
                  analyzeMutation.error instanceof Error
                    ? analyzeMutation.error.message
                    : analyzeMutation.error
                      ? String(analyzeMutation.error)
                      : null
                }
              />
            ) : rawTaskResults ? (
              <div className="space-y-4">
                <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-4">
                  <h4 className="mb-3 text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
                    Backtest Completed
                  </h4>
                  <p className="text-sm text-[var(--color-text-muted)] mb-3">
                    Results received but could not be parsed into charts. Raw data:
                  </p>
                  <pre className="max-h-96 overflow-auto rounded-lg border border-[var(--color-border)] bg-[var(--color-bg)] p-3 text-xs">
                    {JSON.stringify(rawTaskResults, null, 2)}
                  </pre>
                </div>
              </div>
            ) : (
              <div className="flex flex-col items-center justify-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] py-16 text-[var(--color-text-muted)]">
                <FlaskConical className="h-8 w-8 mb-3 opacity-30" />
                <p className="text-sm">Result payload failed to load (may be too large). Try re-running the backtest.</p>
              </div>
            )
          ) : selectedTaskLoading ? (
            <div className="flex flex-col items-center justify-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] py-16">
              <Circle className="h-6 w-6 animate-spin text-[var(--color-primary)] mb-3" />
              <p className="text-sm text-[var(--color-text-muted)]">Loading backtest...</p>
            </div>
          ) : (
            /* Empty state with guided steps */
            <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-[var(--color-border)] bg-[var(--color-surface)]/50 py-20 text-[var(--color-text-muted)]">
              <FlaskConical className="h-10 w-10 mb-4 opacity-20" />
              <p className="text-base font-medium mb-6 text-[var(--color-text)]">Run your first backtest</p>
              <div className="flex flex-col gap-3 text-sm">
                <div className="flex items-center gap-3">
                  <span className="flex h-6 w-6 items-center justify-center rounded-full bg-[var(--color-primary)]/10 text-xs font-semibold text-[var(--color-primary)]">1</span>
                  <span>Select a controller config from the dropdown above</span>
                </div>
                <div className="flex items-center gap-3">
                  <span className="flex h-6 w-6 items-center justify-center rounded-full bg-[var(--color-primary)]/10 text-xs font-semibold text-[var(--color-primary)]">2</span>
                  <span>Choose a time range and simulation resolution</span>
                </div>
                <div className="flex items-center gap-3">
                  <span className="flex h-6 w-6 items-center justify-center rounded-full bg-[var(--color-primary)]/10 text-xs font-semibold text-[var(--color-primary)]">3</span>
                  <span>Click <strong>Run Backtest</strong> to see results</span>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// -- Data Types --

interface CandleData {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

interface ExecutorData {
  id: string;
  timestamp: number;
  closeTimestamp: number;
  side: string;
  closeType: string;
  netPnlQuote: number;
  filledAmountQuote: number;
  entryPrice: number;
  closePrice: number;
}

interface PnlTimeseriesPoint {
  time: number;
  totalPnl: number;
  executorRealizedPnl: number;
  positionRealizedPnl: number;
  positionUnrealizedPnl: number;
}

interface PositionHeldPoint {
  time: number;
  longAmount: number;
  shortAmount: number;
  netAmount: number;
  unrealizedPnl: number;
}

interface RsiPoint {
  time: number;
  value: number;
}

interface BacktestData {
  netPnlQuote: number;
  netPnlPct: number;
  maxDrawdownUsd: number;
  maxDrawdownPct: number;
  totalVolume: number;
  sharpeRatio: number;
  profitFactor: number;
  totalExecutors: number;
  accuracyLong: number;
  accuracyShort: number;
  totalFees: number;
  closeTypes: Record<string, number>;
  candles: CandleData[];
  rsiSeries: RsiPoint[];
  rsiLabel: string;
  targetTrend: TargetTrendOverlay;
  pnlTimeseries: PnlTimeseriesPoint[];
  positionHeldTimeseries: PositionHeldPoint[];
  executors: ExecutorData[];
  chartDownsampled: boolean;
  chartRowCount: number;
  originalRowCount: number;
  raw: Record<string, unknown>;
}

function findRsiColumnKey(obj: Record<string, unknown>): string | null {
  for (const key of Object.keys(obj)) {
    if (/^RSI_\d+$/.test(key)) return key;
  }
  return null;
}

function extractRsiSeries(features: unknown): { series: RsiPoint[]; label: string } {
  if (!features) return { series: [], label: "" };

  if (Array.isArray(features) && features.length > 0) {
    const rsiKey = findRsiColumnKey(features[0] as Record<string, unknown>);
    if (!rsiKey) return { series: [], label: "" };
    const series = features
      .map((row: Record<string, unknown>) => ({
        time: row.timestamp as number,
        value: row[rsiKey] as number,
      }))
      .filter((p) => p.time != null && typeof p.value === "number" && !Number.isNaN(p.value));
    return { series, label: rsiKey };
  }

  if (typeof features === "object" && features !== null && "timestamp" in features) {
    const feat = features as Record<string, unknown>;
    const rsiKey = findRsiColumnKey(feat);
    if (!rsiKey) return { series: [], label: "" };

    const tsObj = feat.timestamp;
    const rsiObj = feat[rsiKey];

    if (Array.isArray(tsObj)) {
      const timestamps = tsObj as number[];
      const values = rsiObj as number[];
      const series = timestamps
        .map((t, i) => ({ time: t, value: values[i] }))
        .filter((p) => typeof p.value === "number" && !Number.isNaN(p.value));
      return { series, label: rsiKey };
    }

    if (typeof tsObj === "object" && tsObj !== null) {
      const tsRecord = tsObj as Record<string, number>;
      const rsiRecord = (rsiObj ?? {}) as Record<string, number>;
      const keys = Object.keys(tsRecord).sort((a, b) => Number(a) - Number(b));
      const series = keys
        .map((k) => ({ time: tsRecord[k], value: rsiRecord[k] }))
        .filter((p) => typeof p.value === "number" && !Number.isNaN(p.value));
      return { series, label: rsiKey };
    }
  }

  return { series: [], label: "" };
}

// -- Results Extraction --

function extractResults(taskResults: Record<string, unknown>): BacktestData | null {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const raw = taskResults as any;

  const metrics: Record<string, unknown> =
    (raw.results && typeof raw.results === "object" && !Array.isArray(raw.results))
      ? raw.results
      : raw;

  const num = (obj: Record<string, unknown>, ...keys: string[]): number => {
    for (const k of keys) {
      const v = obj[k];
      if (typeof v === "number") return v;
    }
    return 0;
  };

  const netPnlQuote = num(metrics, "net_pnl_quote", "total_pnl", "pnl");
  const netPnlPct = num(metrics, "net_pnl", "net_pnl_pct", "return_pct");
  const maxDrawdownUsd = num(metrics, "max_drawdown_usd", "max_drawdown");
  const maxDrawdownPct = num(metrics, "max_drawdown_pct");
  const totalVolume = num(metrics, "total_volume");
  const sharpeRatio = num(metrics, "sharpe_ratio", "sharpe");
  const profitFactor = num(metrics, "profit_factor");
  const totalExecutors = num(metrics, "total_executors", "total_trades", "trade_count");
  const accuracyLong = num(metrics, "accuracy_long");
  const accuracyShort = num(metrics, "accuracy_short");
  const totalFees = num(metrics, "total_fees_quote", "total_fees");

  let closeTypes: Record<string, number> = {};
  const rawCT = metrics.close_types;
  if (rawCT && typeof rawCT === "object") {
    for (const [key, value] of Object.entries(rawCT as Record<string, number>)) {
      const label = normalizeCloseType(key);
      closeTypes[label] = (closeTypes[label] ?? 0) + Number(value);
    }
  }

  let candles: CandleData[] = [];
  let rsiSeries: RsiPoint[] = [];
  let rsiLabel = "";
  let targetTrend: TargetTrendOverlay = {
    trendUpBand: [],
    trendDnBand: [],
    signals: [],
  };
  const processedData = raw.processed_data;
  if (processedData) {
    const features = processedData.features ?? processedData;
    if (Array.isArray(features)) {
      candles = features.map((f: Record<string, unknown>) => ({
        time: f.timestamp as number,
        open: f.open as number,
        high: f.high as number,
        low: f.low as number,
        close: f.close as number,
      }));
    } else if (features && typeof features === "object" && features.timestamp) {
      const tsObj = features.timestamp as Record<string, number>;
      if (Array.isArray(tsObj)) {
        const timestamps = tsObj as unknown as number[];
        const opens = features.open as unknown as number[];
        const highs = features.high as unknown as number[];
        const lows = features.low as unknown as number[];
        const closes = features.close as unknown as number[];
        candles = timestamps.map((t: number, i: number) => ({
          time: t,
          open: opens[i],
          high: highs[i],
          low: lows[i],
          close: closes[i],
        }));
      } else {
        const keys = Object.keys(tsObj).sort((a, b) => Number(a) - Number(b));
        const opensObj = (features.open ?? {}) as Record<string, number>;
        const highsObj = (features.high ?? {}) as Record<string, number>;
        const lowsObj = (features.low ?? {}) as Record<string, number>;
        const closesObj = (features.close ?? {}) as Record<string, number>;
        candles = keys.map((k) => ({
          time: tsObj[k],
          open: opensObj[k],
          high: highsObj[k],
          low: lowsObj[k],
          close: closesObj[k],
        }));
      }
    }
    const rsiExtracted = extractRsiSeries(features);
    rsiSeries = rsiExtracted.series;
    rsiLabel = rsiExtracted.label;
    targetTrend = extractTargetTrendOverlay(features);
  }

  let pnlTimeseries: PnlTimeseriesPoint[] = [];
  const rawPnlTs = raw.pnl_timeseries;
  if (Array.isArray(rawPnlTs) && rawPnlTs.length > 0) {
    pnlTimeseries = rawPnlTs.map((p: Record<string, unknown>) => ({
      time: p.timestamp as number,
      totalPnl: (p.total_pnl ?? 0) as number,
      executorRealizedPnl: (p.executor_realized_pnl ?? 0) as number,
      positionRealizedPnl: (p.position_realized_pnl ?? 0) as number,
      positionUnrealizedPnl: (p.position_unrealized_pnl ?? 0) as number,
    }));
  }

  let executors: ExecutorData[] = [];
  const rawExecutors = raw.executors;
  if (Array.isArray(rawExecutors)) {
    executors = rawExecutors
      .filter((e: Record<string, unknown>) => e.timestamp != null)
      .map((e: Record<string, unknown>) => {
        const config = (e.config ?? {}) as Record<string, unknown>;
        const customInfo = (e.custom_info ?? {}) as Record<string, unknown>;
        const entryPrice = (customInfo.current_position_average_price ?? config.entry_price ?? e.entry_price ?? 0) as number;
        const closeTimestamp = (e.close_timestamp ?? 0) as number;
        const rawFilled = (e.filled_amount_quote ?? 0) as number;
        const closeType = normalizeCloseType(e.close_type);
        const isClosed = closeTimestamp > 0 && closeType !== "POSITION_HOLD";
        return {
          id: String(e.id ?? e.executor_id ?? ""),
          timestamp: (e.timestamp ?? 0) as number,
          closeTimestamp,
          side: normalizeSide(e.side),
          closeType,
          netPnlQuote: (e.net_pnl_quote ?? 0) as number,
          filledAmountQuote: resolveEntryNotionalQuote(config, entryPrice, rawFilled, isClosed),
          entryPrice,
          closePrice: (customInfo.close_price ?? e.close_price ?? 0) as number,
        };
      });
  }

  let positionHeldTimeseries: PositionHeldPoint[] = [];
  const rawPosTs = raw.position_held_timeseries;
  if (Array.isArray(rawPosTs) && rawPosTs.length > 0) {
    positionHeldTimeseries = rawPosTs.map((p: Record<string, unknown>) => ({
      time: (p.timestamp ?? 0) as number,
      longAmount: (p.long_amount ?? 0) as number,
      shortAmount: (p.short_amount ?? 0) as number,
      netAmount: (p.net_amount ?? 0) as number,
      unrealizedPnl: (p.unrealized_pnl ?? 0) as number,
    }));
  }

  if (netPnlQuote === 0 && totalExecutors === 0 && candles.length === 0 && executors.length === 0 && pnlTimeseries.length === 0) {
    const hasAnything = Object.keys(metrics).length > 0 || Object.keys(raw).length > 1;
    if (!hasAnything) return null;
  }

  return {
    netPnlQuote,
    netPnlPct,
    maxDrawdownUsd,
    maxDrawdownPct,
    totalVolume,
    sharpeRatio,
    profitFactor,
    totalExecutors,
    accuracyLong,
    accuracyShort,
    totalFees,
    closeTypes,
    candles,
    rsiSeries,
    rsiLabel,
    targetTrend,
    pnlTimeseries,
    positionHeldTimeseries,
    executors,
    chartDownsampled: raw.chart_downsampled === true,
    chartRowCount: num(raw, "chart_row_count"),
    originalRowCount: num(raw, "original_row_count"),
    raw: taskResults,
  };
}

function normalizeSide(side: unknown): string {
  if (typeof side === "string") {
    if (side === "1" || side.toUpperCase() === "BUY" || side === "TradeType.BUY") return "BUY";
    if (side === "2" || side.toUpperCase() === "SELL" || side === "TradeType.SELL") return "SELL";
    return side;
  }
  if (typeof side === "number") return side === 1 ? "BUY" : "SELL";
  return String(side ?? "");
}

// -- Results Display --

function BacktestResults({
  data,
  taskConfig,
  pinnedData,
  pinnedConfig,
  analysis,
  onAnalyze,
  isAnalyzing,
  analyzeError,
}: {
  data: BacktestData;
  taskConfig?: Record<string, unknown>;
  pinnedData?: BacktestData | null;
  pinnedConfig?: Record<string, unknown>;
  analysis?: BacktestAnalysis;
  onAnalyze?: (force?: boolean) => void;
  isAnalyzing?: boolean;
  analyzeError?: string | null;
}) {
  const [showRaw, setShowRaw] = useState(false);
  const [showExecutors, setShowExecutors] = useState(false);
  const [showConfig, setShowConfig] = useState(false);
  const [showAnalysis, setShowAnalysis] = useState(true);
  const [chartExpanded, setChartExpanded] = useState(false);

  const controllerConfig = (taskConfig?.config ?? {}) as Record<string, unknown>;
  const controllerName = String(controllerConfig.controller_name ?? "");
  const configId = String(controllerConfig.id ?? "");
  const resultLeverage = Math.max(numField(controllerConfig.leverage, 1), 1);
  const marginReturnPct = data.netPnlPct * resultLeverage;
  const chartRsiLongThreshold = controllerConfig.rsi_long_threshold != null
    ? numField(controllerConfig.rsi_long_threshold, 20)
    : undefined;
  const chartRsiShortThreshold = controllerConfig.rsi_short_threshold != null
    ? numField(controllerConfig.rsi_short_threshold, 70)
    : undefined;
  const ttEnabledInConfig = controllerConfig.tt_enabled === true
    || controllerConfig.tt_enabled === "true";
  const ttModeInConfig = String(controllerConfig.tt_signal_mode ?? "state");
  const ttMissingFromResult = ttEnabledInConfig
    && ttModeInConfig !== "off"
    && !hasTargetTrendFeatures(data.raw.processed_data
      ? ((data.raw.processed_data as Record<string, unknown>).features ?? data.raw.processed_data)
      : null);

  // Close types total for stacked bar
  const closeTypesTotal = Object.values(data.closeTypes).reduce((s, v) => s + v, 0);

  return (
    <div className="space-y-4">
      {/* Collapsible config header */}
      {taskConfig && (
        <div className="rounded-lg border border-[var(--color-border)] overflow-hidden">
          <button
            onClick={() => setShowConfig((v) => !v)}
            className="flex w-full items-center justify-between bg-[var(--color-surface)] px-4 py-2.5 hover:bg-[var(--color-surface-hover)] transition-colors"
          >
            <div className="flex items-center gap-2 min-w-0">
              <FlaskConical className="h-3.5 w-3.5 text-[var(--color-primary)] shrink-0" />
              <span className="text-sm font-medium truncate">
                {controllerName || "Config"}
              </span>
              {configId && (
                <code className="text-xs text-[var(--color-text-muted)] truncate">
                  {configId}
                </code>
              )}
            </div>
            <ChevronDown className={`h-3.5 w-3.5 shrink-0 text-[var(--color-text-muted)] transition-transform ${showConfig ? "rotate-180" : ""}`} />
          </button>
          {showConfig && (
            <div className="border-t border-[var(--color-border)] bg-[var(--color-bg)] p-4">
              <div className="grid grid-cols-2 gap-x-6 gap-y-1.5 text-xs sm:grid-cols-3 lg:grid-cols-4">
                {Object.entries(controllerConfig)
                  .filter(([k]) => k !== "id" && k !== "controller_name" && k !== "type")
                  .map(([key, value]) => {
                    let display = String(value);
                    if (
                      (key === "take_profit" || key === "stop_loss")
                      && typeof value === "number"
                    ) {
                      display = `${barrierToPositionPct(value, resultLeverage).toFixed(2)}% margin`;
                    } else if (key === "total_amount_quote" && typeof value === "number") {
                      display = `${formatUsd(value)} notional (${formatUsd(value / resultLeverage)} margin @ ${resultLeverage}x)`;
                    }
                    return (
                    <div key={key} className="flex items-baseline gap-1.5 min-w-0">
                      <span className="text-[var(--color-text-muted)] shrink-0">{key.replace(/_/g, " ")}:</span>
                      <span className="font-medium tabular-nums truncate">{display}</span>
                    </div>
                    );
                  })}
              </div>
            </div>
          )}
        </div>
      )}

      {/* AI analysis */}
      {onAnalyze && (
        <div className="rounded-lg border border-[var(--color-primary)]/30 bg-[var(--color-primary)]/5 overflow-hidden">
          <div className="flex items-center justify-between gap-3 px-4 py-3 border-b border-[var(--color-primary)]/20">
            <button
              onClick={() => setShowAnalysis((v) => !v)}
              className="flex items-center gap-2 min-w-0 text-left"
            >
              <Sparkles className="h-4 w-4 text-[var(--color-primary)] shrink-0" />
              <div>
                <div className="text-sm font-medium">AI Analysis</div>
                {analysis?.model && (
                  <div className="text-[10px] text-[var(--color-text-muted)]">
                    {analysis.model}
                    {analysis.generated_at
                      ? ` · ${new Date(analysis.generated_at * 1000).toLocaleString()}`
                      : ""}
                  </div>
                )}
              </div>
              <ChevronDown
                className={`h-3.5 w-3.5 shrink-0 text-[var(--color-text-muted)] transition-transform ${showAnalysis ? "rotate-180" : ""}`}
              />
            </button>
            <div className="flex items-center gap-2 shrink-0">
              {analysis?.text && (
                <button
                  onClick={() => onAnalyze(true)}
                  disabled={isAnalyzing}
                  className="rounded-md border border-[var(--color-border)] px-3 py-1.5 text-xs font-medium transition-colors hover:bg-[var(--color-surface-hover)] disabled:opacity-40"
                >
                  Re-analyze
                </button>
              )}
              <button
                onClick={() => onAnalyze(Boolean(analysis?.text))}
                disabled={isAnalyzing}
                className="flex items-center gap-1.5 rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-semibold text-white transition-all hover:brightness-110 disabled:opacity-40"
              >
                {isAnalyzing ? (
                  <Circle className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5" />
                )}
                {analysis?.text ? "Refresh" : "Analyze Results"}
              </button>
            </div>
          </div>
          {showAnalysis && (
            <div className="px-4 py-4">
              {isAnalyzing && !analysis?.text && (
                <div className="flex items-center gap-2 text-sm text-[var(--color-text-muted)]">
                  <Circle className="h-4 w-4 animate-spin text-[var(--color-primary)]" />
                  Analyzing backtest results...
                </div>
              )}
              {analyzeError && (
                <div className="mb-3 rounded-md border border-[var(--color-red)]/30 bg-[var(--color-red)]/10 px-3 py-2 text-xs text-[var(--color-red)]">
                  {analyzeError}
                </div>
              )}
              {analysis?.text ? (
                <div className="chat-markdown text-sm leading-relaxed">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{analysis.text}</ReactMarkdown>
                </div>
              ) : !isAnalyzing ? (
                <p className="text-sm text-[var(--color-text-muted)]">
                  Get an AI review of performance, risk, and concrete parameter recommendations.
                  {pinnedData ? " Your pinned run will be used as a baseline." : ""}
                </p>
              ) : null}
            </div>
          )}
        </div>
      )}

      {/* Hero stat cards: Net PnL & Return (larger) */}
      <div className="grid grid-cols-2 gap-3">
        <HeroStatCard
          label="Net PnL"
          value={formatPnl(data.netPnlQuote)}
          pnl={data.netPnlQuote}
        />
        <HeroStatCard
          label="Return (margin)"
          value={formatMetricPct(marginReturnPct)}
          pnl={marginReturnPct}
          hint={`${formatMetricPct(data.netPnlPct)} on notional · ${resultLeverage}x`}
        />
      </div>

      {/* Secondary stat cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Executors" value={String(data.totalExecutors)} />
        <StatCard
          label="Sharpe Ratio"
          value={formatMetricFixed(data.sharpeRatio, 2)}
          color={data.sharpeRatio > 0 ? "var(--color-green)" : "var(--color-red)"}
        />
        <StatCard
          label="Profit Factor"
          value={formatMetricFixed(data.profitFactor, 2)}
          color={data.profitFactor > 1 ? "var(--color-green)" : "var(--color-red)"}
        />
        <StatCard
          label="Max Drawdown"
          value={
            Number.isFinite(data.maxDrawdownUsd)
              ? formatUsd(-Math.abs(data.maxDrawdownUsd))
              : Number.isFinite(data.maxDrawdownPct)
                ? formatPct(-Math.abs(data.maxDrawdownPct))
                : "\u2014"
          }
          color="var(--color-red)"
        />
      </div>

      {/* Accuracy & fees row */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          label="Accuracy Long"
          value={Number.isFinite(data.accuracyLong) ? (data.accuracyLong * 100).toFixed(1) + "%" : "\u2014"}
          color={data.accuracyLong >= 0.5 ? "var(--color-green)" : "var(--color-red)"}
        />
        <StatCard
          label="Accuracy Short"
          value={Number.isFinite(data.accuracyShort) ? (data.accuracyShort * 100).toFixed(1) + "%" : "\u2014"}
          color={data.accuracyShort >= 0.5 ? "var(--color-green)" : "var(--color-red)"}
        />
        <StatCard
          label="Round-trip Volume"
          value={formatMetricUsd(data.totalVolume)}
        />
        <StatCard
          label="Total Fees"
          value={formatMetricUsd(data.totalFees)}
          color="var(--color-red)"
        />
      </div>

      {/* Close types - stacked bar */}
      {closeTypesTotal > 0 && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
          <div className="text-[10px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide mb-2">
            Close Type Distribution
          </div>
          {/* Stacked bar */}
          <div className="flex h-3 rounded-full overflow-hidden mb-2">
            {Object.entries(data.closeTypes).map(([type, count]) => {
              const ct = CLOSE_TYPE_LABELS[type];
              const pct = (count / closeTypesTotal) * 100;
              if (pct < 0.5) return null;
              return (
                <div
                  key={type}
                  className="h-full transition-all"
                  style={{
                    width: `${pct}%`,
                    backgroundColor: ct?.color ?? "#78909c",
                  }}
                  title={`${ct?.label ?? type}: ${count} (${pct.toFixed(1)}%)`}
                />
              );
            })}
          </div>
          {/* Legend */}
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {Object.entries(data.closeTypes).map(([type, count]) => {
              const ct = CLOSE_TYPE_LABELS[type];
              const pct = (count / closeTypesTotal) * 100;
              return (
                <div key={type} className="flex items-center gap-1.5 text-xs">
                  <span
                    className="inline-block h-2 w-2 rounded-full"
                    style={{ backgroundColor: ct?.color ?? "#78909c" }}
                  />
                  <span className="font-medium">{ct?.label ?? type}</span>
                  <span className="text-[var(--color-text-muted)]">{count}</span>
                  <span className="text-[var(--color-text-muted)]">({pct.toFixed(0)}%)</span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Comparison table */}
      {pinnedData && (
        <ComparisonTable current={data} pinned={pinnedData} pinnedConfig={pinnedConfig} currentConfig={taskConfig} />
      )}

      {ttMissingFromResult && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Target Trend is enabled but this result has no TT columns. Restart hummingbot-api with the
          updated controller and re-run the backtest.
        </div>
      )}

      {data.chartDownsampled && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-xs text-[var(--color-text-muted)]">
          Chart downsampled for performance ({data.chartRowCount.toLocaleString()} of{" "}
          {data.originalRowCount.toLocaleString()} bars shown). Metrics use the full simulation.
        </div>
      )}

      {/* Chart */}
      {data.candles.length > 0 && (
        <>
          <div className="relative">
            <button
              onClick={() => setChartExpanded(true)}
              className="absolute top-2 right-2 z-10 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] p-1.5 text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-primary)]/50 transition-colors"
              title="Expand chart"
            >
              <Maximize2 className="h-4 w-4" />
            </button>
            <BacktestChart
              data={data}
              rsiLongThreshold={chartRsiLongThreshold}
              rsiShortThreshold={chartRsiShortThreshold}
            />
          </div>

          {chartExpanded && (
            <div className="fixed inset-0 z-50 flex flex-col bg-[var(--color-bg)]">
              <div className="flex items-center justify-between border-b border-[var(--color-border)] px-4 py-2">
                <span className="text-sm font-medium">Backtest Report</span>
                <button
                  onClick={() => setChartExpanded(false)}
                  className="rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] p-1.5 text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors"
                  title="Close"
                >
                  <Minimize2 className="h-4 w-4" />
                </button>
              </div>
              <div className="flex-1 overflow-auto p-4">
                <BacktestChart
              data={data}
              rsiLongThreshold={chartRsiLongThreshold}
              rsiShortThreshold={chartRsiShortThreshold}
            />
              </div>
            </div>
          )}
        </>
      )}

      {/* Executors table */}
      {data.executors.length > 0 && (
        <div className="rounded-lg border border-[var(--color-border)] overflow-hidden">
          <button
            onClick={() => setShowExecutors((v) => !v)}
            className="flex w-full items-center justify-between bg-[var(--color-surface)] px-4 py-2.5 border-b border-[var(--color-border)] hover:bg-[var(--color-surface-hover)] transition-colors"
          >
            <h4 className="text-xs font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
              Executors ({data.executors.length})
            </h4>
            <ChevronDown className={`h-3.5 w-3.5 text-[var(--color-text-muted)] transition-transform ${showExecutors ? "rotate-180" : ""}`} />
          </button>
          {showExecutors && (
            <div className="max-h-80 overflow-auto">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-[var(--color-surface)]">
                  <tr className="border-b border-[var(--color-border)]">
                    <th className="whitespace-nowrap px-3 py-2 text-left text-xs font-medium text-[var(--color-text-muted)]">Time</th>
                    <th className="whitespace-nowrap px-3 py-2 text-left text-xs font-medium text-[var(--color-text-muted)]">Side</th>
                    <th className="whitespace-nowrap px-3 py-2 text-left text-xs font-medium text-[var(--color-text-muted)]">Close</th>
                    <th className="whitespace-nowrap px-3 py-2 text-right text-xs font-medium text-[var(--color-text-muted)]">Entry</th>
                    <th className="whitespace-nowrap px-3 py-2 text-right text-xs font-medium text-[var(--color-text-muted)]">Exit</th>
                    <th className="whitespace-nowrap px-3 py-2 text-right text-xs font-medium text-[var(--color-text-muted)]">Notional</th>
                    <th className="whitespace-nowrap px-3 py-2 text-right text-xs font-medium text-[var(--color-text-muted)]">PnL</th>
                  </tr>
                </thead>
                <tbody>
                  {data.executors.map((ex, i) => {
                    const ct = CLOSE_TYPE_LABELS[ex.closeType];
                    return (
                      <tr
                        key={ex.id || i}
                        className="border-b border-[var(--color-border)] last:border-b-0 hover:bg-[var(--color-surface-hover)] transition-colors"
                      >
                        <td className="whitespace-nowrap px-3 py-1.5 text-xs text-[var(--color-text-muted)] tabular-nums">
                          {ex.timestamp ? tsToDateTime(ex.timestamp) : "\u2014"}
                        </td>
                        <td className="whitespace-nowrap px-3 py-1.5">
                          <span
                            className="text-xs font-semibold"
                            style={{ color: ex.side === "BUY" ? "var(--color-green)" : "var(--color-red)" }}
                          >
                            {ex.side}
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-1.5">
                          <span
                            className="inline-flex rounded px-1 py-0.5 text-[10px] font-semibold"
                            style={{ backgroundColor: (ct?.color ?? "#78909c") + "22", color: ct?.color ?? "#78909c" }}
                          >
                            {ct?.label ?? ex.closeType}
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-1.5 text-right tabular-nums text-xs">
                          {ex.entryPrice ? ex.entryPrice.toPrecision(6) : "\u2014"}
                        </td>
                        <td className="whitespace-nowrap px-3 py-1.5 text-right tabular-nums text-xs">
                          {ex.closePrice ? ex.closePrice.toPrecision(6) : "\u2014"}
                        </td>
                        <td className="whitespace-nowrap px-3 py-1.5 text-right tabular-nums text-xs">
                          {formatMetricUsd(ex.filledAmountQuote)}
                        </td>
                        <td
                          className="whitespace-nowrap px-3 py-1.5 text-right tabular-nums text-xs font-medium"
                          style={{ color: pnlColor(ex.netPnlQuote) }}
                        >
                          {formatPnl(ex.netPnlQuote)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Raw results toggle */}
      <div>
        <button
          onClick={() => setShowRaw((v) => !v)}
          className="text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors"
        >
          {showRaw ? "Hide" : "Show"} raw results
        </button>
        {showRaw && (
          <pre className="mt-2 max-h-64 overflow-auto rounded-lg border border-[var(--color-border)] bg-[var(--color-bg)] p-3 text-xs">
            {JSON.stringify(data.raw, null, 2)}
          </pre>
        )}
      </div>
    </div>
  );
}

// -- Comparison Table --

function ComparisonTable({
  current,
  pinned,
  currentConfig,
  pinnedConfig,
}: {
  current: BacktestData;
  pinned: BacktestData;
  currentConfig?: Record<string, unknown>;
  pinnedConfig?: Record<string, unknown>;
}) {
  const currentName = String((currentConfig?.config as Record<string, unknown>)?.id ?? "Current");
  const pinnedName = String((pinnedConfig?.config as Record<string, unknown>)?.id ?? "Pinned");

  const currentLeverage = Math.max(
    numField((currentConfig?.config as Record<string, unknown> | undefined)?.leverage, 1),
    1,
  );
  const pinnedLeverage = Math.max(
    numField((pinnedConfig?.config as Record<string, unknown> | undefined)?.leverage, 1),
    1,
  );

  const rows: { label: string; currentVal: string; pinnedVal: string; currentColor?: string; pinnedColor?: string }[] = [
    {
      label: "Net PnL",
      currentVal: formatPnl(current.netPnlQuote),
      pinnedVal: formatPnl(pinned.netPnlQuote),
      currentColor: pnlColor(current.netPnlQuote),
      pinnedColor: pnlColor(pinned.netPnlQuote),
    },
    {
      label: "Return (margin)",
      currentVal: formatMetricPct(current.netPnlPct * currentLeverage),
      pinnedVal: formatMetricPct(pinned.netPnlPct * pinnedLeverage),
      currentColor: pnlColor(current.netPnlPct * currentLeverage),
      pinnedColor: pnlColor(pinned.netPnlPct * pinnedLeverage),
    },
    {
      label: "Sharpe",
      currentVal: formatMetricFixed(current.sharpeRatio, 2),
      pinnedVal: formatMetricFixed(pinned.sharpeRatio, 2),
    },
    {
      label: "Profit Factor",
      currentVal: formatMetricFixed(current.profitFactor, 2),
      pinnedVal: formatMetricFixed(pinned.profitFactor, 2),
    },
    {
      label: "Max Drawdown",
      currentVal: Number.isFinite(current.maxDrawdownUsd)
        ? formatUsd(-Math.abs(current.maxDrawdownUsd))
        : Number.isFinite(current.maxDrawdownPct)
          ? formatPct(-Math.abs(current.maxDrawdownPct))
          : "\u2014",
      pinnedVal: Number.isFinite(pinned.maxDrawdownUsd)
        ? formatUsd(-Math.abs(pinned.maxDrawdownUsd))
        : Number.isFinite(pinned.maxDrawdownPct)
          ? formatPct(-Math.abs(pinned.maxDrawdownPct))
          : "\u2014",
      currentColor: "var(--color-red)",
      pinnedColor: "var(--color-red)",
    },
    {
      label: "Executors",
      currentVal: String(current.totalExecutors),
      pinnedVal: String(pinned.totalExecutors),
    },
    {
      label: "Round-trip Volume",
      currentVal: formatMetricUsd(current.totalVolume),
      pinnedVal: formatMetricUsd(pinned.totalVolume),
    },
    {
      label: "Fees",
      currentVal: formatMetricUsd(current.totalFees),
      pinnedVal: formatMetricUsd(pinned.totalFees),
    },
  ];

  return (
    <div className="rounded-lg border border-[var(--color-primary)]/30 bg-[var(--color-primary)]/5 overflow-hidden">
      <div className="flex items-center gap-2 px-4 py-2 border-b border-[var(--color-primary)]/20">
        <Pin className="h-3.5 w-3.5 text-[var(--color-primary)]" />
        <span className="text-xs font-medium text-[var(--color-primary)] uppercase tracking-wide">Comparison</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-[var(--color-border)]">
              <th className="px-4 py-2 text-left text-xs font-medium text-[var(--color-text-muted)]">Metric</th>
              <th className="px-4 py-2 text-right text-xs font-medium text-[var(--color-text)]">
                {currentName}
                <span className="ml-1 text-[10px] text-[var(--color-text-muted)]">(selected)</span>
              </th>
              <th className="px-4 py-2 text-right text-xs font-medium text-[var(--color-text-muted)]">
                {pinnedName}
                <span className="ml-1 text-[10px]">(pinned)</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.label} className="border-b border-[var(--color-border)] last:border-b-0">
                <td className="px-4 py-1.5 text-xs text-[var(--color-text-muted)]">{row.label}</td>
                <td
                  className="px-4 py-1.5 text-right text-xs font-semibold tabular-nums"
                  style={row.currentColor ? { color: row.currentColor } : undefined}
                >
                  {row.currentVal}
                </td>
                <td
                  className="px-4 py-1.5 text-right text-xs font-semibold tabular-nums"
                  style={row.pinnedColor ? { color: row.pinnedColor } : undefined}
                >
                  {row.pinnedVal}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// -- Stat Cards --

function HeroStatCard({
  label,
  value,
  pnl,
  hint,
}: {
  label: string;
  value: string;
  pnl: number;
  hint?: string;
}) {
  const isPositive = pnl >= 0;
  return (
    <div
      className="rounded-lg border px-4 py-4"
      style={{
        borderColor: isPositive ? "rgba(38,166,154,0.3)" : "rgba(239,83,80,0.3)",
        backgroundColor: isPositive ? "rgba(38,166,154,0.05)" : "rgba(239,83,80,0.05)",
      }}
    >
      <div className="text-[11px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
        {label}
      </div>
      <div
        className="mt-1 text-2xl font-bold tabular-nums"
        style={{ color: pnlColor(pnl) }}
      >
        {value}
      </div>
      {hint && (
        <div className="mt-1 text-[10px] text-[var(--color-text-muted)]">{hint}</div>
      )}
    </div>
  );
}

function StatCard({
  label,
  value,
  color,
}: {
  label: string;
  value: string;
  color?: string;
}) {
  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2.5">
      <div className="text-[10px] font-medium text-[var(--color-text-muted)] uppercase tracking-wide">
        {label}
      </div>
      <div
        className="mt-0.5 text-lg font-semibold tabular-nums"
        style={color ? { color } : undefined}
      >
        {value}
      </div>
    </div>
  );
}
