import type { ExecutorInfo } from "./api";
import { getThemeColors, pnlHexColor, sideColor } from "./theme-colors";

// ── Overlay Model ──

export interface PriceLine {
  price: number;
  label: string;
  color: string;
  style: "solid" | "dashed" | "dotted";
  lineWidth?: number;
  /** Default true. Hide when labels would stack (e.g. trail delta vs TS arm). */
  axisLabelVisible?: boolean;
}

export interface ChartMarker {
  time: number;
  price: number;
  position: "aboveBar" | "belowBar";
  shape: "arrowUp" | "arrowDown" | "circle";
  color: string;
  text: string;
}

/** A line segment connecting entry → exit on the chart */
export interface ExecutorSegment {
  entryTime: number;
  entryPrice: number;
  exitTime: number;
  exitPrice: number;
  color: string;
}

/** A box representing a grid executor's price range over time */
export interface GridBox {
  startTime: number;
  endTime: number;
  startPrice: number;
  endPrice: number;
  limitPrice?: number;
  color: string;
}

/** Shaded band for trailing-stop close window on the chart */
export interface TrailWindow {
  top: number;
  bottom: number;
  armed: boolean;
  activationPrice: number;
  trailClosePrice: number;
  activationPct: number;
  deltaPct: number;
}

export interface OverlayCandle {
  time: number; // unix seconds
  high: number;
  low: number;
}

export interface ExecutorOverlay {
  executorId: string;
  type: string;
  side: "buy" | "sell";
  status: string;
  closeType: string;
  pnl: number;
  pnlPct: number;
  volume: number;
  fees: number;
  /** Full-width price lines (only shown for ≤ 1 executor) */
  priceLines: PriceLine[];
  markers: ChartMarker[];
  /** Entry→exit segment line (position/generic executors) */
  segment?: ExecutorSegment;
  /** Grid range box (grid executors) */
  gridBox?: GridBox;
  /** Trailing stop activation + close-trail window */
  trailWindow?: TrailWindow;
  timeRange: { start: number; end: number };
  /** Original executor config for rich tooltips */
  config?: Record<string, unknown>;
  /** Entry price for display */
  entryPrice?: number;
  /** Exit/current price for display */
  exitPrice?: number;
}

// ── Helpers ──

function normSide(side: string): "buy" | "sell" {
  const s = side.toLowerCase();
  return s === "buy" || s === "1" ? "buy" : "sell";
}

function closeTypeLabel(closeType: string): string {
  const ct = closeType?.toLowerCase() ?? "";
  if (ct.includes("take_profit") || ct.includes("tp")) return "TP";
  if (ct.includes("stop_loss") || ct.includes("sl")) return "SL";
  if (ct.includes("trailing")) return "TS";
  if (ct.includes("time_limit")) return "TL";
  if (ct.includes("signal_flip")) return "SF";
  if (ct.includes("early_stop")) return "ES";
  return ct ? ct.replace(/_/g, " ") : "closed";
}

function isActiveStatus(status: string): boolean {
  const s = status?.toLowerCase() ?? "";
  return s === "running" || s === "active_position" || s === "active";
}

function parseTripleBarrier(config: Record<string, unknown>): Record<string, unknown> {
  const raw = config.triple_barrier_config;
  if (!raw) return {};
  if (typeof raw === "string") {
    try {
      return JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return {};
    }
  }
  return typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
}

/** Read SL/TP/trailing fractions from nested TBC with flat fallbacks. */
export function readBarrierPercents(config: Record<string, unknown>): {
  takeProfit: number;
  stopLoss: number;
  trailingActivation: number;
  trailingDelta: number;
} {
  const tbc = parseTripleBarrier(config);
  const nestedTrail = (tbc.trailing_stop || {}) as Record<string, unknown>;
  const flatTrail = (config.trailing_stop || {}) as Record<string, unknown>;
  const takeProfit = Number(tbc.take_profit ?? config.take_profit);
  const stopLoss = Number(tbc.stop_loss ?? config.stop_loss);
  const trailingActivation = Number(
    nestedTrail.activation_price ??
      config.trailing_stop_activation_price_delta ??
      flatTrail.activation_price,
  );
  const trailingDelta = Number(
    nestedTrail.trailing_delta ?? flatTrail.trailing_delta ?? config.trailing_delta,
  );
  return {
    takeProfit: Number.isFinite(takeProfit) ? takeProfit : 0,
    stopLoss: Number.isFinite(stopLoss) ? stopLoss : 0,
    trailingActivation: Number.isFinite(trailingActivation) ? trailingActivation : 0,
    trailingDelta: Number.isFinite(trailingDelta) ? trailingDelta : 0,
  };
}

function candleTimeSec(c: OverlayCandle): number {
  return c.time > 1e12 ? Math.floor(c.time / 1000) : c.time;
}

/** Compute trailing activation + close-trail window (approx from config + candles). */
export function computeTrailWindow(args: {
  side: "buy" | "sell";
  entry: number;
  activationPct: number;
  deltaPct: number;
  netPnlPct: number;
  candles: OverlayCandle[];
  startSec: number;
  endSec: number;
}): TrailWindow | null {
  const { side, entry, activationPct, deltaPct, netPnlPct, candles, startSec, endSec } = args;
  if (!(entry > 0) || !(activationPct > 0) || !(deltaPct > 0)) return null;

  const activationPrice =
    side === "buy" ? entry * (1 + activationPct) : entry * (1 - activationPct);
  const armed = Number(netPnlPct) >= activationPct;

  let trailClosePrice: number;
  let top: number;
  let bottom: number;

  if (!armed) {
    // Pre-arm: show how wide the pullback band is once activated.
    trailClosePrice =
      side === "buy"
        ? activationPrice * (1 - deltaPct)
        : activationPrice * (1 + deltaPct);
    top = Math.max(activationPrice, trailClosePrice);
    bottom = Math.min(activationPrice, trailClosePrice);
  } else {
    let extreme = activationPrice;
    for (const c of candles) {
      const t = candleTimeSec(c);
      if (t < startSec || t > endSec + 1) continue;
      if (side === "buy") extreme = Math.max(extreme, c.high);
      else extreme = Math.min(extreme, c.low);
    }
    trailClosePrice =
      side === "buy" ? extreme * (1 - deltaPct) : extreme * (1 + deltaPct);
    top = Math.max(extreme, trailClosePrice);
    bottom = Math.min(extreme, trailClosePrice);
  }

  return {
    top,
    bottom,
    armed,
    activationPrice,
    trailClosePrice,
    activationPct,
    deltaPct,
  };
}

/** Nearby prices to autoscale: candles, entry, mark. Trail only if armed or close. */
export function overlayScalePrices(
  overlay: ExecutorOverlay,
  candles: OverlayCandle[] = [],
): number[] {
  const out: number[] = [];
  if (overlay.entryPrice && overlay.entryPrice > 0) out.push(overlay.entryPrice);
  if (overlay.exitPrice && overlay.exitPrice > 0) out.push(overlay.exitPrice);
  for (const c of candles) {
    if (c.high > 0) out.push(c.high);
    if (c.low > 0) out.push(c.low);
  }

  const tw = overlay.trailWindow;
  if (tw) {
    const lo = out.length ? Math.min(...out) : tw.activationPrice;
    const hi = out.length ? Math.max(...out) : tw.activationPrice;
    const mid = (lo + hi) / 2 || tw.activationPrice;
    const slack = Math.max(mid * 0.0025, (hi - lo) * 0.5);
    const near = (p: number) => p >= lo - slack && p <= hi + slack;
    if (tw.armed || near(tw.activationPrice) || near(tw.top) || near(tw.bottom)) {
      out.push(tw.top, tw.bottom, tw.activationPrice);
    }
  }
  return out;
}

// ── Position Executor Overlay ──

function computePositionOverlay(
  executor: ExecutorInfo,
  candles: OverlayCandle[] = [],
): ExecutorOverlay {
  const customInfo = executor.custom_info || {};
  const side = normSide(String(customInfo.side || executor.side));
  const config = executor.config || {};
  const barriers = readBarrierPercents(config);
  const entry =
    Number(customInfo.current_position_average_price) ||
    executor.entry_price ||
    0;
  const closePrice =
    Number(customInfo.close_price) ||
    executor.current_price ||
    0;
  const lines: PriceLine[] = [];
  const markers: ChartMarker[] = [];

  // Entry price line (shown only for single-executor view)
  if (entry > 0) {
    lines.push({
      price: entry,
      label: "Entry",
      color: "#ffffff",
      style: "solid",
      lineWidth: 2,
    });
  }

  // Stop Loss
  const slPct = barriers.stopLoss;
  if (entry > 0 && slPct > 0 && slPct !== -1) {
    const slPrice = side === "buy" ? entry * (1 - slPct) : entry * (1 + slPct);
    lines.push({
      price: slPrice,
      label: `SL (${(slPct * 100).toFixed(1)}%)`,
      color: getThemeColors().red,
      style: "dashed",
    });
  }

  // Take Profit
  const tpPct = barriers.takeProfit;
  if (entry > 0 && tpPct > 0 && tpPct !== -1) {
    const tpPrice = side === "buy" ? entry * (1 + tpPct) : entry * (1 - tpPct);
    lines.push({
      price: tpPrice,
      label: `TP (${(tpPct * 100).toFixed(1)}%)`,
      color: getThemeColors().green,
      style: "dashed",
    });
  }

  // Trailing stop activation
  const tsActivation = barriers.trailingActivation;
  if (entry > 0 && tsActivation > 0) {
    const activationPrice =
      side === "buy" ? entry * (1 + tsActivation) : entry * (1 - tsActivation);
    lines.push({
      price: activationPrice,
      label: `TS Activation (${(tsActivation * 100).toFixed(2)}%)`,
      color: "#f59e0b",
      style: "dotted",
    });
  }

  // Break-even
  const breakEven = Number(customInfo.break_even_price ?? customInfo.breakeven_price);
  if (breakEven > 0) {
    lines.push({
      price: breakEven,
      label: "Break-even",
      color: "#eab308",
      style: "dotted",
    });
  }

  // Live mark (not an exit) — keep off the green/red barrier palette
  if (closePrice > 0 && closePrice !== entry) {
    const active = isActiveStatus(executor.status);
    const pnlPositive = side === "buy" ? closePrice > entry : closePrice < entry;
    lines.push({
      price: closePrice,
      label: active ? "Current" : "Close",
      color: active ? "#94a3b8" : pnlHexColor(pnlPositive ? 1 : -1),
      style: "dashed",
      axisLabelVisible: !active,
    });
  }

  // Segment: entry → exit
  let segment: ExecutorSegment | undefined;
  if (entry > 0 && executor.timestamp > 0) {
    const exitP = closePrice > 0 ? closePrice : entry;
    const exitT = executor.close_timestamp > 0 ? executor.close_timestamp : Math.floor(Date.now() / 1000);
    segment = {
      entryTime: executor.timestamp,
      entryPrice: entry,
      exitTime: exitT,
      exitPrice: exitP,
      color: pnlHexColor(executor.net_pnl_pct || executor.pnl),
    };
  }

  // Entry marker
  if (entry > 0 && executor.timestamp > 0) {
    markers.push({
      time: executor.timestamp,
      price: entry,
      position: side === "buy" ? "belowBar" : "aboveBar",
      shape: side === "buy" ? "arrowUp" : "arrowDown",
      color: sideColor(side),
      text: side === "buy" ? "BUY" : "SELL",
    });
  }

  // Close marker
  if (executor.close_timestamp > 0 && (entry > 0 || closePrice > 0)) {
    const markerPrice = closePrice > 0 ? closePrice : entry;
    markers.push({
      time: executor.close_timestamp,
      price: markerPrice,
      position: side === "buy" ? "aboveBar" : "belowBar",
      shape: "circle",
      color: segment?.color ?? "#6b7280",
      text: closeTypeLabel(executor.close_type),
    });
  }

  const start = executor.timestamp > 0 ? executor.timestamp : Math.floor(Date.now() / 1000);
  const end = executor.close_timestamp > 0 ? executor.close_timestamp : Math.floor(Date.now() / 1000);
  const startSec = toSeconds(start);
  const endSec = toSeconds(end);

  const trailWindow = computeTrailWindow({
    side,
    entry,
    activationPct: barriers.trailingActivation,
    deltaPct: barriers.trailingDelta,
    netPnlPct: executor.net_pnl_pct,
    candles,
    startSec,
    endSec,
  });

  if (trailWindow) {
    lines.push({
      price: trailWindow.trailClosePrice,
      label: trailWindow.armed
        ? `Trail close (~${(barriers.trailingDelta * 100).toFixed(2)}%)`
        : `Trail delta (~${(barriers.trailingDelta * 100).toFixed(2)}%)`,
      color: "#f59e0b",
      style: "dashed",
      axisLabelVisible: false,
    });
  }

  return {
    executorId: executor.id,
    type: "position",
    side,
    status: executor.status,
    closeType: executor.close_type,
    pnl: executor.pnl,
    pnlPct: executor.net_pnl_pct,
    volume: executor.volume,
    fees: executor.cum_fees_quote,
    priceLines: lines,
    markers,
    segment,
    trailWindow: trailWindow ?? undefined,
    timeRange: { start, end },
    config: executor.config,
    entryPrice: entry,
    exitPrice: closePrice,
  };
}

// ── Grid Executor Overlay ──

function computeGridOverlay(executor: ExecutorInfo): ExecutorOverlay {
  const side = normSide(executor.side);
  const config = executor.config || {};

  const startPrice = Number(config.start_price);
  const endPrice = Number(config.end_price);
  const limitPrice = Number(config.limit_price);

  const start = executor.timestamp > 0 ? executor.timestamp : Math.floor(Date.now() / 1000);
  const end = executor.close_timestamp > 0 ? executor.close_timestamp : Math.floor(Date.now() / 1000);

  // Grid box: rectangle from start_price to end_price over the executor lifetime
  let gridBox: GridBox | undefined;
  if (startPrice > 0 && endPrice > 0 && start > 0) {
    const profitable = executor.pnl >= 0;
    gridBox = {
      startTime: start,
      endTime: end,
      startPrice,
      endPrice,
      limitPrice: limitPrice > 0 ? limitPrice : undefined,
      color: pnlHexColor(profitable ? 1 : -1),
    };
  }

  return {
    executorId: executor.id,
    type: "grid",
    side,
    status: executor.status,
    closeType: executor.close_type,
    pnl: executor.pnl,
    pnlPct: executor.net_pnl_pct,
    volume: executor.volume,
    fees: executor.cum_fees_quote,
    priceLines: [],
    markers: [],
    gridBox,
    timeRange: { start, end },
    config: executor.config,
    entryPrice: startPrice,
    exitPrice: endPrice,
  };
}

// ── Order Executor Overlay ──

function computeOrderOverlay(executor: ExecutorInfo): ExecutorOverlay {
  const customInfo = executor.custom_info || {};
  const config = executor.config || {};
  const side = normSide(String(customInfo.side || executor.side || config.side));
  const lines: PriceLine[] = [];
  const markers: ChartMarker[] = [];

  const isChaser = String(config.execution_strategy ?? "").toUpperCase() === "LIMIT_CHASER";

  const orderPrice =
    (executor.entry_price > 0 ? executor.entry_price : 0) ||
    (Number(config.price) > 0 ? Number(config.price) : 0) ||
    (executor.current_price > 0 ? executor.current_price : 0) ||
    0;
  const closePrice =
    Number(customInfo.close_price) ||
    executor.current_price ||
    0;

  // Build descriptive label: "BUY 0.5" or "SELL 1.2 chasing"
  const amount = Number(config.amount);
  const sideLabel = side.toUpperCase();
  const amountStr = amount > 0 ? ` ${amount}` : "";
  const chaserSuffix = isChaser ? " chasing" : "";
  const descriptiveLabel = `${sideLabel}${amountStr}${chaserSuffix}`;

  const active = isActiveStatus(executor.status);
  const start = executor.timestamp > 0 ? executor.timestamp : Math.floor(Date.now() / 1000);
  const end = executor.close_timestamp > 0 ? executor.close_timestamp : Math.floor(Date.now() / 1000);

  let segment: ExecutorSegment | undefined;

  if (active && orderPrice > 0) {
    // Active/running: horizontal line at order price
    segment = {
      entryTime: start,
      entryPrice: orderPrice,
      exitTime: Math.floor(Date.now() / 1000),
      exitPrice: orderPrice,
      color: sideColor(side),
    };

    if (orderPrice > 0) {
      lines.push({
        price: orderPrice,
        label: descriptiveLabel,
        color: sideColor(side),
        style: isChaser ? "dotted" : "solid",
        lineWidth: 2,
      });
    }
  } else if (!active && orderPrice > 0) {
    // Finished: triangle marker at execution point
    const fillPrice = closePrice > 0 ? closePrice : orderPrice;

    // Entry marker
    markers.push({
      time: start,
      price: orderPrice,
      position: side === "buy" ? "belowBar" : "aboveBar",
      shape: side === "buy" ? "arrowUp" : "arrowDown",
      color: sideColor(side),
      text: side === "buy" ? "BUY" : "SELL",
    });

    // Close marker (triangle)
    if (executor.close_timestamp > 0) {
      markers.push({
        time: executor.close_timestamp,
        price: fillPrice,
        position: side === "buy" ? "aboveBar" : "belowBar",
        shape: side === "buy" ? "arrowDown" : "arrowUp",
        color: pnlHexColor(executor.pnl),
        text: closeTypeLabel(executor.close_type),
      });
    }

    // Short segment from entry to close
    if (executor.close_timestamp > 0) {
      segment = {
        entryTime: start,
        entryPrice: orderPrice,
        exitTime: executor.close_timestamp,
        exitPrice: fillPrice,
        color: pnlHexColor(executor.pnl),
      };
    }
  }

  return {
    executorId: executor.id,
    type: "order",
    side,
    status: executor.status,
    closeType: executor.close_type,
    pnl: executor.pnl,
    pnlPct: executor.net_pnl_pct,
    volume: executor.volume,
    fees: executor.cum_fees_quote,
    priceLines: lines,
    markers,
    segment,
    timeRange: { start, end },
    config: executor.config,
    entryPrice: orderPrice,
    exitPrice: closePrice,
  };
}

// ── Generic Executor Overlay (fallback) ──

function computeGenericOverlay(executor: ExecutorInfo): ExecutorOverlay {
  const customInfo = executor.custom_info || {};
  const side = normSide(String(customInfo.side || executor.side));
  const lines: PriceLine[] = [];
  const markers: ChartMarker[] = [];
  const entryPrice =
    executor.entry_price ||
    Number(customInfo.current_position_average_price) ||
    0;
  const closePrice =
    executor.current_price ||
    Number(customInfo.close_price) ||
    0;

  if (entryPrice > 0) {
    lines.push({ price: entryPrice, label: "Entry", color: "#ffffff", style: "solid", lineWidth: 2 });
  }
  if (closePrice > 0 && closePrice !== entryPrice) {
    const pnlPositive = side === "buy" ? closePrice > entryPrice : closePrice < entryPrice;
    lines.push({ price: closePrice, label: "Close", color: pnlHexColor(pnlPositive ? 1 : -1), style: "dashed" });
  }

  // Segment
  let segment: ExecutorSegment | undefined;
  if (entryPrice > 0 && executor.timestamp > 0) {
    const exitP = closePrice > 0 ? closePrice : entryPrice;
    const exitT = executor.close_timestamp > 0 ? executor.close_timestamp : Math.floor(Date.now() / 1000);
    segment = {
      entryTime: executor.timestamp,
      entryPrice: entryPrice,
      exitTime: exitT,
      exitPrice: exitP,
      color: pnlHexColor(executor.pnl),
    };
  }

  if (entryPrice > 0 && executor.timestamp > 0) {
    markers.push({
      time: executor.timestamp,
      price: entryPrice,
      position: side === "buy" ? "belowBar" : "aboveBar",
      shape: side === "buy" ? "arrowUp" : "arrowDown",
      color: sideColor(side),
      text: side.toUpperCase(),
    });
  }

  if (executor.close_timestamp > 0 && (entryPrice > 0 || closePrice > 0)) {
    markers.push({
      time: executor.close_timestamp,
      price: closePrice > 0 ? closePrice : entryPrice,
      position: side === "buy" ? "aboveBar" : "belowBar",
      shape: "circle",
      color: segment?.color ?? "#6b7280",
      text: closeTypeLabel(executor.close_type),
    });
  }

  const start = executor.timestamp > 0 ? executor.timestamp : Math.floor(Date.now() / 1000);
  const end = executor.close_timestamp > 0 ? executor.close_timestamp : Math.floor(Date.now() / 1000);

  return {
    executorId: executor.id,
    type: executor.type?.toLowerCase() || "unknown",
    side,
    status: executor.status,
    closeType: executor.close_type,
    pnl: executor.pnl,
    pnlPct: executor.net_pnl_pct,
    volume: executor.volume,
    fees: executor.cum_fees_quote,
    priceLines: lines,
    markers,
    segment,
    timeRange: { start, end },
    config: executor.config,
    entryPrice: entryPrice,
    exitPrice: closePrice,
  };
}

// ── Public API ──

export function computeExecutorOverlay(
  executor: ExecutorInfo,
  candles: OverlayCandle[] = [],
): ExecutorOverlay {
  switch (executor.type?.toLowerCase()) {
    case "position":
      return computePositionOverlay(executor, candles);
    case "grid":
      return computeGridOverlay(executor);
    case "order":
      return computeOrderOverlay(executor);
    default:
      return computeGenericOverlay(executor);
  }
}

/** PnL-based color: green for profit, red for loss */
export function getExecutorColor(_index: number, pnl?: number): string {
  return pnlHexColor(pnl ?? 0);
}

export function computeMultiOverlays(
  executors: ExecutorInfo[],
  candles: OverlayCandle[] = [],
): ExecutorOverlay[] {
  return executors.map((ex) => computeExecutorOverlay(ex, candles));
}

function toSeconds(ts: number): number {
  return ts > 1e12 ? Math.floor(ts / 1000) : ts;
}

export function getOverlayTimeRange(overlays: ExecutorOverlay[]): { start: number; end: number } {
  if (overlays.length === 0) {
    const now = Math.floor(Date.now() / 1000);
    return { start: now - 3600, end: now };
  }
  let start = Infinity;
  let end = -Infinity;
  for (const o of overlays) {
    const s = toSeconds(o.timeRange.start);
    const e = toSeconds(o.timeRange.end);
    if (s < start) start = s;
    if (e > end) end = e;
  }
  return { start, end };
}
