import { describe, expect, it } from "vitest";

import { applyLiveExecutorSnapshot, isExecutorActive } from "./formatters";

describe("isExecutorActive", () => {
  it("treats running and active as live", () => {
    expect(isExecutorActive("running")).toBe(true);
    expect(isExecutorActive("RUNNING")).toBe(true);
    expect(isExecutorActive("active")).toBe(true);
    expect(isExecutorActive("shutting_down")).toBe(true);
  });

  it("treats terminated failed executors as not live", () => {
    expect(isExecutorActive("terminated")).toBe(false);
    expect(isExecutorActive("TERMINATED")).toBe(false);
    expect(isExecutorActive("failed")).toBe(false);
    expect(isExecutorActive("stopped")).toBe(false);
    expect(isExecutorActive("running", false)).toBe(false);
  });
});

describe("applyLiveExecutorSnapshot", () => {
  it("replaces the first page and marks missing actives terminated", () => {
    const pages = [
      {
        executors: [
          { id: "AE8g9jm2", status: "running" },
          { id: "keep-me", status: "running" },
        ],
      },
      { executors: [{ id: "DRKSgmox", status: "running" }] },
    ];
    const next = applyLiveExecutorSnapshot(pages, [{ id: "keep-me", status: "running" }], 50);
    expect(next[0].executors.map((e) => e.id)).toEqual(["keep-me"]);
    expect(next[1].executors[0]).toEqual({ id: "DRKSgmox", status: "terminated" });
  });
});
