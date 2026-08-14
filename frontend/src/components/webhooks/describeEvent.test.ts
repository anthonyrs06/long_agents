import { describe, expect, it } from "vitest";

import { describeEvent, statusBadge } from "./WebhookActivity";
import type { WebhookTradeEvent } from "@/lib/api";

function alert(state: string, extras: Partial<WebhookTradeEvent> = {}): WebhookTradeEvent {
  return { event: "alert", state, status: state, ...extras };
}

describe("describeEvent alert lifecycle", () => {
  it.each([
    ["accepted", "Alert accepted"],
    ["processing", "Alert processing"],
    ["submitted", "Alert submitted"],
    ["executed", "Alert executed"],
    ["retry_wait", "Alert waiting to retry"],
    ["dead_letter", "Alert dead-lettered"],
    ["rejected", "Alert rejected"],
    ["reconcile_required", "Alert needs reconcile"],
  ] as const)("describes state %s", (state, title) => {
    expect(describeEvent(alert(state)).title).toBe(title);
  });

  it("includes terminal_error in detail when present", () => {
    const { detail } = describeEvent(alert("dead_letter", { terminal_error: "hb timeout" }));
    expect(detail).toContain("hb timeout");
  });

  it("describes cooldown skip for a would-be flip", () => {
    const { title, detail } = describeEvent({
      event: "cooldown",
      would_have: "flip",
      retry_after_sec: 120,
    });
    expect(title).toBe("Cooldown");
    expect(detail).toContain("flip");
    expect(detail).toContain("120");
  });
});

describe("statusBadge alert states", () => {
  it.each([
    ["accepted", "accepted"],
    ["processing", "processing"],
    ["submitted", "submitted"],
    ["executed", "executed"],
    ["retry_wait", "retry"],
    ["dead_letter", "dead letter"],
    ["rejected", "rejected"],
    ["reconcile_required", "reconcile"],
  ] as const)("badges %s", (state, label) => {
    const badge = statusBadge(alert(state));
    expect(badge).not.toBeNull();
    expect(badge!.label).toBe(label);
  });
});
