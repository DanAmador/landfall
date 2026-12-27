import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { addLinks, State, type QueueItem, type Waits } from "@sb-hub/contract";
import { holds, holdsLine, type Holds } from "./holds.ts";

const NO_LINKS = { ticket: null, map: null, board: null, report: null, log: null };
const item = (key: string, waits?: [Waits["kind"], string | null, string?], more: Partial<QueueItem> = {}): QueueItem =>
  ({ key, kind: "ticket", agent: null, state: "queued", note: "", commit: null, tries: 0, started: null, ended: null, links: NO_LINKS, ...(waits && { waits: { kind: waits[0], with: waits[1], text: waits[2] ?? "why" } }), ...more }) as QueueItem;
const words = (h: Holds): string => holdsLine(h).map((p) => (typeof p === "string" ? p : `<${p.key}>`)).join("");

describe("holds", () => {
  it("gives the end and the count of every queued item of the hub's recorded state", () => {
    const file = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state.json"), "utf8")) as { body: object };
    const state = State.parse(addLinks("GET /api/state", file.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }));
    const h = holds(state.queue.items);
    const paused = { kind: "paused", text: "the queue is paused: nothing new starts" };
    expect(Object.fromEntries(h.ends)).toEqual({
      "repo/two#5": paused,
      "repo/two#6": paused,
      "repo/one#3": paused,
      "repo/one#2": paused,
      "job:aaaaaaaaaaaa:1": { kind: "free" },
      "job:tttttttttttt:1": { kind: "free" },
    });
    expect(h.groups).toEqual([{ end: paused, count: 4 }]);
    expect(h.total).toBe(6);
    expect(words(h)).toBe("4 of 6 tickets wait for the pause to end");
  });

  it("follows a chain to the ticket at its end, running or queued", () => {
    const h = holds([item("m#3", ["after", "m#2"]), item("m#2", ["files", "m#1"]), item("m#1", undefined, { state: "running" }), item("m#4", ["after", "m#5"]), item("m#5")]);
    expect(h.ends.get("m#3")).toEqual({ kind: "ticket", key: "m#1" });
    expect(h.ends.get("m#4")).toEqual({ kind: "ticket", key: "m#5" });
    expect(h.ends.get("m#5")).toEqual({ kind: "free" });
    expect(words(h)).toBe("2 of 4 tickets wait behind <m#1>");
  });

  it("counts a chain that ends at an account with that account, however its reasons read", () => {
    const h = holds([item("m#1", ["account", null, "a is full"]), item("m#2", ["after", "m#1"]), item("m#3", ["account", null, "b is full"])]);
    expect(h.groups).toEqual([{ end: { kind: "account", text: "a is full" }, count: 3 }]);
    expect(words(h)).toBe("3 of 3 tickets wait for an account: a is full");
  });

  it("says a pause", () => {
    expect(words(holds([item("m#1", ["paused", null])]))).toBe("1 of 1 ticket waits for the pause to end");
  });

  it("ends a loop at its first ticket, for the loop and what leads into it", () => {
    const h = holds([item("m#9", ["after", "m#2"]), item("m#1", ["after", "m#2"]), item("m#2", ["files", "m#1"])]);
    for (const key of ["m#9", "m#1", "m#2"]) expect(h.ends.get(key)).toEqual({ kind: "ticket", key: "m#1" });
    expect(words(h)).toBe("2 of 3 tickets wait behind <m#1>");
  });

  it("names the two biggest when under a third shares one end", () => {
    const h = holds([item("m#1", ["after", "x#1"]), item("m#2", ["after", "x#1"]), item("m#3", ["unity", null, "a window is open"]), ...[4, 5, 6, 7].map((n) => item(`m#${String(n)}`))]);
    expect(words(h)).toBe("2 of 7 tickets wait behind <x#1>; 1 waits for Unity: a window is open");
  });

  it("says when nothing is queued, or nothing holds what is", () => {
    expect(words(holds([]))).toBe("Nothing is queued.");
    expect(words(holds([item("m#1", undefined, { state: "done" })]))).toBe("Nothing is queued.");
    expect(words(holds([item("m#1"), item("m#2")]))).toBe("2 tickets are queued, and nothing holds them.");
  });
});
