import { useQuery } from "@tanstack/react-query";

import { api, type WebhookStrategyCreate, type WebhookStrategyInfo } from "@/lib/api";
import {
  barSeconds,
  candleKey,
  CHART_INTERVALS,
  type ChartInterval,
} from "@/lib/chart-interval";

type Opposite = "close_and_flip" | "block" | "ignore";
type FlipMode = "sequential" | "hl_native";

export type StrategyFormState = {
  strategy_id: string;
  name: string;
  server: string;
  connector_name: string;
  trading_pair: string;
  leverage: number;
  /** Collateral / margin in quote USD (position = margin × leverage). */
  margin_quote: number;
  /** UI percents */
  take_profit_pct: number;
  stop_loss_pct: number;
  trailing_activation_pct: number;
  trailing_delta_pct: number;
  time_limit_sec: number;
  on_opposite_signal: Opposite;
  flip_mode: FlipMode;
  max_open_positions: number;
  cooldown_sec: number;
  chart_interval: ChartInterval | string;
  enabled: boolean;
  dry_run: boolean;
  order_book: boolean;
  funding: boolean;
};

export function emptyForm(server: string): StrategyFormState {
  // Defaults are margin-ROI percents (same scale as live webhook YAMLs).
  // Hummingbot receives price% = ui% / leverage at executor create.
  return {
    strategy_id: "",
    name: "",
    server,
    connector_name: "hyperliquid_perpetual",
    trading_pair: "BTC-USD",
    leverage: 20,
    margin_quote: 1,
    take_profit_pct: 20,
    stop_loss_pct: 40,
    trailing_activation_pct: 10,
    trailing_delta_pct: 2.5,
    time_limit_sec: 0,
    on_opposite_signal: "close_and_flip",
    flip_mode: "sequential",
    max_open_positions: 1,
    cooldown_sec: 900,
    chart_interval: "15",
    enabled: true,
    dry_run: true,
    order_book: true,
    funding: true,
  };
}

/** Live helper: margin-ROI UI % → approx $ PnL and HB price%. */
export function barrierPreview(
  uiPct: number,
  marginQuote: number,
  leverage: number,
): { dollars: number; pricePct: number } {
  const lev = Math.max(leverage, 1);
  const frac = Math.max(uiPct, 0) / 100;
  return {
    dollars: Math.max(marginQuote, 0) * frac,
    pricePct: (Math.max(uiPct, 0) / lev),
  };
}

export function formFromStrategy(s: WebhookStrategyInfo): StrategyFormState {
  return {
    strategy_id: s.strategy_id,
    name: s.name,
    server: s.server,
    connector_name: s.connector_name,
    trading_pair: s.trading_pair,
    leverage: s.leverage,
    margin_quote: s.margin_quote ?? (s.notional_quote && s.leverage ? s.notional_quote / s.leverage : 10),
    take_profit_pct: s.take_profit * 100,
    stop_loss_pct: s.stop_loss * 100,
    trailing_activation_pct: s.trailing_stop.activation_price * 100,
    trailing_delta_pct: s.trailing_stop.trailing_delta * 100,
    time_limit_sec: s.time_limit_sec ?? 0,
    on_opposite_signal: s.on_opposite_signal,
    flip_mode: s.flip_mode === "hl_native" ? "hl_native" : "sequential",
    max_open_positions: s.max_open_positions,
    cooldown_sec: Number.isFinite(s.cooldown_sec) ? s.cooldown_sec : 0,
    chart_interval: s.chart_interval || "15",
    enabled: s.enabled,
    dry_run: s.dry_run,
    order_book: s.context?.order_book ?? true,
    funding: s.context?.funding ?? true,
  };
}

export function formToPayload(form: StrategyFormState): WebhookStrategyCreate {
  return {
    strategy_id: form.strategy_id.trim(),
    name: form.name.trim() || form.strategy_id.trim(),
    server: form.server,
    connector_name: form.connector_name,
    trading_pair: form.trading_pair,
    leverage: form.leverage,
    margin_quote: form.margin_quote,
    take_profit: form.take_profit_pct / 100,
    stop_loss: form.stop_loss_pct / 100,
    trailing_stop: {
      activation_price: form.trailing_activation_pct / 100,
      trailing_delta: form.trailing_delta_pct / 100,
    },
    time_limit_sec: form.time_limit_sec > 0 ? form.time_limit_sec : null,
    on_opposite_signal: form.on_opposite_signal,
    flip_mode: form.flip_mode,
    max_open_positions: form.max_open_positions,
    cooldown_sec: Number.isFinite(form.cooldown_sec) ? form.cooldown_sec : 0,
    chart_interval: form.chart_interval,
    enabled: form.enabled,
    dry_run: form.dry_run,
    context: {
      heikin_ashi: true,
      target_trend: true,
      candles_raw: Array.from(
        new Set(
          ["1m", "5m", "15m", candleKey(form.chart_interval)].filter(Boolean),
        ),
      ),
      order_book: form.order_book,
      funding: form.funding,
    },
  };
}

/** Keep an explicit cooldown (including 0) when the chart interval changes. */
export function cooldownAfterIntervalChange(
  currentCooldown: number,
  prevInterval: string,
  nextInterval: string,
): number {
  const prevBar = barSeconds(prevInterval);
  const nextBar = barSeconds(nextInterval);
  if (currentCooldown !== prevBar) {
    return currentCooldown;
  }
  return nextBar || currentCooldown;
}

export function validateForm(form: StrategyFormState): string[] {
  const errors: string[] = [];
  if (!/^[a-zA-Z0-9_-]+$/.test(form.strategy_id.trim())) {
    errors.push("Strategy ID must be alphanumeric (underscores/hyphens ok)");
  }
  if (!form.server) errors.push("Server is required");
  if (!form.trading_pair) errors.push("Trading pair is required");
  if (form.leverage < 1) errors.push("Leverage must be >= 1");
  if (form.margin_quote <= 0) errors.push("Margin must be > 0");
  if (form.take_profit_pct <= 0 || form.stop_loss_pct <= 0) {
    errors.push("Take profit and stop loss must be > 0");
  }
  if (form.trailing_activation_pct <= 0 || form.trailing_delta_pct <= 0) {
    errors.push("Trailing stop activation and delta are required (> 0)");
  }
  return errors;
}

function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <label className="block space-y-1">
      <span className="text-xs text-[var(--color-text-muted)]">{label}</span>
      {children}
    </label>
  );
}

const inputClass =
  "w-full rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-1.5 text-sm text-[var(--color-text)] focus:border-[var(--color-primary)] focus:outline-none";

function fmtUsd(n: number): string {
  return n.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

function BarrierPreviewBlock({ form }: { form: StrategyFormState }) {
  const tp = barrierPreview(form.take_profit_pct, form.margin_quote, form.leverage);
  const sl = barrierPreview(form.stop_loss_pct, form.margin_quote, form.leverage);
  const act = barrierPreview(form.trailing_activation_pct, form.margin_quote, form.leverage);
  const delta = barrierPreview(form.trailing_delta_pct, form.margin_quote, form.leverage);
  return (
    <p className="rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-[10px] leading-relaxed text-[var(--color-text-muted)]">
      Margin ROI → Hummingbot price% (÷ leverage {Math.max(form.leverage, 1)}×):
      <br />
      TP {form.take_profit_pct}% of ${fmtUsd(form.margin_quote)} ≈ ${fmtUsd(tp.dollars)} ≈{" "}
      {tp.pricePct.toFixed(3)}% price · SL {form.stop_loss_pct}% ≈ ${fmtUsd(sl.dollars)} ≈{" "}
      {sl.pricePct.toFixed(3)}% price
      <br />
      Trail arm {form.trailing_activation_pct}% ≈ ${fmtUsd(act.dollars)} ≈ {act.pricePct.toFixed(3)}%
      price · delta {form.trailing_delta_pct}% ≈ ${fmtUsd(delta.dollars)} ≈{" "}
      {delta.pricePct.toFixed(3)}% price
    </p>
  );
}

export function StrategyForm({
  form,
  setForm,
  isEdit,
  showLifecycleToggles = true,
}: {
  form: StrategyFormState;
  setForm: (f: StrategyFormState) => void;
  isEdit: boolean;
  /** When false, Enable/Dry-run are managed by the page header. */
  showLifecycleToggles?: boolean;
}) {
  const { data: servers = [] } = useQuery({
    queryKey: ["servers"],
    queryFn: api.getServers,
  });

  const set = <K extends keyof StrategyFormState>(key: K, value: StrategyFormState[K]) =>
    setForm({ ...form, [key]: value });

  const setChartInterval = (next: string) => {
    setForm({
      ...form,
      chart_interval: next,
      cooldown_sec: cooldownAfterIntervalChange(form.cooldown_sec, form.chart_interval, next),
    });
  };

  return (
    <div className="space-y-5">
      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Identity
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Strategy ID">
            <input
              className={inputClass}
              value={form.strategy_id}
              disabled={isEdit}
              onChange={(e) => set("strategy_id", e.target.value)}
              placeholder="tv_btc_15m"
            />
          </Field>
          <Field label="Display name">
            <input
              className={inputClass}
              value={form.name}
              onChange={(e) => set("name", e.target.value)}
              placeholder="BTC 15m TV"
            />
          </Field>
        </div>
        {showLifecycleToggles && (
          <div className="flex flex-wrap gap-4 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(e) => set("enabled", e.target.checked)}
              />
              Enabled
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={form.dry_run}
                onChange={(e) => set("dry_run", e.target.checked)}
              />
              Dry run (log only, no live entry)
            </label>
          </div>
        )}
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Market
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Server">
            <select
              className={inputClass}
              value={form.server}
              onChange={(e) => set("server", e.target.value)}
            >
              {servers.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Connector">
            <input
              className={inputClass}
              value={form.connector_name}
              onChange={(e) => set("connector_name", e.target.value)}
            />
          </Field>
          <Field label="Trading pair">
            <input
              className={inputClass}
              value={form.trading_pair}
              onChange={(e) => set("trading_pair", e.target.value)}
            />
          </Field>
        </div>
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Sizing & risk
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Margin (USD)">
            <input
              type="number"
              step="0.01"
              min={0}
              className={inputClass}
              value={form.margin_quote}
              onChange={(e) => set("margin_quote", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Leverage">
            <input
              type="number"
              min={1}
              className={inputClass}
              value={form.leverage}
              onChange={(e) => set("leverage", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Max same-side executors (pyramiding)">
            <input
              type="number"
              min={1}
              className={inputClass}
              value={form.max_open_positions}
              onChange={(e) => set("max_open_positions", Number(e.target.value) || 1)}
            />
          </Field>
          <Field label="Chart interval">
            <select
              className={inputClass}
              value={form.chart_interval}
              onChange={(e) => setChartInterval(e.target.value)}
            >
              {CHART_INTERVALS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Cooldown (sec)">
            <input
              type="number"
              className={inputClass}
              value={form.cooldown_sec}
              min={0}
              onChange={(e) => {
                const n = Number(e.target.value);
                set("cooldown_sec", Number.isFinite(n) ? Math.max(0, n) : 0);
              }}
            />
          </Field>
          <Field label="On opposite signal">
            <select
              className={inputClass}
              value={form.on_opposite_signal}
              onChange={(e) => set("on_opposite_signal", e.target.value as Opposite)}
            >
              <option value="close_and_flip">Close and flip</option>
              <option value="block">Block new signal</option>
              <option value="ignore">Ignore</option>
            </select>
          </Field>
          <Field label="Flip mode (HL one-way)">
            <select
              className={inputClass}
              value={form.flip_mode}
              onChange={(e) => set("flip_mode", e.target.value as FlipMode)}
              disabled={form.on_opposite_signal !== "close_and_flip"}
            >
              <option value="sequential">Sequential (wait HL flat) — default</option>
              <option value="hl_native">HL-native (OPEN is reverse)</option>
            </select>
          </Field>
        </div>
        <p className="rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2 text-xs text-[var(--color-text-muted)]">
          Position notional ≈{" "}
          <span className="font-medium text-[var(--color-text)] tabular-nums">
            $
            {(Math.max(form.margin_quote, 0) * Math.max(form.leverage, 0)).toLocaleString(
              undefined,
              { maximumFractionDigits: 2 },
            )}
          </span>{" "}
          (margin × leverage). Hyperliquid BTC typically requires ≥ $10 notional.
        </p>
        <p className="text-[10px] text-[var(--color-text-muted)]">
          Max same-side: <span className="text-[var(--color-text)]">1</span> = ignore further
          same-side alerts (no pyramid); <span className="text-[var(--color-text)]">2+</span> =
          allow adds up to N.
        </p>
        <p className="text-[10px] text-[var(--color-text-muted)]">
          Default cooldown = one bar of the chart interval; it also applies to flips (not only
          flat re-entry). Set 0 for no cooldown. Changing the interval only resets cooldown
          when it still matches the previous bar.
        </p>
        <p className="text-[10px] text-[var(--color-text-muted)]">
          Hyperliquid is one-way (one net per pair). Default{" "}
          <span className="text-[var(--color-text)]">HL-native</span> stops the old manager
          without closing and lets the new OPEN flatten/reverse — faster; a failed create can
          leave unmanaged HL exposure.{" "}
          <span className="text-[var(--color-text)]">Sequential</span> closes first, waits
          until HL is flat, then opens the new side.
        </p>
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Exit strategy
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Stop loss (% of margin)">
            <input
              type="number"
              step="0.01"
              className={inputClass}
              value={form.stop_loss_pct}
              onChange={(e) => set("stop_loss_pct", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Take profit (% of margin)">
            <input
              type="number"
              step="0.01"
              className={inputClass}
              value={form.take_profit_pct}
              onChange={(e) => set("take_profit_pct", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Time limit (sec, 0 = off)">
            <input
              type="number"
              className={inputClass}
              value={form.time_limit_sec}
              onChange={(e) => set("time_limit_sec", Number(e.target.value) || 0)}
            />
          </Field>
        </div>
        <BarrierPreviewBlock form={form} />
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Trailing stop (required)
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Activation (% of margin)">
            <input
              type="number"
              step="0.01"
              className={inputClass}
              value={form.trailing_activation_pct}
              onChange={(e) => set("trailing_activation_pct", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Trailing delta (% of margin)">
            <input
              type="number"
              step="0.01"
              className={inputClass}
              value={form.trailing_delta_pct}
              onChange={(e) => set("trailing_delta_pct", Number(e.target.value) || 0)}
            />
          </Field>
        </div>
        <p className="text-[10px] text-[var(--color-text-muted)]">
          Percents are margin ROI. Trailing arms after that ROI is reached, then trails by delta
          (converted to price% for Hummingbot as ui% ÷ leverage).
        </p>
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Context logging
        </h3>
        <p className="text-xs text-[var(--color-text-muted)]">
          Heikin Ashi candles and Target Trend (raw + HA) are always captured on entry/exit.
        </p>
        <div className="flex flex-wrap gap-4 text-sm">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={form.order_book}
              onChange={(e) => set("order_book", e.target.checked)}
            />
            Order book
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={form.funding}
              onChange={(e) => set("funding", e.target.checked)}
            />
            Funding
          </label>
        </div>
      </section>
    </div>
  );
}
