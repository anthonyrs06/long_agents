import { describe, expect, it } from "vitest";

import { barrierPreview, emptyForm } from "./StrategyForm";

describe("barrierPreview", () => {
  it("converts margin ROI % to dollars and HB price%", () => {
    // 20% of $1 at 20× → $0.20 ≈ 1% price
    const p = barrierPreview(20, 1, 20);
    expect(p.dollars).toBeCloseTo(0.2);
    expect(p.pricePct).toBeCloseTo(1);
  });

  it("uses leverage 1 floor for price%", () => {
    const p = barrierPreview(10, 5, 0);
    expect(p.dollars).toBeCloseTo(0.5);
    expect(p.pricePct).toBeCloseTo(10);
  });
});

describe("emptyForm defaults", () => {
  it("uses margin-ROI scale aligned with live webhook YAMLs", () => {
    const f = emptyForm("local");
    expect(f.take_profit_pct).toBe(20);
    expect(f.stop_loss_pct).toBe(40);
    expect(f.trailing_activation_pct).toBe(10);
    expect(f.trailing_delta_pct).toBe(2.5);
    expect(f.leverage).toBe(20);
  });
});
