import type { StrategyFormState } from "@/components/webhooks/StrategyForm";

export type FormDiff = { field: string; from: string; to: string };

function fmt(v: unknown): string {
  if (typeof v === "boolean") return v ? "on" : "off";
  if (v == null || v === "") return "—";
  return String(v);
}

const FIELDS: { key: keyof StrategyFormState; label: string; format?: (v: unknown) => string }[] = [
  { key: "name", label: "Name" },
  { key: "server", label: "Server" },
  { key: "connector_name", label: "Connector" },
  { key: "trading_pair", label: "Trading pair" },
  { key: "margin_quote", label: "Margin (USD)", format: (v) => `$${v}` },
  { key: "leverage", label: "Leverage", format: (v) => `${v}x` },
  { key: "take_profit_pct", label: "Take profit %", format: (v) => `${v}%` },
  { key: "stop_loss_pct", label: "Stop loss %", format: (v) => `${v}%` },
  { key: "trailing_activation_pct", label: "Trail activation %", format: (v) => `${v}%` },
  { key: "trailing_delta_pct", label: "Trail delta %", format: (v) => `${v}%` },
  { key: "time_limit_sec", label: "Time limit (sec)" },
  { key: "on_opposite_signal", label: "On opposite signal" },
  { key: "flip_mode", label: "Flip mode" },
  { key: "max_open_positions", label: "Max open positions" },
  { key: "chart_interval", label: "Chart interval" },
  { key: "cooldown_sec", label: "Cooldown (sec)" },
  { key: "enabled", label: "Enabled" },
  { key: "dry_run", label: "Dry run" },
  { key: "order_book", label: "Order book context" },
  { key: "funding", label: "Funding context" },
];

export function diffStrategyForm(
  baseline: StrategyFormState,
  current: StrategyFormState,
): FormDiff[] {
  const diffs: FormDiff[] = [];
  for (const { key, label, format } of FIELDS) {
    const a = baseline[key];
    const b = current[key];
    if (a === b) continue;
    const show = format ?? fmt;
    diffs.push({ field: label, from: show(a), to: show(b) });
  }
  return diffs;
}

export function isFormDirty(baseline: StrategyFormState, current: StrategyFormState): boolean {
  return diffStrategyForm(baseline, current).length > 0;
}
