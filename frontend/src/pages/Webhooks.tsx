import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Copy,
  Loader2,
  Plus,
  RefreshCw,
  Trash2,
  Webhook,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";

import {
  StrategyForm,
  emptyForm,
  formFromStrategy,
  formToPayload,
  validateForm,
  type StrategyFormState,
} from "@/components/webhooks/StrategyForm";
import { WebhookActivity } from "@/components/webhooks/WebhookActivity";
import { useServer } from "@/hooks/useServer";
import { api, type WebhookStrategyInfo } from "@/lib/api";

export function Webhooks() {
  const qc = useQueryClient();
  const { server } = useServer();
  const [editing, setEditing] = useState<WebhookStrategyInfo | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<StrategyFormState>(() => emptyForm(server || ""));
  const [errors, setErrors] = useState<string[]>([]);
  const [revealedSecret, setRevealedSecret] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["webhook-strategies"],
    queryFn: api.listWebhookStrategies,
  });

  const strategies = data?.strategies ?? [];

  useEffect(() => {
    if (creating && server && !form.server) {
      setForm((f) => ({ ...f, server }));
    }
  }, [creating, server, form.server]);

  const invalidate = () => qc.invalidateQueries({ queryKey: ["webhook-strategies"] });

  const createMut = useMutation({
    mutationFn: api.createWebhookStrategy,
    onSuccess: (res) => {
      invalidate();
      setRevealedSecret(res.secret || null);
      setToast("Strategy created — copy the secret now");
      setEditing(res);
      setCreating(false);
      setForm(formFromStrategy(res));
    },
    onError: (e: Error) => setErrors([e.message]),
  });

  const updateMut = useMutation({
    mutationFn: ({ id, body }: { id: string; body: ReturnType<typeof formToPayload> }) =>
      api.updateWebhookStrategy(id, body),
    onSuccess: (res) => {
      invalidate();
      setToast("Strategy saved");
      setEditing(res);
      if (res.secret) setRevealedSecret(res.secret);
      setForm(formFromStrategy(res));
    },
    onError: (e: Error) => setErrors([e.message]),
  });

  const deleteMut = useMutation({
    mutationFn: api.deleteWebhookStrategy,
    onSuccess: () => {
      invalidate();
      closeEditor();
      setToast("Strategy deleted");
    },
  });

  const rotateMut = useMutation({
    mutationFn: api.rotateWebhookSecret,
    onSuccess: (res) => {
      invalidate();
      setRevealedSecret(res.secret || null);
      setToast("Secret rotated — copy the new secret / URL into TradingView");
      setEditing(res);
      if (res) setForm(formFromStrategy(res));
    },
  });

  const closeEditor = () => {
    setCreating(false);
    setEditing(null);
    setErrors([]);
    setRevealedSecret(null);
    setForm(emptyForm(server || ""));
  };

  const openCreate = () => {
    setCreating(true);
    setEditing(null);
    setRevealedSecret(null);
    setErrors([]);
    setForm(emptyForm(server || ""));
  };

  const openEdit = (s: WebhookStrategyInfo) => {
    setCreating(false);
    setEditing(s);
    setRevealedSecret(s.secret || null);
    setErrors([]);
    setForm(formFromStrategy(s));
  };

  const submit = () => {
    const errs = validateForm(form);
    setErrors(errs);
    if (errs.length) return;
    const payload = formToPayload(form);
    if (creating) {
      createMut.mutate(payload);
    } else if (editing) {
      updateMut.mutate({ id: editing.strategy_id, body: payload });
    }
  };

  const showEditor = creating || !!editing;

  return (
    <div className="mx-auto max-w-4xl space-y-4 p-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-lg font-bold text-[var(--color-text)]">
            <Webhook className="h-5 w-5" />
            Webhooks
          </h1>
          <p className="text-sm text-[var(--color-text-muted)]">
            TradingView alerts → immediate position with TP, SL, and trailing stop
          </p>
        </div>
        {!showEditor && (
          <button
            onClick={openCreate}
            className="flex items-center gap-1.5 rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-white hover:bg-[var(--color-primary)]/80"
          >
            <Plus className="h-3.5 w-3.5" />
            Create strategy
          </button>
        )}
      </div>

      {toast && (
        <div className="flex items-center justify-between rounded-md border border-[var(--color-primary)]/30 bg-[var(--color-primary)]/10 px-3 py-2 text-sm">
          <span>{toast}</span>
          <button onClick={() => setToast(null)}>
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {showEditor ? (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-4">
          <div className="mb-4 flex items-center justify-between">
            <h2 className="text-sm font-semibold">
              {creating ? "New strategy" : `Edit ${editing?.strategy_id}`}
            </h2>
            <button
              onClick={closeEditor}
              className="rounded p-1 text-[var(--color-text-muted)] hover:bg-[var(--color-surface-hover)]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <StrategyForm
            form={form}
            setForm={setForm}
            isEdit={!creating}
            webhookUrl={editing?.webhook_url}
            sampleSecret={revealedSecret || editing?.secret || null}
          />

          {editing?.strategy_id && (
            <WebhookActivity
              strategyId={editing.strategy_id}
              controllerId={editing.controller_id}
              tradingPair={editing.trading_pair}
              dryRun={editing.dry_run ?? form.dry_run}
            />
          )}

          {errors.length > 0 && (
            <ul className="mt-3 space-y-1 text-xs text-[var(--color-red)]">
              {errors.map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          )}

          <div className="mt-4 flex flex-wrap gap-2">
            <button
              onClick={submit}
              disabled={createMut.isPending || updateMut.isPending}
              className="rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
            >
              {createMut.isPending || updateMut.isPending ? "Saving…" : creating ? "Create" : "Save"}
            </button>
            {!creating && editing && (
              <>
                <button
                  onClick={() => rotateMut.mutate(editing.strategy_id)}
                  className="flex items-center gap-1 rounded-md border border-[var(--color-border)] px-3 py-1.5 text-xs"
                >
                  <RefreshCw className="h-3 w-3" />
                  Rotate secret
                </button>
                <button
                  onClick={() => {
                    if (confirm(`Delete strategy ${editing.strategy_id}?`)) {
                      deleteMut.mutate(editing.strategy_id);
                    }
                  }}
                  className="flex items-center gap-1 rounded-md border border-[var(--color-red)]/40 px-3 py-1.5 text-xs text-[var(--color-red)]"
                >
                  <Trash2 className="h-3 w-3" />
                  Delete
                </button>
              </>
            )}
            <button
              onClick={closeEditor}
              className="rounded-md px-3 py-1.5 text-xs text-[var(--color-text-muted)]"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : isLoading ? (
        <div className="flex justify-center py-16 text-[var(--color-text-muted)]">
          <Loader2 className="h-5 w-5 animate-spin" />
        </div>
      ) : strategies.length === 0 ? (
        <div className="rounded-lg border border-dashed border-[var(--color-border)] px-6 py-16 text-center">
          <p className="text-sm text-[var(--color-text-muted)]">
            No webhook strategies yet. Create one, then paste the URL and secret into TradingView.
          </p>
          <button
            onClick={openCreate}
            className="mt-4 rounded-md bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-white"
          >
            Create strategy
          </button>
        </div>
      ) : (
        <div className="space-y-2">
          {strategies.map((s) => (
            <button
              key={s.strategy_id}
              onClick={() => openEdit(s)}
              className="flex w-full items-start justify-between gap-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-4 py-3 text-left transition-colors hover:bg-[var(--color-surface-hover)]"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-[var(--color-text)]">{s.name}</span>
                  <code className="text-[11px] text-[var(--color-text-muted)]">{s.strategy_id}</code>
                  {!s.enabled && (
                    <span className="rounded bg-[var(--color-text-muted)]/20 px-1.5 py-0.5 text-[10px]">
                      disabled
                    </span>
                  )}
                  {s.dry_run && (
                    <span className="rounded bg-[var(--color-primary)]/15 px-1.5 py-0.5 text-[10px] text-[var(--color-primary)]">
                      dry-run
                    </span>
                  )}
                </div>
                <p className="text-xs text-[var(--color-text-muted)]">
                  {s.trading_pair} · {s.connector_name} · TP {(s.take_profit * 100).toFixed(2)}% · SL{" "}
                  {(s.stop_loss * 100).toFixed(2)}% · trail{" "}
                  {(s.trailing_stop.activation_price * 100).toFixed(2)}/
                  {(s.trailing_stop.trailing_delta * 100).toFixed(2)}% · opposite{" "}
                  {s.on_opposite_signal}
                </p>
              </div>
              <span
                role="button"
                tabIndex={0}
                onClick={(e) => {
                  e.stopPropagation();
                  if (s.webhook_url) navigator.clipboard.writeText(s.webhook_url);
                }}
                className="shrink-0 rounded p-1.5 text-[var(--color-text-muted)] hover:bg-[var(--color-bg)] hover:text-[var(--color-primary)]"
                title="Copy webhook URL"
              >
                <Copy className="h-3.5 w-3.5" />
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
