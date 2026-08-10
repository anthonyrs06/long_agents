import { AlertTriangle } from "lucide-react";

import type { FormDiff } from "@/components/webhooks/diffStrategyForm";

export function SaveConfirmDialog({
  diffs,
  isLive,
  pending,
  onConfirm,
  onClose,
}: {
  diffs: FormDiff[];
  isLive: boolean;
  pending?: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <>
      <div className="fixed inset-0 z-40 bg-black/40" onClick={onClose} />
      <div className="fixed left-1/2 top-1/2 z-50 w-[min(440px,92vw)] -translate-x-1/2 -translate-y-1/2 rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-5 shadow-xl">
        <h2 className="mb-2 text-sm font-semibold">Confirm changes</h2>
        <p className="mb-3 text-xs text-[var(--color-text-muted)]">
          Review what will be saved. These settings apply to the next TradingView alert.
        </p>
        <ul className="mb-3 max-h-48 space-y-1.5 overflow-y-auto rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-xs">
          {diffs.map((d) => (
            <li key={d.field}>
              <span className="text-[var(--color-text-muted)]">{d.field}:</span>{" "}
              <span className="tabular-nums line-through opacity-70">{d.from}</span>
              {" → "}
              <span className="font-medium tabular-nums text-[var(--color-text)]">{d.to}</span>
            </li>
          ))}
        </ul>
        {isLive && (
          <div className="mb-4 flex gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <p>
              A position is open. Current executor barriers stay as-is; sizing and risk changes apply
              to the <strong>next</strong> alert unless you stop the executor.
            </p>
          </div>
        )}
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-md px-3 py-1.5 text-sm text-[var(--color-text-muted)]"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={pending || diffs.length === 0}
            className="rounded-md bg-[var(--color-primary)] px-4 py-1.5 text-sm font-medium text-white disabled:opacity-40"
          >
            {pending ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </>
  );
}

export function ConfirmDialog({
  title,
  body,
  confirmLabel = "Confirm",
  danger,
  pending,
  onConfirm,
  onClose,
}: {
  title: string;
  body: string;
  confirmLabel?: string;
  danger?: boolean;
  pending?: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <>
      <div className="fixed inset-0 z-40 bg-black/40" onClick={onClose} />
      <div className="fixed left-1/2 top-1/2 z-50 w-[min(400px,92vw)] -translate-x-1/2 -translate-y-1/2 rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-5 shadow-xl">
        <h2 className="mb-2 text-sm font-semibold">{title}</h2>
        <p className="mb-4 text-xs text-[var(--color-text-muted)]">{body}</p>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-md px-3 py-1.5 text-sm text-[var(--color-text-muted)]"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={pending}
            className={`rounded-md px-4 py-1.5 text-sm font-medium text-white disabled:opacity-40 ${
              danger ? "bg-[var(--color-red)]" : "bg-[var(--color-primary)]"
            }`}
          >
            {pending ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </>
  );
}
