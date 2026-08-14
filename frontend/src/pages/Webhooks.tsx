import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ExternalLink,
  Loader2,
  Pause,
  Plus,
  Trash2,
  Webhook,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import {
  ConfirmDialog,
  SaveConfirmDialog,
} from "@/components/webhooks/SaveConfirmDialog";
import {
  StrategyForm,
  emptyForm,
  formFromStrategy,
  formToPayload,
  validateForm,
  type StrategyFormState,
} from "@/components/webhooks/StrategyForm";
import { WebhookActivity } from "@/components/webhooks/WebhookActivity";
import { WebhookSetupPanel } from "@/components/webhooks/WebhookSetupPanel";
import { diffStrategyForm, isFormDirty } from "@/components/webhooks/diffStrategyForm";
import { chartIntervalLabel } from "@/lib/chart-interval";
import {
  STATUS_STYLES,
  relativeTime,
  strategyStatus,
  type StrategyRuntimeStatus,
} from "@/components/webhooks/strategyStatus";
import { useServer } from "@/hooks/useServer";
import { api } from "@/lib/api";

type Tab = "activity" | "config" | "webhook";

function StatusBadge({ status }: { status: StrategyRuntimeStatus }) {
  const s = STATUS_STYLES[status];
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-[10px] font-bold uppercase tracking-widest border ${s.bg}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${s.dot}`} />
      {s.label}
    </span>
  );
}

export function Webhooks() {
  const qc = useQueryClient();
  const { server } = useServer();
  const [searchParams, setSearchParams] = useSearchParams();
  const strategyId = searchParams.get("strategy")?.trim() || "";
  const createMode = searchParams.get("create") === "1";
  const tabParam = searchParams.get("tab") as Tab | null;

  const [form, setForm] = useState<StrategyFormState>(() => emptyForm(server || ""));
  const [baseline, setBaseline] = useState<StrategyFormState>(() => emptyForm(server || ""));
  const [errors, setErrors] = useState<string[]>([]);
  const [revealedSecret, setRevealedSecret] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [showSaveConfirm, setShowSaveConfirm] = useState(false);
  const [confirmAction, setConfirmAction] = useState<
    null | { kind: "pause" | "dry_run" | "enable" | "rotate" | "delete" | "discard"; message: string }
  >(null);

  const { data, isLoading } = useQuery({
    queryKey: ["webhook-strategies"],
    queryFn: api.listWebhookStrategies,
    refetchInterval: 15_000,
  });

  const strategies = data?.strategies ?? [];
  const broken = data?.broken ?? [];
  const selected = strategies.find((s) => s.strategy_id === strategyId) ?? null;
  const status = selected
    ? strategyStatus(selected)
    : ("off" as StrategyRuntimeStatus);
  const isLive = status === "live";

  const tab: Tab = useMemo(() => {
    if (tabParam === "activity" || tabParam === "config" || tabParam === "webhook") {
      return tabParam;
    }
    if (selected && (selected.open_executor_count ?? 0) > 0) return "activity";
    return createMode ? "config" : "config";
  }, [tabParam, selected, createMode]);

  const dirty = createMode
    ? isFormDirty(emptyForm(server || ""), form) && !!form.strategy_id.trim()
    : selected
      ? isFormDirty(baseline, form)
      : false;

  // BrowserRouter (not a data router) — useBlocker is unavailable; guard in-page
  // strategy switches + beforeunload instead.
  useEffect(() => {
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (!dirty) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  useEffect(() => {
    if (createMode) {
      const prefillId = searchParams.get("prefill_id")?.trim() || "";
      const next = emptyForm(server || "");
      if (prefillId) next.strategy_id = prefillId;
      setForm(next);
      setBaseline(emptyForm(server || ""));
      setRevealedSecret(null);
      setErrors([]);
      return;
    }
    if (selected) {
      const next = formFromStrategy(selected);
      setForm(next);
      setBaseline(next);
      setRevealedSecret(selected.secret || null);
      setErrors([]);
    }
  }, [createMode, selected?.strategy_id, server]); // eslint-disable-line react-hooks/exhaustive-deps

  const setParams = (next: Record<string, string | null>) => {
    const sp = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(next)) {
      if (v == null || v === "") sp.delete(k);
      else sp.set(k, v);
    }
    setSearchParams(sp, { replace: true });
  };

  const selectStrategy = (id: string) => {
    if (dirty && !createMode) {
      setConfirmAction({
        kind: "discard",
        message: "Discard unsaved changes and open another strategy?",
      });
      // stash intended id on message via closure — use a dedicated pending select
      setPendingSelect(id);
      return;
    }
    setPendingSelect(null);
    setParams({ strategy: id, create: null, prefill_id: null, tab: null });
  };

  const [pendingSelect, setPendingSelect] = useState<string | null>(null);

  const openCreate = (prefillId?: string) => {
    setParams({
      create: "1",
      strategy: null,
      tab: "config",
      prefill_id: prefillId || null,
    });
  };

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["webhook-strategies"] });
    if (strategyId) {
      qc.invalidateQueries({ queryKey: ["webhook-strategy-trades", strategyId] });
    }
  };

  const createMut = useMutation({
    mutationFn: api.createWebhookStrategy,
    onSuccess: (res) => {
      invalidate();
      setRevealedSecret(res.secret || null);
      setToast("Strategy created — copy the secret on the Webhook tab");
      setParams({ create: null, prefill_id: null, strategy: res.strategy_id, tab: "webhook" });
      const next = formFromStrategy(res);
      setForm(next);
      setBaseline(next);
    },
    onError: (e: Error) => setErrors([e.message]),
  });

  const updateMut = useMutation({
    mutationFn: ({ id, body }: { id: string; body: ReturnType<typeof formToPayload> | Record<string, unknown> }) =>
      api.updateWebhookStrategy(id, body as Parameters<typeof api.updateWebhookStrategy>[1]),
    onSuccess: (res) => {
      invalidate();
      setToast("Saved — next alert uses new settings");
      setShowSaveConfirm(false);
      const next = formFromStrategy(res);
      setForm(next);
      setBaseline(next);
      if (res.secret) setRevealedSecret(res.secret);
    },
    onError: (e: Error) => {
      setErrors([e.message]);
      setShowSaveConfirm(false);
    },
  });

  const deleteMut = useMutation({
    mutationFn: api.deleteWebhookStrategy,
    onSuccess: () => {
      invalidate();
      setToast("Strategy deleted");
      setConfirmAction(null);
      setParams({ strategy: null, create: null, tab: null });
    },
  });

  const rotateMut = useMutation({
    mutationFn: api.rotateWebhookSecret,
    onSuccess: (res) => {
      invalidate();
      setRevealedSecret(res.secret || null);
      setToast("Secret rotated — update TradingView with the new URL");
      setConfirmAction(null);
      setParams({ tab: "webhook" });
    },
  });

  const submitCreate = () => {
    const errs = validateForm(form);
    setErrors(errs);
    if (errs.length) return;
    createMut.mutate(formToPayload(form));
  };

  const requestSave = () => {
    const errs = validateForm(form);
    setErrors(errs);
    if (errs.length) return;
    if (!isFormDirty(baseline, form)) return;
    setShowSaveConfirm(true);
  };

  const diffs = selected ? diffStrategyForm(baseline, form) : [];

  const runConfirm = () => {
    if (!confirmAction) return;
    if (confirmAction.kind === "discard") {
      setConfirmAction(null);
      if (pendingSelect) {
        const id = pendingSelect;
        setPendingSelect(null);
        setForm(baseline);
        setErrors([]);
        setParams({ strategy: id, create: null, prefill_id: null, tab: null });
      }
      return;
    }
    if (!selected) return;
    if (confirmAction.kind === "pause") {
      updateMut.mutate({ id: selected.strategy_id, body: { enabled: false } });
      setConfirmAction(null);
    } else if (confirmAction.kind === "dry_run") {
      updateMut.mutate({ id: selected.strategy_id, body: { dry_run: true } });
      setConfirmAction(null);
    } else if (confirmAction.kind === "enable") {
      updateMut.mutate({ id: selected.strategy_id, body: { enabled: true, dry_run: false } });
      setConfirmAction(null);
    } else if (confirmAction.kind === "rotate") {
      rotateMut.mutate(selected.strategy_id);
    } else if (confirmAction.kind === "delete") {
      deleteMut.mutate(selected.strategy_id);
    }
  };

  return (
    <div className="-m-6 flex h-[calc(100vh)] overflow-hidden">
      {/* Left rail */}
      <aside className="flex w-72 shrink-0 flex-col border-r border-[var(--color-border)] bg-[var(--color-surface)]">
        <div className="flex items-center justify-between gap-2 border-b border-[var(--color-border)] px-3 py-3">
          <div>
            <h1 className="flex items-center gap-1.5 text-sm font-bold">
              <Webhook className="h-4 w-4" />
              Webhooks
            </h1>
            <p className="text-[10px] text-[var(--color-text-muted)]">TV → position</p>
          </div>
          <button
            type="button"
            onClick={() => openCreate()}
            className="flex items-center gap-1 rounded-md bg-[var(--color-primary)] px-2 py-1 text-[11px] font-medium text-white"
          >
            <Plus className="h-3 w-3" />
            New
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {isLoading ? (
            <div className="flex justify-center py-8 text-[var(--color-text-muted)]">
              <Loader2 className="h-4 w-4 animate-spin" />
            </div>
          ) : (
            <>
              {broken.map((b) => (
                <div
                  key={b.strategy_id}
                  className="rounded-lg border border-[var(--color-red)]/40 bg-[var(--color-red)]/5 px-2.5 py-2"
                >
                  <div className="flex items-start justify-between gap-1">
                    <div className="min-w-0">
                      <code className="text-xs font-medium">{b.strategy_id}</code>
                      <p className="mt-0.5 text-[10px] text-[var(--color-text-muted)] line-clamp-2">
                        Unloadable: {b.error}
                      </p>
                    </div>
                    <div className="flex shrink-0 gap-1">
                      <button
                        type="button"
                        title="Recreate"
                        onClick={() => openCreate(b.strategy_id)}
                        className="rounded px-1.5 py-0.5 text-[10px] text-[var(--color-primary)]"
                      >
                        Recreate
                      </button>
                      <button
                        type="button"
                        title="Delete"
                        onClick={() => {
                          if (confirm(`Delete unloadable ${b.strategy_id}?`)) {
                            deleteMut.mutate(b.strategy_id);
                          }
                        }}
                        className="rounded p-1 text-[var(--color-red)]"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </div>
                  </div>
                </div>
              ))}
              {strategies.length === 0 && broken.length === 0 && (
                <p className="px-2 py-6 text-center text-xs text-[var(--color-text-muted)]">
                  No strategies yet
                </p>
              )}
              {strategies.map((s) => {
                const st = strategyStatus(s);
                const active = !createMode && s.strategy_id === strategyId;
                return (
                  <button
                    key={s.strategy_id}
                    type="button"
                    onClick={() => selectStrategy(s.strategy_id)}
                    className={`w-full rounded-lg border px-2.5 py-2 text-left transition-colors ${
                      st === "live"
                        ? "border-emerald-500/30 bg-emerald-500/[0.04]"
                        : "border-[var(--color-border)] bg-[var(--color-bg)]"
                    } ${active ? "ring-1 ring-[var(--color-primary)]/50" : "hover:border-[var(--color-primary)]/40"}`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="truncate text-xs font-medium">{s.name}</span>
                      <StatusBadge status={st} />
                    </div>
                    <p className="mt-1 truncate text-[10px] text-[var(--color-text-muted)]">
                      {s.trading_pair}
                      {chartIntervalLabel(s.chart_interval)
                        ? ` · ${chartIntervalLabel(s.chart_interval)}`
                        : ""}{" "}
                      · ${s.margin_quote}×{s.leverage}x
                    </p>
                    <p className="mt-0.5 text-[10px] text-[var(--color-text-muted)]/80">
                      {relativeTime(s.last_event_ts)}
                      {(s.open_executor_count ?? 0) > 0
                        ? ` · ${s.open_executor_count} open`
                        : ""}
                    </p>
                  </button>
                );
              })}
            </>
          )}
        </div>
      </aside>

      {/* Detail */}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {toast && (
          <div className="flex items-center justify-between border-b border-[var(--color-primary)]/30 bg-[var(--color-primary)]/10 px-4 py-2 text-sm">
            <span>{toast}</span>
            <button type="button" onClick={() => setToast(null)}>
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {createMode ? (
          <div className="flex-1 overflow-y-auto p-4">
            <div className="mb-4 flex items-center justify-between">
              <h2 className="text-sm font-semibold">New strategy</h2>
              <button
                type="button"
                onClick={() => setParams({ create: null, prefill_id: null })}
                className="text-[var(--color-text-muted)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <StrategyForm form={form} setForm={setForm} isEdit={false} showLifecycleToggles />
            {errors.length > 0 && (
              <ul className="mt-3 space-y-1 text-xs text-[var(--color-red)]">
                {errors.map((e) => (
                  <li key={e}>{e}</li>
                ))}
              </ul>
            )}
            <div className="mt-4 flex gap-2">
              <button
                type="button"
                onClick={submitCreate}
                disabled={createMut.isPending}
                className="rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              >
                {createMut.isPending ? "Creating…" : "Create"}
              </button>
            </div>
          </div>
        ) : !selected ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-sm text-[var(--color-text-muted)]">
            <Webhook className="h-8 w-8 opacity-40" />
            <p>Select a strategy or create one to manage config and activity.</p>
            <button
              type="button"
              onClick={() => openCreate()}
              className="rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-white"
            >
              Create strategy
            </button>
          </div>
        ) : (
          <>
            <header className="shrink-0 space-y-2 border-b border-[var(--color-border)] px-4 py-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="truncate text-base font-semibold">{selected.name}</h2>
                    <StatusBadge status={status} />
                    <code className="text-[11px] text-[var(--color-text-muted)]">
                      {selected.strategy_id}
                    </code>
                  </div>
                  <p className="text-xs text-[var(--color-text-muted)]">
                    {selected.trading_pair}
                    {chartIntervalLabel(selected.chart_interval)
                      ? ` · ${chartIntervalLabel(selected.chart_interval)}`
                      : ""}{" "}
                    · margin ${selected.margin_quote} × {selected.leverage}x ≈ $
                    {selected.notional_quote}
                    {isLive ? ` · ${selected.open_executor_count} open` : ""}
                    {selected.open_lookup_error ? (
                      <span className="text-amber-400"> · open lookup failed</span>
                    ) : null}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {isLive && (
                    <Link
                      to={`/executors?controller=${encodeURIComponent(selected.controller_id)}`}
                      className="inline-flex items-center gap-1 rounded-md border border-emerald-500/40 px-2 py-1 text-[11px] text-emerald-400"
                    >
                      Open executors
                      <ExternalLink className="h-3 w-3" />
                    </Link>
                  )}
                  {selected.enabled ? (
                    <button
                      type="button"
                      onClick={() =>
                        setConfirmAction({
                          kind: "pause",
                          message: isLive
                            ? "Pause this strategy while a position is LIVE? New alerts will be rejected until you re-enable. The open executor is not stopped."
                            : "Pause this strategy? New alerts will be ignored until you re-enable.",
                        })
                      }
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--color-border)] px-2 py-1 text-[11px]"
                    >
                      <Pause className="h-3 w-3" />
                      Pause
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() =>
                        setConfirmAction({
                          kind: "enable",
                          message: "Enable this strategy for live alerts (dry run off)?",
                        })
                      }
                      className="rounded-md border border-[var(--color-border)] px-2 py-1 text-[11px]"
                    >
                      Enable
                    </button>
                  )}
                  {!selected.dry_run && selected.enabled && (
                    <button
                      type="button"
                      onClick={() =>
                        setConfirmAction({
                          kind: "dry_run",
                          message: isLive
                            ? "Switch to dry run while LIVE? Open position stays; next alerts will only log."
                            : "Switch to dry run? Alerts will log only (no new entries).",
                        })
                      }
                      className="rounded-md border border-[var(--color-border)] px-2 py-1 text-[11px]"
                    >
                      Dry run
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() =>
                      setConfirmAction({
                        kind: "delete",
                        message: `Delete strategy ${selected.strategy_id}? This cannot be undone.`,
                      })
                    }
                    className="rounded-md border border-[var(--color-red)]/40 px-2 py-1 text-[11px] text-[var(--color-red)]"
                  >
                    Delete
                  </button>
                </div>
              </div>

              <div className="flex gap-1 border-b border-transparent">
                {(["activity", "config", "webhook"] as Tab[]).map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => setParams({ tab: t })}
                    className={`rounded-t px-3 py-1.5 text-xs font-medium capitalize ${
                      tab === t
                        ? "bg-[var(--color-bg)] text-[var(--color-text)]"
                        : "text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
                    }`}
                  >
                    {t}
                    {t === "config" && dirty ? " ·" : ""}
                  </button>
                ))}
              </div>
            </header>

            <div className="flex-1 overflow-y-auto p-4">
              {tab === "activity" && (
                <WebhookActivity
                  strategyId={selected.strategy_id}
                  controllerId={selected.controller_id}
                  tradingPair={selected.trading_pair}
                  dryRun={selected.dry_run}
                  isLive={isLive}
                  webhookUrl={selected.webhook_url}
                />
              )}
              {tab === "config" && (
                <div>
                  <StrategyForm
                    form={form}
                    setForm={setForm}
                    isEdit
                    showLifecycleToggles={false}
                  />
                  {errors.length > 0 && (
                    <ul className="mt-3 space-y-1 text-xs text-[var(--color-red)]">
                      {errors.map((e) => (
                        <li key={e}>{e}</li>
                      ))}
                    </ul>
                  )}
                  <div className="mt-4 flex gap-2">
                    <button
                      type="button"
                      onClick={requestSave}
                      disabled={!dirty || updateMut.isPending}
                      className="rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40"
                    >
                      Save…
                    </button>
                    {dirty && (
                      <button
                        type="button"
                        onClick={() => {
                          setForm(baseline);
                          setErrors([]);
                        }}
                        className="rounded-md px-3 py-1.5 text-xs text-[var(--color-text-muted)]"
                      >
                        Reset
                      </button>
                    )}
                  </div>
                </div>
              )}
              {tab === "webhook" && (
                <WebhookSetupPanel
                  webhookUrl={selected.webhook_url}
                  secret={revealedSecret || selected.secret}
                  tradingPair={selected.trading_pair || form.trading_pair}
                  chartInterval={selected.chart_interval || form.chart_interval}
                  rotatePending={rotateMut.isPending}
                  onRotate={() =>
                    setConfirmAction({
                      kind: "rotate",
                      message:
                        "Rotate the webhook secret? TradingView will stop working until you paste the new URL.",
                    })
                  }
                />
              )}
            </div>
          </>
        )}
      </main>

      {showSaveConfirm && selected && (
        <SaveConfirmDialog
          diffs={diffs}
          isLive={isLive}
          pending={updateMut.isPending}
          onClose={() => setShowSaveConfirm(false)}
          onConfirm={() =>
            updateMut.mutate({ id: selected.strategy_id, body: formToPayload(form) })
          }
        />
      )}

      {confirmAction && (
        <ConfirmDialog
          title={
            confirmAction.kind === "delete"
              ? "Delete strategy"
              : confirmAction.kind === "rotate"
                ? "Rotate secret"
                : confirmAction.kind === "discard"
                  ? "Unsaved changes"
                  : "Confirm"
          }
          body={confirmAction.message}
          danger={confirmAction.kind === "delete" || confirmAction.kind === "discard"}
          confirmLabel={
            confirmAction.kind === "discard"
              ? "Discard"
              : confirmAction.kind === "delete"
                ? "Delete"
                : "Confirm"
          }
          pending={
            updateMut.isPending || deleteMut.isPending || rotateMut.isPending
          }
          onClose={() => {
            setPendingSelect(null);
            setConfirmAction(null);
          }}
          onConfirm={runConfirm}
        />
      )}
    </div>
  );
}
