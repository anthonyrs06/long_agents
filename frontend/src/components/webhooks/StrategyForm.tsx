import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Copy, Check } from "lucide-react";

import { api, type WebhookStrategyCreate, type WebhookStrategyInfo } from "@/lib/api";

type Opposite = "close_and_flip" | "block" | "ignore";

export type StrategyFormState = {
  strategy_id: string;
  name: string;
  server: string;
  connector_name: string;
  trading_pair: string;
  leverage: number;
  notional_quote: number;
  /** UI percents */
  take_profit_pct: number;
  stop_loss_pct: number;
  trailing_activation_pct: number;
  trailing_delta_pct: number;
  time_limit_sec: number;
  on_opposite_signal: Opposite;
  max_open_positions: number;
  cooldown_sec: number;
  enabled: boolean;
  dry_run: boolean;
  order_book: boolean;
  funding: boolean;
};

export function emptyForm(server: string): StrategyFormState {
  return {
    strategy_id: "",
    name: "",
    server,
    connector_name: "hyperliquid_perpetual",
    trading_pair: "BTC-USD",
    leverage: 10,
    notional_quote: 100,
    take_profit_pct: 2,
    stop_loss_pct: 1,
    trailing_activation_pct: 1.5,
    trailing_delta_pct: 0.5,
    time_limit_sec: 0,
    on_opposite_signal: "close_and_flip",
    max_open_positions: 1,
    cooldown_sec: 300,
    enabled: true,
    dry_run: true,
    order_book: true,
    funding: true,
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
    notional_quote: s.notional_quote,
    take_profit_pct: s.take_profit * 100,
    stop_loss_pct: s.stop_loss * 100,
    trailing_activation_pct: s.trailing_stop.activation_price * 100,
    trailing_delta_pct: s.trailing_stop.trailing_delta * 100,
    time_limit_sec: s.time_limit_sec ?? 0,
    on_opposite_signal: s.on_opposite_signal,
    max_open_positions: s.max_open_positions,
    cooldown_sec: s.cooldown_sec,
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
    notional_quote: form.notional_quote,
    take_profit: form.take_profit_pct / 100,
    stop_loss: form.stop_loss_pct / 100,
    trailing_stop: {
      activation_price: form.trailing_activation_pct / 100,
      trailing_delta: form.trailing_delta_pct / 100,
    },
    time_limit_sec: form.time_limit_sec > 0 ? form.time_limit_sec : null,
    on_opposite_signal: form.on_opposite_signal,
    max_open_positions: form.max_open_positions,
    cooldown_sec: form.cooldown_sec,
    enabled: form.enabled,
    dry_run: form.dry_run,
    context: {
      heikin_ashi: true,
      target_trend: true,
      candles_raw: ["1m", "5m", "15m"],
      order_book: form.order_book,
      funding: form.funding,
    },
  };
}

export function validateForm(form: StrategyFormState): string[] {
  const errors: string[] = [];
  if (!/^[a-zA-Z0-9_-]+$/.test(form.strategy_id.trim())) {
    errors.push("Strategy ID must be alphanumeric (underscores/hyphens ok)");
  }
  if (!form.server) errors.push("Server is required");
  if (!form.trading_pair) errors.push("Trading pair is required");
  if (form.leverage < 1) errors.push("Leverage must be >= 1");
  if (form.notional_quote <= 0) errors.push("Notional must be > 0");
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

export function StrategyForm({
  form,
  setForm,
  isEdit,
  webhookUrl,
  sampleSecret,
}: {
  form: StrategyFormState;
  setForm: (f: StrategyFormState) => void;
  isEdit: boolean;
  webhookUrl?: string;
  sampleSecret?: string | null;
}) {
  const { data: servers = [] } = useQuery({
    queryKey: ["servers"],
    queryFn: api.getServers,
  });
  const [copied, setCopied] = useState<string | null>(null);

  const sampleJson = useMemo(
    () =>
      JSON.stringify(
        {
          action: "buy",
          symbol: form.trading_pair.replace("-", ""),
          price: "{{close}}",
          alert_id: "{{timenow}}",
          interval: "15",
        },
        null,
        2,
      ),
    [form.trading_pair],
  );

  const set = <K extends keyof StrategyFormState>(key: K, value: StrategyFormState[K]) =>
    setForm({ ...form, [key]: value });

  const copy = async (key: string, text: string) => {
    await navigator.clipboard.writeText(text);
    setCopied(key);
    setTimeout(() => setCopied(null), 1500);
  };

  const tvWebhookUrl =
    webhookUrl && sampleSecret
      ? `${webhookUrl}?secret=${encodeURIComponent(sampleSecret)}`
      : webhookUrl;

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
          <Field label="Leverage">
            <input
              type="number"
              className={inputClass}
              value={form.leverage}
              onChange={(e) => set("leverage", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Notional (quote)">
            <input
              type="number"
              className={inputClass}
              value={form.notional_quote}
              onChange={(e) => set("notional_quote", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Max open positions">
            <input
              type="number"
              className={inputClass}
              value={form.max_open_positions}
              onChange={(e) => set("max_open_positions", Number(e.target.value) || 1)}
            />
          </Field>
          <Field label="Cooldown (sec)">
            <input
              type="number"
              className={inputClass}
              value={form.cooldown_sec}
              onChange={(e) => set("cooldown_sec", Number(e.target.value) || 0)}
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
        </div>
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Exit strategy
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Stop loss (%)">
            <input
              type="number"
              step="0.01"
              className={inputClass}
              value={form.stop_loss_pct}
              onChange={(e) => set("stop_loss_pct", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Take profit (%)">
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
      </section>

      <section className="space-y-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Trailing stop (required)
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Activation (%)">
            <input
              type="number"
              step="0.01"
              className={inputClass}
              value={form.trailing_activation_pct}
              onChange={(e) => set("trailing_activation_pct", Number(e.target.value) || 0)}
            />
          </Field>
          <Field label="Trailing delta (%)">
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
          Trailing activates after price moves activation % in your favor, then trails by delta %.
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

      {(webhookUrl || sampleSecret || isEdit) && (
        <section className="space-y-2.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
            Webhook
          </h3>
          {tvWebhookUrl && (
            <div className="space-y-1">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs text-[var(--color-text-muted)]">
                  TradingView URL{sampleSecret ? " (includes secret)" : ""}
                </span>
                <button
                  type="button"
                  onClick={() => copy("url", tvWebhookUrl)}
                  className="flex items-center gap-1 text-xs text-[var(--color-primary)]"
                >
                  {copied === "url" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                  Copy
                </button>
              </div>
              <code className="block break-all rounded bg-[var(--color-bg)] px-2 py-1.5 text-[11px]">
                {tvWebhookUrl}
              </code>
            </div>
          )}
          <div className="space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-[var(--color-text-muted)]">Secret</span>
              {sampleSecret && (
                <button
                  type="button"
                  onClick={() => copy("secret", sampleSecret)}
                  className="flex items-center gap-1 text-xs text-[var(--color-primary)]"
                >
                  {copied === "secret" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                  Copy
                </button>
              )}
            </div>
            {sampleSecret ? (
              <code className="block break-all rounded bg-[var(--color-bg)] px-2 py-1.5 text-[11px]">
                {sampleSecret}
              </code>
            ) : (
              <p className="rounded bg-[var(--color-bg)] px-2 py-1.5 text-[11px] text-[var(--color-text-muted)]">
                Secret not stored for this strategy yet. Click <strong>Rotate secret</strong> once to
                generate and show it here (updates TradingView).
              </p>
            )}
          </div>
          <div className="space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-[var(--color-text-muted)]">TradingView alert message</span>
              <button
                type="button"
                onClick={() => copy("json", sampleJson)}
                className="flex items-center gap-1 text-xs text-[var(--color-primary)]"
              >
                {copied === "json" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                Copy
              </button>
            </div>
            <pre className="overflow-x-auto rounded bg-[var(--color-bg)] px-2 py-1.5 text-[11px]">
              {sampleJson}
            </pre>
          </div>
        </section>
      )}
    </div>
  );
}
