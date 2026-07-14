import { useQuery } from "@tanstack/react-query";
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

import { api, type WebhookTradeEvent } from "@/lib/api";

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

/** Prefer TradingView body (signal.raw); else null if nothing useful. */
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

function describeEvent(e: WebhookTradeEvent): { title: string; detail: string } {
  const side = sideLabel(e.side);
  const sideBit = side ? ` ${side}` : "";
  const status = e.status != null ? String(e.status) : "";
  const event = e.event ?? "event";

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
    default:
      return {
        title: event.replace(/_/g, " "),
        detail: status ? `Status: ${status}` : "Webhook ledger event.",
      };
  }
}

function statusBadge(e: WebhookTradeEvent): { label: string; className: string } | null {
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

function EventPayload({ event }: { event: WebhookTradeEvent }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showFullEvent, setShowFullEvent] = useState(false);

  const payload = payloadForEvent(event);
  const display = showFullEvent
    ? { label: "Full ledger event", value: event }
    : payload;

  const jsonText = display
    ? JSON.stringify(display.value, null, 2)
    : null;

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
          {open ? (
            <ChevronDown className="h-3 w-3" />
          ) : (
            <ChevronRight className="h-3 w-3" />
          )}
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
      {open && (
        jsonText ? (
          <pre className="mt-1 max-h-48 overflow-auto rounded border border-[var(--color-border)]/60 bg-[var(--color-surface)] px-2 py-1.5 text-[10px] leading-relaxed text-[var(--color-text)]">
            {jsonText}
          </pre>
        ) : (
          <p className="mt-1 text-[10px] text-[var(--color-text-muted)]">
            No request body stored on this event
            {event.event === "entry_context" || event.event === "exit"
              ? " (context/exit rows don’t keep the TradingView JSON — open the matching entry)."
              : "."}{" "}
            <button
              type="button"
              onClick={() => setShowFullEvent(true)}
              className="text-[var(--color-primary)] hover:underline"
            >
              View full ledger event
            </button>
          </p>
        )
      )}
    </div>
  );
}

export function WebhookActivity({
  strategyId,
  controllerId,
  tradingPair,
  dryRun,
}: {
  strategyId: string;
  controllerId?: string;
  tradingPair?: string;
  dryRun?: boolean;
}) {
  const { data, isLoading, isFetching, refetch } = useQuery({
    queryKey: ["webhook-strategy-trades", strategyId],
    queryFn: () => api.listWebhookStrategyTrades(strategyId, 100),
    enabled: !!strategyId,
    refetchInterval: 600_000,
  });

  const events = data?.events ?? [];
  const executorsHref = controllerId
    ? `/executors?controller=${encodeURIComponent(controllerId)}`
    : "/executors";

  return (
    <section className="mt-5 space-y-2.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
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
      <p className="text-[11px] text-[var(--color-text-muted)]">
        What Condor did with each TradingView alert (auto-refresh every 10 min). Expand{" "}
        <span className="text-[var(--color-text)]">Payload</span> to inspect the request JSON.
      </p>

      <div className="rounded border border-[var(--color-border)]/80 bg-[var(--color-bg)] px-2.5 py-2 text-[11px] text-[var(--color-text-muted)]">
        {dryRun ? (
          <p>
            <span className="font-medium text-[var(--color-primary)]">Dry run is on</span> — alerts
            are logged here only; no Hummingbot position is opened. Turn dry run off, Save, then
            check{" "}
            <Link
              to={executorsHref}
              className="inline-flex items-center gap-0.5 text-[var(--color-primary)] hover:underline"
            >
              Executors
              <ExternalLink className="h-3 w-3" />
            </Link>{" "}
            for live positions
            {controllerId ? (
              <>
                {" "}
                (filter controller <code className="text-[10px]">{controllerId}</code>)
              </>
            ) : null}
            {tradingPair ? <> · pair {tradingPair}</> : null}.
          </p>
        ) : (
          <p>
            <span className="font-medium text-emerald-400">Live mode</span> — successful entries
            create Hummingbot position executors. View / manage them in{" "}
            <Link
              to={executorsHref}
              className="inline-flex items-center gap-0.5 text-[var(--color-primary)] hover:underline"
            >
              Executors
              <ExternalLink className="h-3 w-3" />
            </Link>
            {controllerId ? (
              <>
                {" "}
                filtered to <code className="text-[10px]">{controllerId}</code>
              </>
            ) : null}
            {tradingPair ? <> · {tradingPair}</> : null}.
          </p>
        )}
      </div>

      {isLoading ? (
        <div className="flex justify-center py-6 text-[var(--color-text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" />
        </div>
      ) : events.length === 0 ? (
        <p className="rounded bg-[var(--color-bg)] px-2 py-3 text-center text-[11px] text-[var(--color-text-muted)]">
          No webhook events yet — fire a TradingView alert or curl the webhook URL.
        </p>
      ) : (
        <ul className="max-h-96 space-y-2 overflow-y-auto">
          {events.map((e, i) => {
            const { title, detail } = describeEvent(e);
            const badge = statusBadge(e);
            const aid = alertIdFrom(e);
            return (
              <li
                key={`${e.ts ?? ""}-${e.event ?? ""}-${aid ?? ""}-${i}`}
                className="rounded bg-[var(--color-bg)] px-2.5 py-2 text-[11px]"
              >
                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                  <span className="text-[var(--color-text-muted)]">
                    {e.ts ? new Date(e.ts).toLocaleString() : "—"}
                  </span>
                  {badge && (
                    <span className={`rounded px-1.5 py-0.5 ${badge.className}`}>
                      {badge.label}
                    </span>
                  )}
                </div>
                <p className="mt-1 font-medium text-[var(--color-text)]">{title}</p>
                <p className="mt-0.5 text-[var(--color-text-muted)]">{detail}</p>
                <div className="mt-1 truncate text-[10px] text-[var(--color-text-muted)]/80">
                  {[
                    aid ? `alert ${aid}` : null,
                    e.executor_id ? `executor ${e.executor_id}` : null,
                    e.trade_id ? `trade ${e.trade_id}` : null,
                    e.event ? `code ${e.event}` : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </div>
                <EventPayload event={e} />
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
