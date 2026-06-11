import { useQuery } from "@tanstack/react-query";
import { Brain, X } from "lucide-react";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { api } from "@/lib/api";

function formatUpdatedAt(value: string): string {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

/**
 * Header button + modal showing the managed agent's Anthropic memory store
 * documents (playbooks.md, mistakes.md, regimes.md, ...). Rendered only for
 * claude-managed agents.
 */
export function AgentMemoryCard({ slug, agentKey }: { slug: string; agentKey: string }) {
  const [open, setOpen] = useState(false);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);

  const isManaged = agentKey.startsWith("claude-managed");

  const { data, isLoading } = useQuery({
    queryKey: ["agent-memory", slug],
    queryFn: () => api.getAgentMemory(slug),
    enabled: isManaged && open,
    refetchInterval: open ? 30000 : false,
  });

  useEffect(() => {
    if (!open) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        e.preventDefault();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open]);

  if (!isManaged) return null;

  const documents = data?.documents ?? [];
  const selected =
    documents.find((d) => d.path === selectedPath) ?? documents[0] ?? null;

  return (
    <>
      <button
        onClick={() => setOpen(true)}
        className="flex items-center gap-1.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 text-xs font-semibold text-[var(--color-text-muted)] transition-all hover:border-[var(--color-primary)]/50 hover:text-[var(--color-primary)]"
        title="Managed agent memory store"
      >
        <Brain className="h-3.5 w-3.5" />
        <span className="hidden sm:inline">Memory</span>
      </button>

      {open && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
          <div className="absolute inset-0 bg-black/60" onClick={() => setOpen(false)} />
          <div className="relative z-10 flex h-[85vh] w-[90vw] max-w-5xl flex-col rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] shadow-2xl">
            <div className="flex items-center justify-between border-b border-[var(--color-border)] px-6 py-3">
              <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]">
                <Brain className="h-4 w-4 text-violet-400" /> Agent Memory Store
              </h3>
              <button
                onClick={() => setOpen(false)}
                className="rounded p-1.5 text-[var(--color-text-muted)] hover:bg-[var(--color-surface-hover)] hover:text-[var(--color-text)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex min-h-0 flex-1">
              {/* Document list */}
              <div className="w-56 shrink-0 overflow-y-auto border-r border-[var(--color-border)] p-2">
                {isLoading ? (
                  <div className="p-3 text-xs text-[var(--color-text-muted)]">Loading…</div>
                ) : data && !data.available ? (
                  <div className="p-3 text-xs text-[var(--color-text-muted)]">
                    No memory store yet. It is created on the agent's first managed run.
                  </div>
                ) : documents.length === 0 ? (
                  <div className="p-3 text-xs text-[var(--color-text-muted)]">
                    Memory store is empty.
                  </div>
                ) : (
                  documents.map((doc) => {
                    const name = doc.path.split("/").pop() || doc.path;
                    const active = selected?.path === doc.path;
                    return (
                      <button
                        key={doc.path}
                        onClick={() => setSelectedPath(doc.path)}
                        className={`block w-full rounded px-3 py-2 text-left text-xs transition-colors ${
                          active
                            ? "bg-[var(--color-surface-hover)] font-semibold text-[var(--color-text)]"
                            : "text-[var(--color-text-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-text)]"
                        }`}
                      >
                        <div className="truncate font-mono">{name}</div>
                        {doc.updated_at && (
                          <div className="mt-0.5 text-[10px] opacity-70">
                            {formatUpdatedAt(doc.updated_at)}
                          </div>
                        )}
                      </button>
                    );
                  })
                )}
              </div>

              {/* Document content */}
              <div className="min-w-0 flex-1 overflow-y-auto p-6">
                {selected ? (
                  <>
                    <div className="mb-3 flex items-baseline justify-between gap-2">
                      <span className="font-mono text-xs text-[var(--color-text-muted)]">
                        {selected.path}
                      </span>
                      {selected.updated_at && (
                        <span className="text-[10px] text-[var(--color-text-muted)]">
                          updated {formatUpdatedAt(selected.updated_at)}
                        </span>
                      )}
                    </div>
                    <div className="prose prose-sm prose-invert max-w-none text-sm text-[var(--color-text)]">
                      <ReactMarkdown remarkPlugins={[remarkGfm]}>
                        {selected.content}
                      </ReactMarkdown>
                    </div>
                  </>
                ) : (
                  <div className="flex h-full items-center justify-center text-xs text-[var(--color-text-muted)]">
                    {isLoading ? "Loading memory store…" : "Select a document"}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
