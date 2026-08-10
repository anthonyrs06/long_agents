export type StrategyRuntimeStatus = "live" | "armed" | "dry_run" | "off";

export type StrategyStatusInput = {
  enabled: boolean;
  dry_run: boolean;
  open_executor_count?: number | null;
};

/** Derive display status. LIVE wins if any open executor (truth over flags). */
export function strategyStatus(s: StrategyStatusInput): StrategyRuntimeStatus {
  if ((s.open_executor_count ?? 0) > 0) return "live";
  if (!s.enabled) return "off";
  if (s.dry_run) return "dry_run";
  return "armed";
}

export const STATUS_STYLES: Record<
  StrategyRuntimeStatus,
  { label: string; dot: string; bg: string }
> = {
  live: {
    label: "LIVE",
    dot: "bg-emerald-400 shadow-[0_0_6px_theme(colors.emerald.400)]",
    bg: "border-emerald-500/30 bg-emerald-500/5",
  },
  armed: {
    label: "ARMED",
    dot: "bg-sky-400",
    bg: "border-sky-500/30 bg-sky-500/5",
  },
  dry_run: {
    label: "DRY RUN",
    dot: "bg-[var(--color-primary)]",
    bg: "border-[var(--color-primary)]/30 bg-[var(--color-primary)]/5",
  },
  off: {
    label: "OFF",
    dot: "bg-[var(--color-text-muted)]/40",
    bg: "border-[var(--color-border)] bg-[var(--color-surface)]",
  },
};

export function relativeTime(iso: string | null | undefined, nowMs = Date.now()): string {
  if (!iso) return "no alerts yet";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "no alerts yet";
  const sec = Math.max(0, Math.floor((nowMs - t) / 1000));
  if (sec < 60) return `${sec}s ago`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.floor(min / 60);
  if (hr < 48) return `${hr}h ago`;
  const days = Math.floor(hr / 24);
  return `${days}d ago`;
}
