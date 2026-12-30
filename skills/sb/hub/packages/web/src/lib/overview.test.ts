import type { QueueItem } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { overviewOf } from "./overview.ts";

const item = (key: string, state: QueueItem["state"], more: object = {}): QueueItem =>
  ({ key, kind: "ticket", state, note: "", commit: null, tries: 0, started: null, ended: null, agent: null, ...more }) as unknown as QueueItem;
const title = (i: QueueItem): string => `T ${i.key}`;

describe("overviewOf", () => {
  it("counts each ticket once, at one stage, and leaves the hub's jobs out", () => {
    const o = overviewOf([
      item("a/x#1", "done"), item("a/x#2", "running"), item("a/x#3", "asks"), item("a/x#4", "checking"), item("a/x#5", "recheck"),
      item("a/x#6", "queued"), item("a/x#7", "failed"), item("a/x#8", "skipped"), item("job:1", "queued", { kind: "job" }),
    ], title);
    expect(o.counts).toEqual({ queued: 1, working: 2, checks: 1, waiting: 1, done: 1, stopped: 2 });
    expect(o.tracks).toHaveLength(1);
  });

  it("draws a track from finished to still to come, and puts the maps at work first and the finished ones last", () => {
    const o = overviewOf([
      item("a/over#1", "done"), item("a/line#1", "queued"), item("a/busy#1", "queued"), item("a/busy#2", "done"), item("a/busy#3", "running", { started: 50 }),
    ], title);
    expect(o.tracks.map((t) => t.map)).toEqual(["a/busy", "a/line", "a/over"]);
    expect(o.tracks[0]?.stops.map((s) => s.key)).toEqual(["a/busy#2", "a/busy#3", "a/busy#1"]);
    expect(o.tracks[0]?.working).toMatchObject([{ key: "a/busy#3", title: "T a/busy#3", words: "running", since: 50 }]);
  });

  it("names the map that holds one back only when every ticket left waits for that map", () => {
    const after = (key: string): object => ({ waits: { kind: "after", with: key, text: "" } });
    const held = (items: QueueItem[]): string | undefined => overviewOf(items, title).tracks.find((t) => t.map === "a/b")?.heldBy;
    expect(held([item("a/b#1", "done"), item("a/b#2", "queued", after("a/c#9")), item("a/b#3", "queued", after("a/b#2"))])).toBe("a/c");
    expect(held([item("a/b#2", "queued", after("a/c#9")), item("a/b#3", "queued")])).toBe("");
    expect(held([item("a/b#2", "queued", after("a/c#9")), item("a/b#3", "running")])).toBe("");
    expect(held([item("a/b#1", "done")])).toBe("");
  });
});
