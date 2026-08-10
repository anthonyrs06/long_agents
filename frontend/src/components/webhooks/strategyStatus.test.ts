import { describe, expect, it } from "vitest";

import { relativeTime, strategyStatus } from "./strategyStatus";

describe("strategyStatus", () => {
  it("LIVE when open executors exist", () => {
    expect(strategyStatus({ enabled: false, dry_run: true, open_executor_count: 2 })).toBe(
      "live",
    );
  });

  it("OFF when disabled and flat", () => {
    expect(strategyStatus({ enabled: false, dry_run: false, open_executor_count: 0 })).toBe(
      "off",
    );
  });

  it("DRY RUN when enabled dry_run", () => {
    expect(strategyStatus({ enabled: true, dry_run: true, open_executor_count: 0 })).toBe(
      "dry_run",
    );
  });

  it("ARMED when enabled live and flat", () => {
    expect(strategyStatus({ enabled: true, dry_run: false, open_executor_count: 0 })).toBe(
      "armed",
    );
  });
});

describe("relativeTime", () => {
  it("formats seconds", () => {
    const now = Date.parse("2026-07-15T12:00:30Z");
    expect(relativeTime("2026-07-15T12:00:00Z", now)).toBe("30s ago");
  });

  it("handles missing", () => {
    expect(relativeTime(null)).toBe("no alerts yet");
  });
});
