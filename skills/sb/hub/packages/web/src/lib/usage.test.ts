import { describe, expect, it } from "vitest";
import type { UsageWindow } from "@sb-hub/contract";
import { WINDOW } from "./pace.ts";
import { usageOf3Days } from "./usage.ts";

const NOW = 1_800_000_000;
const w = (ago: number, used: number, busy: number, work: number, current = false): UsageWindow => ({ end: NOW - ago * 3600, used, busy_h: busy, queued_h: work, current });
const use = (accounts: Record<string, UsageWindow[]>) => ({ share: null, busy_h: 0, queued_h: 0, accounts: Object.entries(accounts).map(([name, windows]) => ({ name, windows })) });

describe("the last days of five-hour limits", () => {
  it("counts only what it shows: older windows are left out of the numbers too", () => {
    const u = usageOf3Days(use({ a: [w(100, 1, 5, 5), w(10, 0.4, 2, 4), w(5, 0.6, 1, 2)] }), NOW);
    expect(u?.rows[0]?.slots).toHaveLength(2);
    expect(u?.busy).toBeCloseTo(0.5);
    expect(u?.spent).toBeCloseTo(0.5);
  });
  it("leaves the running window out of what was spent, and counts one over its limit as full", () => {
    expect(usageOf3Days(use({ a: [w(5, 1.2, 5, 5), w(0, 0.1, 1, 1, true)] }), NOW)?.spent).toBe(1);
  });
  it("puts windows on one clock that starts with the first of them, in the page's order", () => {
    const u = usageOf3Days(use({ b: [w(0, 0.5, 5, 5)], a: [w(5, 0.5, 5, 5)] }), NOW, ["a", "b"]);
    expect(u?.rows.map((r) => [r.name, r.slots[0]?.left, r.slots[0]?.width])).toEqual([["a", 0, 0.5], ["b", 0.5, 0.5]]);
    expect((u?.to ?? 0) - (u?.from ?? 0)).toBe(2 * WINDOW);
    expect(u?.count).toBe(1);
  });
  it("leaves out an account that had nothing to do, and says nothing with no work at all", () => {
    expect(usageOf3Days(use({ a: [w(5, 0.5, 1, 2)], idle: [w(60, 0.3, 0, 0)] }), NOW)?.rows.map((r) => r.name)).toEqual(["a"]);
    expect(usageOf3Days(use({ idle: [w(5, 0.3, 0, 0)] }), NOW)).toBeNull();
    expect(usageOf3Days(use({}), NOW)).toBeNull();
  });
  it("ends now, not at the last window, and forgets what is older than three days", () => {
    const u = usageOf3Days(use({ a: [w(24, 0.5, 5, 5)] }), NOW);
    expect(u?.to).toBe(NOW);
    expect(u?.count).toBe(2);
    expect(usageOf3Days(use({ a: [w(6 * 24, 0.5, 5, 5)] }), NOW)).toBeNull();
  });
});
