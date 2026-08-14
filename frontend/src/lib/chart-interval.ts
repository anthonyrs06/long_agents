/** TradingView chart-interval tokens used by webhook strategies. */

export const CHART_INTERVALS = [
  { value: "1", label: "1m" },
  { value: "3", label: "3m" },
  { value: "5", label: "5m" },
  { value: "15", label: "15m" },
  { value: "30", label: "30m" },
  { value: "45", label: "45m" },
  { value: "60", label: "1h" },
  { value: "120", label: "2h" },
  { value: "180", label: "3h" },
  { value: "240", label: "4h" },
  { value: "D", label: "D" },
  { value: "W", label: "W" },
] as const;

export type ChartInterval = (typeof CHART_INTERVALS)[number]["value"];

const BAR_SECONDS: Record<string, number> = {
  "1": 60,
  "3": 180,
  "5": 300,
  "15": 900,
  "30": 1800,
  "45": 2700,
  "60": 3600,
  "120": 7200,
  "180": 10800,
  "240": 14400,
  D: 86400,
  W: 604800,
};

const DISPLAY: Record<string, string> = Object.fromEntries(
  CHART_INTERVALS.map((x) => [x.value, x.label]),
);

export function barSeconds(interval: string): number {
  return BAR_SECONDS[interval] ?? 0;
}

export function chartIntervalLabel(interval: string | null | undefined): string {
  if (!interval) return "";
  return DISPLAY[interval] ?? interval;
}

export function candleKey(interval: string): string {
  if (interval === "60") return "1h";
  if (interval === "120") return "2h";
  if (interval === "180") return "3h";
  if (interval === "240") return "4h";
  if (interval === "D") return "1d";
  if (interval === "W") return "1w";
  if (!interval) return "";
  return `${interval}m`;
}

export function sampleAlertJson(tradingPair: string, chartInterval: string): string {
  return JSON.stringify(
    {
      action: "buy",
      symbol: tradingPair.replace("-", ""),
      price: "{{close}}",
      alert_id: "{{timenow}}",
      interval: chartInterval || "15",
    },
    null,
    2,
  );
}
