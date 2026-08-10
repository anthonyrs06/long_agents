import { describe, expect, it } from "vitest";

import { emptyForm } from "./StrategyForm";
import { diffStrategyForm, isFormDirty } from "./diffStrategyForm";

describe("diffStrategyForm", () => {
  it("reports margin and leverage changes", () => {
    const baseline = emptyForm("local");
    const current = { ...baseline, margin_quote: 1, leverage: 30 };
    const diffs = diffStrategyForm(baseline, current);
    expect(diffs).toEqual(
      expect.arrayContaining([
        { field: "Margin (USD)", from: "$10", to: "$1" },
        { field: "Leverage", from: "10x", to: "30x" },
      ]),
    );
    expect(isFormDirty(baseline, current)).toBe(true);
    expect(isFormDirty(baseline, baseline)).toBe(false);
  });
});
