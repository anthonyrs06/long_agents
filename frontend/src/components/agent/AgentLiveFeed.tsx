import { Activity, Check, ChevronDown, ChevronRight, Copy, Pin, PinOff } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { useAgentLive } from "@/hooks/useAgentLive";
import type { AgentLiveEvent } from "@/lib/api";

// ── Display item model (events coalesced for rendering) ──

type FeedItem =
  | { kind: "text"; key: string; text: string; ts: number }
  | {
      kind: "tool";
      key: string;
      id: string;
      name: string;
      status: string;
      isMemory: boolean;
      input?: string;
      output?: string;
      ts: number;
    }
  | { kind: "system"; key: string; label: string; detail: string; tone: "info" | "warn" | "error"; ts: number };

function isMemoryOp(name: string, input?: string): boolean {
  return /memory/i.test(name) || (input ?? "").includes("/mnt/memory");
}

function summarizeSystem(ev: AgentLiveEvent): { label: string; detail: string; tone: "info" | "warn" | "error" } | null {
  switch (ev.type) {
    case "tick_start":
      return { label: `tick #${ev.tick}`, detail: `started (${ev.mode})`, tone: "info" };
    case "core_data": {
      const sections = Object.keys((ev.sections as Record<string, string>) ?? {});
      return { label: "core data", detail: sections.join(", ") || "collected", tone: "info" };
    }
    case "risk_state": {
      const blocked = ev.is_blocked === true;
      return {
        label: "risk",
        detail: blocked ? `BLOCKED: ${ev.block_reason ?? ""}` : "checks passed",
        tone: blocked ? "warn" : "info",
      };
    }
    case "tick_blocked":
      return { label: "blocked", detail: String(ev.reason ?? ""), tone: "warn" };
    case "prompt_built":
      return { label: "prompt", detail: `${ev.chars} chars sent to model`, tone: "info" };
    case "tick_done":
      return {
        label: `tick #${ev.tick} done`,
        detail: `${ev.duration_sec}s, ${ev.tool_count} tool call${ev.tool_count === 1 ? "" : "s"}`,
        tone: "info",
      };
    case "tick_error":
      return { label: "error", detail: String(ev.error ?? ""), tone: "error" };
    case "tick_waiting":
      return null; // shown in header countdown instead
    case "heartbeat":
      return null;
    default:
      return null;
  }
}

function buildFeedItems(events: AgentLiveEvent[]): FeedItem[] {
  const items: FeedItem[] = [];
  const toolIndex = new Map<string, number>();

  for (const ev of events) {
    if (ev.type === "text") {
      const last = items[items.length - 1];
      if (last && last.kind === "text") {
        last.text += String(ev.text ?? "");
      } else {
        items.push({ kind: "text", key: `t${ev.seq}`, text: String(ev.text ?? ""), ts: ev.ts });
      }
    } else if (ev.type === "tool_start") {
      const id = String(ev.id ?? ev.seq);
      const name = String(ev.name ?? "tool");
      const input = ev.input ? String(ev.input) : undefined;
      toolIndex.set(id, items.length);
      items.push({
        kind: "tool",
        key: `tool${ev.seq}`,
        id,
        name,
        status: String(ev.status ?? "in_progress"),
        isMemory: isMemoryOp(name, input),
        input,
        ts: ev.ts,
      });
    } else if (ev.type === "tool_update") {
      const idx = toolIndex.get(String(ev.id ?? ""));
      const item = idx !== undefined ? items[idx] : undefined;
      if (item && item.kind === "tool") {
        if (ev.status) item.status = String(ev.status);
        if (ev.name) item.name = String(ev.name);
        if (ev.input) item.input = String(ev.input);
        if (ev.output) item.output = String(ev.output);
        item.isMemory = isMemoryOp(item.name, item.input);
      }
    } else {
      const sys = summarizeSystem(ev);
      if (sys) {
        items.push({ kind: "system", key: `s${ev.seq}`, ...sys, ts: ev.ts });
      }
    }
  }
  return items;
}

// ── Small bits ──

function CopyableId({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  const short = value.length > 18 ? `${value.slice(0, 10)}…${value.slice(-4)}` : value;
  return (
    <button
      onClick={() => {
        navigator.clipboard.writeText(value);
        setCopied(true);
        setTimeout(() => setCopied(false), 1200);
      }}
      className="inline-flex items-center gap-1 rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
      title={value}
    >
      {short}
      {copied ? <Check className="h-2.5 w-2.5 text-emerald-400" /> : <Copy className="h-2.5 w-2.5" />}
    </button>
  );
}

const STATUS_COLORS: Record<string, string> = {
  in_progress: "border-amber-500/40 text-amber-400",
  pending: "border-amber-500/40 text-amber-400",
  completed: "border-emerald-500/40 text-emerald-400",
  failed: "border-red-500/40 text-red-400",
};

function ToolChip({ item }: { item: Extract<FeedItem, { kind: "tool" }> }) {
  const [open, setOpen] = useState(false);
  const color = STATUS_COLORS[item.status] ?? "border-[var(--color-border)] text-[var(--color-text-muted)]";
  const hasDetail = !!(item.input || item.output);
  return (
    <div className="my-1">
      <button
        onClick={() => hasDetail && setOpen((o) => !o)}
        className={`inline-flex items-center gap-1.5 rounded-full border bg-[var(--color-bg)] px-2.5 py-1 text-[11px] font-medium ${color} ${hasDetail ? "cursor-pointer" : "cursor-default"}`}
      >
        {hasDetail && (open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />)}
        {item.isMemory && (
          <span className="rounded bg-violet-500/15 px-1 text-[9px] font-bold uppercase tracking-wider text-violet-400">
            memory
          </span>
        )}
        <span className="font-mono">{item.name}</span>
        <span className="opacity-70">{item.status}</span>
      </button>
      {open && hasDetail && (
        <div className="mt-1 space-y-1 rounded border border-[var(--color-border)] bg-[var(--color-bg)] p-2">
          {item.input && (
            <pre className="overflow-x-auto whitespace-pre-wrap break-all text-[10px] text-[var(--color-text-muted)]">
              <span className="font-bold">in:</span> {item.input}
            </pre>
          )}
          {item.output && (
            <pre className="overflow-x-auto whitespace-pre-wrap break-all text-[10px] text-[var(--color-text)]">
              <span className="font-bold">out:</span> {item.output}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

function useCountdown(targetTs: number | null): number | null {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!targetTs) return;
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, [targetTs]);
  if (!targetTs) return null;
  return Math.max(0, Math.round(targetTs - now));
}

// ── Main panel ──

export function AgentLiveFeed({ slug }: { slug: string }) {
  const { engine, managed, events } = useAgentLive(slug);
  const [pinned, setPinned] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);

  const items = useMemo(() => buildFeedItems(events), [events]);

  // Latest tick_waiting ETA (only relevant if it's the most recent lifecycle event)
  const lastEvent = events[events.length - 1];
  const waiting = lastEvent?.type === "tick_waiting";
  const nextTickAt = waiting ? Number(lastEvent.next_tick_at) : null;
  const countdown = useCountdown(nextTickAt);

  useEffect(() => {
    if (pinned && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [items, pinned]);

  if (!engine && events.length === 0) return null;

  const running = engine?.running ?? false;
  const stateLabel = !running
    ? "STOPPED"
    : engine?.paused
      ? "PAUSED"
      : waiting && countdown !== null
        ? `WAITING ${countdown}s`
        : "RUNNING";
  const stateColor = !running
    ? "border-[var(--color-border)] text-[var(--color-text-muted)]"
    : engine?.paused
      ? "border-amber-500/40 bg-amber-500/10 text-amber-400"
      : "border-emerald-500/40 bg-emerald-500/10 text-emerald-400";
  const isDryRun = engine?.mode === "dry_run";

  return (
    <div className="mb-6 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)]">
      {/* Header */}
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--color-border)] px-4 py-2.5">
        <h3 className="flex items-center gap-2 text-xs font-bold uppercase tracking-widest text-[var(--color-text-muted)]">
          <Activity className="h-3.5 w-3.5" /> Live Activity
        </h3>
        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${stateColor}`}>
          {stateLabel}
        </span>
        {engine && (
          <span
            className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${
              isDryRun
                ? "border-sky-500/40 bg-sky-500/10 text-sky-400"
                : "border-red-500/40 bg-red-500/10 text-red-400"
            }`}
          >
            {isDryRun ? "DRY RUN" : "LIVE"}
          </span>
        )}
        {engine && (
          <span className="text-[10px] text-[var(--color-text-muted)]">
            tick #{engine.tick_count} · {engine.agent_key}
          </span>
        )}
        {managed?.session_id && (
          <span className="flex items-center gap-1 text-[10px] text-[var(--color-text-muted)]">
            session <CopyableId value={String(managed.session_id)} />
          </span>
        )}
        <div className="ml-auto">
          <button
            onClick={() => setPinned((p) => !p)}
            className="rounded p-1 text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
            title={pinned ? "Unpin auto-scroll" : "Pin to bottom"}
          >
            {pinned ? <Pin className="h-3.5 w-3.5" /> : <PinOff className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>

      {/* Feed */}
      <div ref={scrollRef} className="max-h-80 overflow-y-auto px-4 py-2">
        {items.length === 0 ? (
          <div className="py-6 text-center text-xs text-[var(--color-text-muted)]">
            Waiting for agent activity…
          </div>
        ) : (
          items.map((item) => {
            if (item.kind === "text") {
              return (
                <div
                  key={item.key}
                  className="my-1.5 whitespace-pre-wrap rounded border-l-2 border-[var(--color-primary)]/40 bg-[var(--color-bg)] px-3 py-2 text-xs leading-relaxed text-[var(--color-text)]"
                >
                  {item.text}
                </div>
              );
            }
            if (item.kind === "tool") {
              return <ToolChip key={item.key} item={item} />;
            }
            const toneColor =
              item.tone === "error"
                ? "text-red-400"
                : item.tone === "warn"
                  ? "text-amber-400"
                  : "text-[var(--color-text-muted)]";
            return (
              <div key={item.key} className={`my-0.5 font-mono text-[10px] ${toneColor}`}>
                <span className="font-bold">[{item.label}]</span> {item.detail}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
