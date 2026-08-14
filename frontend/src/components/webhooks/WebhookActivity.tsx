import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api, type WebhookQueueStatus, type WebhookTradeEvent } from "@/lib/api";
import { relativeTime } from "@/components/webhooks/strategyStatus";

const RETRYABLE_STATES = new Set(["dead_letter", "reconcile_required", "rejected"]);

function sideLabel(side: WebhookTradeEvent["side"]): string {
  if (side === 1 || side === "1" || side === "long" || side === "buy") return "long";
  if (side === -1 || side === "-1" || side === "short" || side === "sell") return "short";
  if (typeof side === "object" && side != null) return "—";
  return side != null && side !== "" ? String(side) : "";
}

function alertIdFrom(e: WebhookTradeEvent): string | undefined {
  if (typeof e.alert_id === "string" && e.alert_id) return e.alert_id;
  const signal = e.signal as { parsed?: { alert_id?: string } } | undefined;
  return signal?.parsed?.alert_id;
}

function alertState(e: WebhookTradeEvent): string {
  if (typeof e.state === "string" && e.state) return e.state;
  if (e.status != null) return String(e.status);
  return "";
}

function payloadForEvent(e: WebhookTradeEvent): { label: string; value: unknown } | null {
  const signal = e.signal as { raw?: unknown } | undefined;
  if (signal?.raw != null && typeof signal.raw === "object") {
    return { label: "TradingView payload", value: signal.raw };
  }
  if (signal != null) {
    return { label: "Signal", value: signal };
  }
  return null;
}

function formatAgeSec(age: number | null | undefined): string {
  if (age == null || !Number.isFinite(age)) return "—";
  if (age < 60) return `${Math.round(age)}s`;
  if (age < 3600) return `${Math.round(age / 60)}m`;
  return `${(age / 3600).toFixed(1)}h`;
}

export function describeEvent(e: WebhookTradeEvent): { title: string; detail: string } {
  const side = sideLabel(e.side);
  const sideBit = side ? ` ${side}` : "";
  const status = e.status != null ? String(e.status) : "";
  const event = e.event ?? "event";

  if (event === "alert") {
    const state = alertState(e);
    const err =
      typeof e.terminal_error === "string" && e.terminal_error
        ? e.terminal_error
        : "";
    const retryBit =
      typeof e.retry_count === "number" && e.retry_count > 0
        ? ` Retries: ${e.retry_count}.`
        : "";
    switch (state) {
      case "accepted":
        return {
          title: "Alert accepted",
          detail: "Durable inbox accepted the TradingView alert; waiting for the worker.",
        };
      case "processing":
        return {
          title: "Alert processing",
          detail: "Worker holds a lease and is executing this alert.",
        };
      case "submitted":
        return {
          title: "Alert submitted",
          detail: "Create request sent to Hummingbot; awaiting confirmation.",
        };
      case "executed":
        return {
          title: "Alert executed",
          detail: "Lifecycle completed (live create, shadow, or dry-run).",
        };
      case "retry_wait":
        return {
          title: "Alert waiting to retry",
          detail: (err ? `${err}.` : "Transient failure — scheduled for retry.") + retryBit,
        };
      case "dead_letter":
        return {
          title: "Alert dead-lettered",
          detail:
            (err ? `${err}.` : "Exhausted retries or unrecoverable failure.") +
            " Manual retry available.",
        };
      case "rejected":
        return {
          title: "Alert rejected",
          detail: (err ? `${err}.` : "Policy or validation rejected this alert.") + " Manual retry available.",
        };
      case "reconcile_required":
        return {
          title: "Alert needs reconcile",
          detail:
            (err ? `${err}.` : "Ambiguous Hummingbot create — do not blind resubmit.") +
            " Manual retry available after review.",
        };
      default:
        return {
          title: state ? `Alert ${state.replace(/_/g, " ")}` : "Alert",
          detail: err || "Durable webhook alert event.",
        };
    }
  }

  switch (event) {
    case "entry":
      if (status === "dry_run") {
        return {
          title: `Alert received — would open${sideBit}`,
          detail:
            "Dry run: Condor accepted the TradingView signal and logged sizing, but did not place an order.",
        };
      }
      return {
        title: `Opened${sideBit} position`,
        detail: e.executor_id
          ? `Live entry created executor ${e.executor_id}.`
          : "Live entry submitted to Hummingbot.",
      };
    case "entry_context":
      return {
        title: "Market context saved",
        detail:
          "Background snapshot (candles, Heikin Ashi, Target Trend" +
          (status === "dry_run" ? "; still dry run — no fill" : "") +
          ").",
      };
    case "entry_error":
      return {
        title: "Entry failed",
        detail: String(e.error ?? "Hummingbot rejected or failed the executor create."),
      };
    case "exit":
      return {
        title: `Position closed${sideBit}`,
        detail: "Executor finished or disappeared — TP/SL/trail or manual stop.",
      };
    case "flip_close":
      return {
        title: "Closed for flip",
        detail: "Opposite signal: closing the open side before entering the new one.",
      };
    case "blocked":
      return {
        title: "Alert blocked",
        detail: "Opposite-signal policy is block — kept the existing position (HTTP 409).",
      };
    case "ignored": {
      const reason = String(e.reason ?? "");
      if (reason === "same_side_open") {
        return {
          title: "Alert ignored (already in side)",
          detail: "Same-side signal while a position is open — no pyramid.",
        };
      }
      return {
        title: "Alert ignored",
        detail: reason ? `Reason: ${reason}.` : "Policy chose not to change the position.",
      };
    }
    case "duplicate":
      return {
        title: "Duplicate alert",
        detail: "Same alert_id already processed — skipped.",
      };
    case "cooldown": {
      const would = e.would_have != null ? String(e.would_have) : "entry";
      const retry =
        typeof e.retry_after_sec === "number" ? ` Retry in ${e.retry_after_sec}s.` : "";
      return {
        title: "Cooldown",
        detail: `Skipped ${would} — still inside the chart-interval cooldown.${retry}`,
      };
    }
    default:
      return {
        title: event.replace(/_/g, " "),
        detail: status ? `Status: ${status}` : "Webhook ledger event.",
      };
  }
}

export function statusBadge(e: WebhookTradeEvent): { label: string; className: string } | null {
  if ((e.event ?? "") === "alert") {
    const state = alertState(e);
    switch (state) {
      case "accepted":
        return {
          label: "accepted",
          className: "bg-[var(--color-text-muted)]/15 text-[var(--color-text-muted)]",
        };
      case "processing":
        return {
          label: "processing",
          className: "bg-[var(--color-primary)]/15 text-[var(--color-primary)]",
        };
      case "submitted":
        return {
          label: "submitted",
          className: "bg-sky-500/15 text-sky-400",
        };
      case "executed":
        return {
          label: "executed",
          className: "bg-emerald-500/15 text-emerald-400",
        };
      case "retry_wait":
        return {
          label: "retry",
          className: "bg-amber-500/15 text-amber-400",
        };
      case "dead_letter":
        return {
          label: "dead letter",
          className: "bg-[var(--color-red)]/15 text-[var(--color-red)]",
        };
      case "rejected":
        return {
          label: "rejected",
          className: "bg-[var(--color-red)]/15 text-[var(--color-red)]",
        };
      case "reconcile_required":
        return {
          label: "reconcile",
          className: "bg-amber-500/15 text-amber-400",
        };
      default:
        break;
    }
  }

  const status = e.status != null ? String(e.status) : "";
  const event = e.event ?? "";
  if (status === "dry_run" || (event === "entry_context" && status === "dry_run")) {
    return {
      label: "dry run",
      className: "bg-[var(--color-primary)]/15 text-[var(--color-primary)]",
    };
  }
  if (event === "entry" && status !== "dry_run" && status !== "error") {
    return {
      label: "live",
      className: "bg-emerald-500/15 text-emerald-400",
    };
  }
  if (event === "entry_error" || status === "error") {
    return {
      label: "error",
      className: "bg-[var(--color-red)]/15 text-[var(--color-red)]",
    };
  }
  if (event === "blocked") {
    return {
      label: "blocked",
      className: "bg-amber-500/15 text-amber-400",
    };
  }
  if (status) {
    return {
      label: status,
      className: "bg-[var(--color-text-muted)]/15 text-[var(--color-text-muted)]",
    };
  }
  return null;
}

function QueueStrip({ queue }: { queue: WebhookQueueStatus }) {
  return (
    <div
      className="flex flex-wrap gap-x-3 gap-y-1 rounded border border-[var(--color-border)]/80 bg-[var(--color-bg)] px-2.5 py-1.5 text-[10px] text-[var(--color-text-muted)]"
      aria-label="Webhook queue status"
    >
      <span>
        pending <span className="text-[var(--color-text)]">{queue.pending_count}</span>
      </span>
      <span>
        processing <span className="text-[var(--color-text)]">{queue.processing_count}</span>
      </span>
      <span>
        retry <span className="text-[var(--color-text)]">{queue.retry_count}</span>
      </span>
      <span>
        dead-letter{" "}
        <span className="text-[var(--color-text)]">{queue.dead_letter_count}</span>
      </span>
      <span>
        oldest age{" "}
        <span className="text-[var(--color-text)]">
          {formatAgeSec(queue.oldest_queued_age_sec)}
        </span>
      </span>
    </div>
  );
}

function EventPayload({ event }: { event: WebhookTradeEvent }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showFullEvent, setShowFullEvent] = useState(false);

  const payload = payloadForEvent(event);
  const display = showFullEvent
    ? { label: "Full ledger event", value: event }
    : payload;

  const jsonText = display ? JSON.stringify(display.value, null, 2) : null;

  const copy = async () => {
    if (!jsonText) return;
    await navigator.clipboard.writeText(jsonText);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="mt-1.5 border-t border-[var(--color-border)]/50 pt-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex items-center gap-0.5 text-[10px] font-medium text-[var(--color-primary)]"
        >
          {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          Payload
        </button>
        {open && jsonText && (
          <>
            <button
              type="button"
              onClick={copy}
              className="flex items-center gap-0.5 text-[10px] text-[var(--color-text-muted)] hover:text-[var(--color-primary)]"
            >
              {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
              Copy
            </button>
            {payload && (
              <button
                type="button"
                onClick={() => setShowFullEvent((v) => !v)}
                className="text-[10px] text-[var(--color-text-muted)] hover:text-[var(--color-primary)]"
              >
                {showFullEvent ? "Show request body" : "Show full event"}
              </button>
            )}
          </>
        )}
      </div>
      {open &&
        (jsonText ? (
          <pre className="mt-1 max-h-48 overflow-auto rounded border border-[var(--color-border)]/60 bg-[var(--color-surface)] px-2 py-1.5 text-[10px] leading-relaxed text-[var(--color-text)]">
            {jsonText}
          </pre>
        ) : (
          <p className="mt-1 text-[10px] text-[var(--color-text-muted)]">
            No request body stored on this event.{" "}
            <button
              type="button"
              onClick={() => setShowFullEvent(true)}
              className="text-[var(--color-primary)] hover:underline"
            >
              View full ledger event
            </button>
          </p>
        ))}
    </div>
  );
}

function ManualRetryButton({
  requestId,
  disabled,
  onRetry,
}: {
  strategyId: string;
  requestId: string;
  disabled?: boolean;
  onRetry: (requestId: string) => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      aria-label={`Retry alert ${requestId}`}
      onClick={() => {
        if (
          window.confirm(
            `Re-queue alert ${requestId} for another attempt? Confirm only after reviewing Hummingbot state.`,
          )
        ) {
          onRetry(requestId);
        }
      }}
      className="mt-1.5 rounded border border-amber-500/40 px-2 py-0.5 text-[10px] font-medium text-amber-400 hover:bg-amber-500/10 disabled:opacity-50"
    >
      Manual Retry
    </button>
  );
}

export function WebhookActivity({
  strategyId,
  controllerId,
  tradingPair,
  dryRun,
  isLive = false,
  refetchIntervalMs,
  webhookUrl,
}: {
  strategyId: string;
  controllerId?: string;
  tradingPair?: string;
  dryRun?: boolean;
  isLive?: boolean;
  refetchIntervalMs?: number;
  webhookUrl?: string;
}) {
  const queryClient = useQueryClient();
  const interval = refetchIntervalMs ?? (isLive ? 5_000 : 30_000);
  const { data, isLoading, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["webhook-strategy-trades", strategyId],
    queryFn: () => api.listWebhookStrategyTrades(strategyId, 100),
    enabled: !!strategyId,
    refetchInterval: interval,
  });

  const retryMutation = useMutation({
    mutationFn: (requestId: string) => api.retryWebhookAlert(strategyId, requestId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["webhook-strategy-trades", strategyId] });
    },
  });

  const events = data?.events ?? [];
  const queue = data?.queue;
  const latest = events[0];
  const latestDesc = latest ? describeEvent(latest) : null;
  const executorsHref = controllerId
    ? `/executors?controller=${encodeURIComponent(controllerId)}`
    : "/executors";

  const copyUrl = async () => {
    if (!webhookUrl) return;
    await navigator.clipboard.writeText(webhookUrl);
  };

  return (
    <section className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">
          Activity
        </h3>
        <button
          type="button"
          onClick={() => refetch()}
          disabled={isFetching}
          className="flex items-center gap-1 text-xs text-[var(--color-primary)] disabled:opacity-50"
        >
          {isFetching ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <RefreshCw className="h-3 w-3" />
          )}
          Refresh
        </button>
      </div>

      {queue && <QueueStrip queue={queue} />}

      {latestDesc && latest && (
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2.5 py-2">
          <div className="text-[10px] uppercase tracking-wide text-[var(--color-text-muted)]">
            Latest · {relativeTime(latest.ts ?? null)}
          </div>
          <p className="mt-0.5 text-sm font-medium text-[var(--color-text)]">{latestDesc.title}</p>
          <p className="text-[11px] text-[var(--color-text-muted)]">{latestDesc.detail}</p>
        </div>
      )}

      <p className="text-[11px] text-[var(--color-text-muted)]">
        Auto-refresh every {Math.round(interval / 1000)}s
        {isLive ? " while LIVE" : ""}. Expand Payload for the TradingView JSON.
      </p>

      <div className="rounded border border-[var(--color-border)]/80 bg-[var(--color-bg)] px-2.5 py-2 text-[11px] text-[var(--color-text-muted)]">
        {dryRun ? (
          <p>
            <span className="font-medium text-[var(--color-primary)]">Dry run is on</span> — alerts
            are logged here only.{" "}
            <Link
              to={executorsHref}
              className="inline-flex items-center gap-0.5 text-[var(--color-primary)] hover:underline"
            >
              Executors
              <ExternalLink className="h-3 w-3" />
            </Link>
          </p>
        ) : (
          <p>
            <span className="font-medium text-emerald-400">Live mode</span> — entries create
            Hummingbot executors.{" "}
            <Link
              to={executorsHref}
              className="inline-flex items-center gap-0.5 text-[var(--color-primary)] hover:underline"
            >
              Executors
              <ExternalLink className="h-3 w-3" />
            </Link>
            {tradingPair ? <> · {tradingPair}</> : null}
          </p>
        )}
      </div>

      {isLoading ? (
        <div className="flex justify-center py-6 text-[var(--color-text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" />
        </div>
      ) : isError ? (
        <div className="space-y-2 rounded bg-[var(--color-bg)] px-2 py-6 text-center text-[11px] text-[var(--color-text-muted)]">
          <p className="text-[var(--color-red)]">
            Dependency error — could not load webhook activity
            {error instanceof Error && error.message ? `: ${error.message}` : "."}
          </p>
          <button
            type="button"
            onClick={() => refetch()}
            className="inline-flex items-center gap-1 text-[var(--color-primary)] hover:underline"
          >
            <RefreshCw className="h-3 w-3" />
            Retry
          </button>
        </div>
      ) : events.length === 0 ? (
        <div className="space-y-2 rounded bg-[var(--color-bg)] px-2 py-6 text-center text-[11px] text-[var(--color-text-muted)]">
          <p>
            {isLive
              ? "Waiting for the next alert…"
              : "No webhook events yet — fire a TradingView alert or curl the webhook URL."}
          </p>
          {webhookUrl && (
            <button
              type="button"
              onClick={copyUrl}
              className="inline-flex items-center gap-1 text-[var(--color-primary)] hover:underline"
            >
              <Copy className="h-3 w-3" />
              Copy webhook URL
            </button>
          )}
        </div>
      ) : (
        <ul className="max-h-[min(28rem,55vh)] space-y-2 overflow-y-auto">
          {events.map((e, i) => {
            const { title, detail } = describeEvent(e);
            const badge = statusBadge(e);
            const aid = alertIdFrom(e);
            const state = alertState(e);
            const canRetry =
              (e.event ?? "") === "alert" &&
              typeof e.request_id === "string" &&
              RETRYABLE_STATES.has(state);
            return (
              <li
                key={`${e.ts ?? ""}-${e.event ?? ""}-${e.request_id ?? aid ?? ""}-${i}`}
                className="rounded bg-[var(--color-bg)] px-2.5 py-2 text-[11px]"
              >
                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                  <span className="text-[var(--color-text-muted)]">
                    {e.ts ? new Date(e.ts).toLocaleString() : "—"}
                  </span>
                  {badge && (
                    <span className={`rounded px-1.5 py-0.5 ${badge.className}`}>{badge.label}</span>
                  )}
                  {e.interval_mismatch === true && (
                    <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-400">
                      interval mismatch
                      {e.alert_interval != null || e.chart_interval != null
                        ? ` (${String(e.alert_interval ?? "?")} vs ${String(e.chart_interval ?? "?")})`
                        : ""}
                    </span>
                  )}
                </div>
                <p className="mt-1 font-medium text-[var(--color-text)]">{title}</p>
                <p className="mt-0.5 text-[var(--color-text-muted)]">{detail}</p>
                <div className="mt-1 truncate text-[10px] text-[var(--color-text-muted)]/80">
                  {[
                    aid ? `alert ${aid}` : null,
                    e.request_id ? `req ${e.request_id}` : null,
                    e.executor_id ? `executor ${e.executor_id}` : null,
                    e.trade_id ? `trade ${e.trade_id}` : null,
                    e.event ? `code ${e.event}` : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </div>
                {canRetry && e.request_id && (
                  <ManualRetryButton
                    strategyId={strategyId}
                    requestId={e.request_id}
                    disabled={retryMutation.isPending}
                    onRetry={(requestId) => retryMutation.mutate(requestId)}
                  />
                )}
                <EventPayload event={e} />
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
