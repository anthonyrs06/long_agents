import { useEffect, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { useCondorWebSocket } from "@/hooks/useWebSocket";
import {
  type AgentLiveEngine,
  type AgentLiveEvent,
  type AgentManagedState,
  api,
} from "@/lib/api";

const MAX_EVENTS = 400;

/**
 * Real-time agent observability: REST snapshot on load (engine status,
 * managed identity, buffered events), then live appends from the
 * agent_live:{slug} WS channel (dispatched into the ["agent-live", slug]
 * cache by useWebSocket.ts).
 */
export function useAgentLive(slug: string | undefined): {
  engine: AgentLiveEngine | null;
  managed: AgentManagedState | null;
  events: AgentLiveEvent[];
} {
  const queryClient = useQueryClient();

  const channels = useMemo(
    () => (slug ? [`agent_live:${slug}`] : []),
    [slug],
  );
  useCondorWebSocket(channels, slug ? "condor" : null);

  const { data: snapshot } = useQuery({
    queryKey: ["agent-live-snapshot", slug],
    queryFn: () => api.getAgentLive(slug!),
    enabled: !!slug,
    refetchInterval: 10000, // engine status + WS-gap fallback
  });

  // Merge snapshot events into the live event cache (dedupe by seq)
  useEffect(() => {
    if (!snapshot || !slug || snapshot.events.length === 0) return;
    queryClient.setQueryData(
      ["agent-live", slug],
      (old: AgentLiveEvent[] | undefined) => {
        const arr = old ?? [];
        const seen = new Set(arr.map((e) => e.seq));
        const merged = [...arr];
        for (const ev of snapshot.events) {
          if (!seen.has(ev.seq)) merged.push(ev);
        }
        merged.sort((a, b) => a.seq - b.seq);
        return merged.length > MAX_EVENTS ? merged.slice(-MAX_EVENTS) : merged;
      },
    );
  }, [snapshot, slug, queryClient]);

  const { data: events = [] } = useQuery<AgentLiveEvent[]>({
    queryKey: ["agent-live", slug],
    queryFn: () => [],
    enabled: !!slug,
    staleTime: Infinity,
    gcTime: 10 * 60 * 1000,
  });

  return {
    engine: snapshot?.engine ?? null,
    managed: snapshot?.managed ?? null,
    events,
  };
}
