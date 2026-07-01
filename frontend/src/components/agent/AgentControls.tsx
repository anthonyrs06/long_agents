import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Clock,
  MessageSquareText,
  Pause,
  Play,
  Server,
  Square,
  X,
  Zap,
} from "lucide-react";
import { useRef, useState } from "react";

import { api } from "@/lib/api";

// ── Start Session Dialog ──

export function StartSessionDialog({
  open,
  onClose,
  slug,
  agentConfig,
  defaultContext,
}: {
  open: boolean;
  onClose: () => void;
  slug: string;
  agentConfig: Record<string, unknown>;
  defaultContext: string;
}) {
  const queryClient = useQueryClient();
  const riskDefaults = (agentConfig.risk_limits || {}) as Record<string, unknown>;
  // Margin-sized agents (perps): margin x leverage drives notional, prompt
  // [SIZING], and the default max-position risk limit.
  const usesMarginSizing = Number(agentConfig.margin_quote ?? 0) > 0;

  // Seed every field from agent.md's default_config so the dialog reflects the
  // agent's deliberate defaults; launch-time edits still override on submit.
  const seededMode: "dry_run" | "run_once" | "loop" =
    agentConfig.execution_mode === "dry_run" || agentConfig.execution_mode === "run_once"
      ? agentConfig.execution_mode
      : "loop";
  const [executionMode, setExecutionMode] = useState<"dry_run" | "run_once" | "loop">(seededMode);
  const [context, setContext] = useState(defaultContext);
  const [serverName, setServerName] = useState((agentConfig.server_name as string) || "");
  const [totalAmountQuote, setTotalAmountQuote] = useState(String(agentConfig.total_amount_quote ?? 100));
  const [marginQuote, setMarginQuote] = useState(String(agentConfig.margin_quote ?? 1000));
  const [leverage, setLeverage] = useState(String(agentConfig.leverage ?? 1));
  const [frequencySec, setFrequencySec] = useState(String(agentConfig.frequency_sec ?? 60));
  const [maxPositionSize, setMaxPositionSize] = useState(String(riskDefaults.max_position_size_quote ?? 500));
  const [maxOpenExecutors, setMaxOpenExecutors] = useState(String(riskDefaults.max_open_executors ?? 5));
  const [maxDrawdown, setMaxDrawdown] = useState(String(riskDefaults.max_drawdown_pct ?? -1));
  // Close only when the press STARTED on the backdrop — a drag that begins in
  // an input (e.g. selecting text) and releases over the backdrop must not
  // dismiss the dialog (browsers fire click on the common ancestor).
  const backdropMouseDown = useRef(false);

  const notional = (Number(marginQuote) || 0) * (Number(leverage) || 1);

  const { data: servers } = useQuery({
    queryKey: ["servers"],
    queryFn: () => api.getServers(),
    enabled: open,
  });

  const startMut = useMutation({
    mutationFn: () => {
      const riskLimits: Record<string, unknown> = {
        max_open_executors: Number(maxOpenExecutors) || 5,
        max_drawdown_pct: Number(maxDrawdown),
      };
      const config: Record<string, unknown> = {
        server_name: serverName,
        frequency_sec: Number(frequencySec) || 60,
        execution_mode: executionMode,
        risk_limits: riskLimits,
      };
      if (usesMarginSizing) {
        // Backend derives max_position_size_quote = margin x leverage
        config.margin_quote = Number(marginQuote) || 0;
        config.leverage = Number(leverage) || 1;
        config.total_amount_quote = Number(marginQuote) || 100;
      } else {
        config.total_amount_quote = Number(totalAmountQuote) || 100;
        riskLimits.max_position_size_quote = Number(maxPositionSize) || 500;
      }
      return api.startAgent(slug, config, context, executionMode === "loop");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["agent", slug] });
      onClose();
    },
  });

  if (!open) return null;

  const inputClass =
    "w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-sm text-[var(--color-text)] outline-none transition-colors focus:border-[var(--color-primary)]";
  const labelClass = "mb-1.5 flex items-center gap-1.5 text-xs font-medium uppercase tracking-wider text-[var(--color-text-muted)]";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm"
      onMouseDown={(e) => {
        backdropMouseDown.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (backdropMouseDown.current && e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-6 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-[var(--color-text)]">Start New Session</h2>
          <button onClick={onClose} className="text-[var(--color-text-muted)] hover:text-[var(--color-text)]">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-5">
          {/* Execution Mode */}
          <div>
            <label className={labelClass}>Execution Mode</label>
            <div className="flex gap-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-1">
              {([
                { value: "dry_run", label: "Dry Run", desc: "Simulate" },
                { value: "run_once", label: "Run Once", desc: "Single tick" },
                { value: "loop", label: "Loop", desc: "Continuous" },
              ] as const).map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => setExecutionMode(opt.value)}
                  className={`flex-1 rounded-md px-3 py-2 text-center text-xs font-medium transition-all ${
                    executionMode === opt.value
                      ? opt.value === "dry_run"
                        ? "bg-blue-500/15 text-blue-400"
                        : opt.value === "run_once"
                          ? "bg-amber-500/15 text-amber-400"
                          : "bg-emerald-500/15 text-emerald-400"
                      : "text-[var(--color-text-muted)] hover:bg-[var(--color-surface-hover)]"
                  }`}
                >
                  <div>{opt.label}</div>
                  <div className="mt-0.5 text-[10px] opacity-60">{opt.desc}</div>
                </button>
              ))}
            </div>
          </div>

          {/* Trading Context */}
          <div>
            <label className={labelClass}>
              <MessageSquareText className="h-3.5 w-3.5" />
              Trading Context
            </label>
            <p className="mb-2 text-xs text-[var(--color-text-muted)]">
              Describe what this session should focus on. This guides the agent's trading decisions.
            </p>
            <textarea
              value={context}
              onChange={(e) => setContext(e.target.value)}
              placeholder="e.g. Focus on SOL meme coins, ride momentum for 5-10% gains, tight stops at 3%..."
              rows={3}
              className={`${inputClass} resize-none`}
              autoFocus
            />
          </div>

          {/* Server row */}
          <div>
            <label className={labelClass}>
              <Server className="h-3.5 w-3.5" />
              Server
            </label>
            <select
              value={serverName}
              onChange={(e) => setServerName(e.target.value)}
              className={inputClass}
            >
              <option value="">Auto (current default)</option>
              {servers?.map((s) => (
                <option key={s.name} value={s.name} disabled={!s.online}>
                  {s.name} {s.online ? "" : "(offline)"}
                </option>
              ))}
            </select>
          </div>

          {/* Sizing row: margin x leverage for perp agents, flat budget otherwise */}
          {usesMarginSizing ? (
            <div>
              <div className={`grid gap-4 ${executionMode === "loop" ? "grid-cols-3" : "grid-cols-2"}`}>
                <div>
                  <label className={labelClass}>Margin ($)</label>
                  <input
                    type="number"
                    min={1}
                    step={100}
                    value={marginQuote}
                    onChange={(e) => setMarginQuote(e.target.value)}
                    className={inputClass}
                  />
                </div>
                <div>
                  <label className={labelClass}>Leverage (x)</label>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    value={leverage}
                    onChange={(e) => setLeverage(e.target.value)}
                    className={inputClass}
                  />
                </div>
                {executionMode === "loop" && (
                  <div>
                    <label className={labelClass}>
                      <Clock className="h-3.5 w-3.5" />
                      Frequency (sec)
                    </label>
                    <input
                      type="number"
                      min={10}
                      value={frequencySec}
                      onChange={(e) => setFrequencySec(e.target.value)}
                      className={inputClass}
                    />
                  </div>
                )}
              </div>
              <p className="mt-2 text-xs text-[var(--color-text-muted)]">
                Notional per trade:{" "}
                <span className="font-medium text-[var(--color-text)]">
                  ${notional.toLocaleString(undefined, { maximumFractionDigits: 0 })}
                </span>{" "}
                (margin × leverage) — also used as the max position risk limit.
              </p>
            </div>
          ) : (
            <div className={`grid gap-4 ${executionMode === "loop" ? "grid-cols-2" : "grid-cols-1"}`}>
              <div>
                <label className={labelClass}>
                  Budget (USDT)
                </label>
                <input
                  type="number"
                  min={1}
                  step={10}
                  value={totalAmountQuote}
                  onChange={(e) => setTotalAmountQuote(e.target.value)}
                  className={inputClass}
                />
              </div>
              {executionMode === "loop" && (
                <div>
                  <label className={labelClass}>
                    <Clock className="h-3.5 w-3.5" />
                    Frequency (sec)
                  </label>
                  <input
                    type="number"
                    min={10}
                    value={frequencySec}
                    onChange={(e) => setFrequencySec(e.target.value)}
                    className={inputClass}
                  />
                </div>
              )}
            </div>
          )}

          {/* Risk Limits */}
          <div>
            <label className={`${labelClass} mb-3`}>
              <Zap className="h-3.5 w-3.5" />
              Risk Limits
            </label>
            <div className={`grid gap-3 ${usesMarginSizing ? "grid-cols-2" : "grid-cols-3"}`}>
              {!usesMarginSizing && (
                <div>
                  <span className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Max Position ($)</span>
                  <input
                    type="number"
                    min={0}
                    value={maxPositionSize}
                    onChange={(e) => setMaxPositionSize(e.target.value)}
                    className={inputClass}
                  />
                </div>
              )}
              <div>
                <span className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Max Executors</span>
                <input
                  type="number"
                  min={1}
                  value={maxOpenExecutors}
                  onChange={(e) => setMaxOpenExecutors(e.target.value)}
                  className={inputClass}
                />
              </div>
              <div>
                <span className="mb-1 block text-[10px] text-[var(--color-text-muted)]">Max Drawdown %</span>
                <input
                  type="number"
                  value={maxDrawdown}
                  onChange={(e) => setMaxDrawdown(e.target.value)}
                  className={inputClass}
                />
              </div>
            </div>
          </div>
        </div>

        <div className="mt-6 flex justify-end gap-3">
          <button
            onClick={onClose}
            className="rounded-lg px-4 py-2 text-sm text-[var(--color-text-muted)] transition-colors hover:bg-[var(--color-surface-hover)] hover:text-[var(--color-text)]"
          >
            Cancel
          </button>
          <button
            onClick={() => startMut.mutate()}
            disabled={startMut.isPending}
            className={`flex items-center gap-1.5 rounded-lg px-4 py-2 text-sm font-medium text-white transition-all disabled:opacity-40 ${
              executionMode === "dry_run" ? "bg-blue-600 hover:bg-blue-500" : executionMode === "run_once" ? "bg-amber-600 hover:bg-amber-500" : "bg-emerald-600 hover:bg-emerald-500"
            }`}
          >
            <Play className="h-3.5 w-3.5" />
            {startMut.isPending
              ? "Starting..."
              : executionMode === "dry_run"
                ? "Run Dry Test"
                : executionMode === "run_once"
                  ? "Execute Once"
                  : "Start Session"}
          </button>
        </div>
      </div>
    </div>
  );
}

// ── Agent Controls ──

export function AgentControls({ slug, status, defaultContext, agentConfig }: { slug: string; status: string; defaultContext: string; agentConfig: Record<string, unknown> }) {
  const queryClient = useQueryClient();
  const [showStartDialog, setShowStartDialog] = useState(false);

  const stopMut = useMutation({
    mutationFn: () => api.stopAgent(slug),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["agent", slug] }),
  });
  const pauseMut = useMutation({
    mutationFn: () => api.pauseAgent(slug),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["agent", slug] }),
  });
  const resumeMut = useMutation({
    mutationFn: () => api.resumeAgent(slug),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["agent", slug] }),
  });

  const loading = stopMut.isPending || pauseMut.isPending || resumeMut.isPending;

  return (
    <>
      <div className="flex items-center gap-2">
        {status === "idle" || status === "stopped" ? (
          <button
            onClick={() => setShowStartDialog(true)}
            className="flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition-all hover:bg-emerald-500"
          >
            <Play className="h-3.5 w-3.5" /> Start
          </button>
        ) : status === "running" ? (
          <>
            <button
              onClick={() => pauseMut.mutate()}
              disabled={loading}
              className="flex items-center gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-semibold text-amber-400 transition-all hover:bg-amber-500/20 disabled:opacity-40"
            >
              <Pause className="h-3.5 w-3.5" /> Pause
            </button>
            <button
              onClick={() => stopMut.mutate()}
              disabled={loading}
              className="flex items-center gap-1.5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-xs font-semibold text-red-400 transition-all hover:bg-red-500/20 disabled:opacity-40"
            >
              <Square className="h-3.5 w-3.5" /> Stop
            </button>
          </>
        ) : status === "paused" ? (
          <>
            <button
              onClick={() => resumeMut.mutate()}
              disabled={loading}
              className="flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition-all hover:bg-emerald-500 disabled:opacity-40"
            >
              <Play className="h-3.5 w-3.5" /> Resume
            </button>
            <button
              onClick={() => stopMut.mutate()}
              disabled={loading}
              className="flex items-center gap-1.5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-xs font-semibold text-red-400 transition-all hover:bg-red-500/20 disabled:opacity-40"
            >
              <Square className="h-3.5 w-3.5" /> Stop
            </button>
          </>
        ) : null}
      </div>

      <StartSessionDialog
        open={showStartDialog}
        onClose={() => setShowStartDialog(false)}
        slug={slug}
        agentConfig={agentConfig}
        defaultContext={defaultContext}
      />
    </>
  );
}
