/**
 * "No keys" versus "could not ask" (FU-02).
 *
 * Ported from upstream hummingbot/condor commit 1567b46e.
 */

import { describe, expect, it } from "vitest";

import { deriveCredentialsState, shouldShowKeysOverlay } from "./useCredentials";

describe("deriveCredentialsState", () => {
  it("reports an error, not an empty account, when the credentials request fails with no cache", () => {
    const state = deriveCredentialsState({
      data: undefined,
      isLoading: false,
      isError: true,
    });

    expect(state.isLoading).toBe(false);
    expect(state.isError).toBe(true);
    expect(state.hasKeys).toBe(false);
  });

  it("reports no keys, and no error, when the server answered with none", () => {
    const state = deriveCredentialsState({
      data: { credentials: [] },
      isLoading: false,
      isError: false,
    });

    expect(state.isLoading).toBe(false);
    expect(state.isError).toBe(false);
    expect(state.hasKeys).toBe(false);
  });

  it("keeps the last known keys when a refetch fails", () => {
    const state = deriveCredentialsState({
      data: { credentials: ["hyperliquid_perpetual"] },
      isLoading: false,
      isError: true,
    });

    expect(state.hasKeys).toBe(true);
    expect(state.isError).toBe(false);
  });
});

describe("shouldShowKeysOverlay", () => {
  it("hides the overlay when the credentials request errored", () => {
    expect(
      shouldShowKeysOverlay({
        server: "local",
        isLoading: false,
        isError: true,
        hasKeys: false,
        pathname: "/portfolio",
      }),
    ).toBe(false);
  });

  it("shows the overlay when the server answered with zero keys on a gated route", () => {
    expect(
      shouldShowKeysOverlay({
        server: "local",
        isLoading: false,
        isError: false,
        hasKeys: false,
        pathname: "/portfolio",
      }),
    ).toBe(true);
  });

  it("stays hidden on exempt routes including /webhooks", () => {
    for (const pathname of ["/webhooks", "/webhooks/1h_TT_hook", "/settings", "/routines"]) {
      expect(
        shouldShowKeysOverlay({
          server: "local",
          isLoading: false,
          isError: false,
          hasKeys: false,
          pathname,
        }),
      ).toBe(false);
    }
  });
});
