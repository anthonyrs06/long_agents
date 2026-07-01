import { describe, expect, it } from "vitest";

import { parseJournal } from "./parse-agent";

function journalWith(decisions: string): string {
  return `## Summary\nStatus: running | PnL: $0.00 | Open: 0 executors\n\n## Decisions\n${decisions}\n\n## Ticks\n`;
}

describe("parseDecisions (via parseJournal)", () => {
  it("parses a normal decision with explicit tick", () => {
    const { decisions } = parseJournal(
      journalWith("- **#7** (14:30) Tick 7: FLAT -- chop gate"),
    );
    expect(decisions).toHaveLength(1);
    expect(decisions[0].tick).toBe(7);
    expect(decisions[0].isError).toBe(false);
  });

  it("recovers the tick from a 'Tick N:' prefix when written as #0", () => {
    const { decisions } = parseJournal(
      journalWith("- **#0** (15:00) Tick 49: FLAT -- regime gate: CHOP"),
    );
    expect(decisions[0].tick).toBe(49);
    expect(decisions[0].isError).toBe(false);
  });

  it("keeps tick 0 but not error when no prefix exists", () => {
    const { decisions } = parseJournal(
      journalWith("- **#0** (15:05) FLAT -- no prefix here"),
    );
    expect(decisions[0].tick).toBe(0);
    expect(decisions[0].isError).toBe(false);
  });

  it("flags explicit error entries", () => {
    const { decisions } = parseJournal(
      journalWith("- **error** (15:10) tick timed out"),
    );
    expect(decisions[0].isError).toBe(true);
    expect(decisions[0].action).toBe("ERROR: tick timed out");
  });
});
