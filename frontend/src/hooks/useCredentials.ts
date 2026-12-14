import { useQuery } from "@tanstack/react-query";

import { useServer } from "@/hooks/useServer";
import { api } from "@/lib/api";

export const KEYS_OVERLAY_EXEMPT_ROUTES = ["/routines", "/settings", "/webhooks"] as const;

export interface CredentialsQueryInput<T = unknown> {
  data: { credentials?: readonly T[] } | undefined;
  isLoading: boolean;
  isError: boolean;
}

export function deriveCredentialsState<T>({
  data,
  isLoading,
  isError: credsError,
}: CredentialsQueryInput<T>) {
  const credentials = data?.credentials ?? [];
  const hasKeys = credentials.length > 0;
  // A failed credentials request with nothing cached means "unknown / outage",
  // not "this account has no exchange keys" (upstream FU-02, 1567b46e).
  const isError = credsError && data === undefined;

  return { hasKeys, isLoading, isError, credentials };
}

export function shouldShowKeysOverlay({
  server,
  isLoading,
  isError,
  hasKeys,
  pathname,
}: {
  server: string | null | undefined;
  isLoading: boolean;
  isError: boolean;
  hasKeys: boolean;
  pathname: string;
}): boolean {
  return Boolean(
    server &&
      !isLoading &&
      !isError &&
      !hasKeys &&
      !KEYS_OVERLAY_EXEMPT_ROUTES.some((r) => pathname.startsWith(r)),
  );
}

export function useCredentials() {
  const { server } = useServer();

  const { data, isLoading, isError } = useQuery({
    queryKey: ["settings-credentials", server],
    queryFn: () => api.getCredentials(server!),
    enabled: !!server,
    staleTime: 30000,
  });

  return deriveCredentialsState({ data, isLoading, isError });
}
