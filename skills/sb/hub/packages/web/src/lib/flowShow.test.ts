/** Which maps the flow opens on, from the hub's recorded night. */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { State, addLinks, type QueueItem } from "@sb-hub/contract";
import { flowPick } from "./flowShow.ts";

const ctx = { exists: () => false, real: (p: string) => p, findTicket: () => null, runs: {} };
const read = State.parse(addLinks("GET /api/state", JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/night/state.json"), "utf8")), ctx));
const base = read.queue.items.find((i) => i.kind === "ticket");
const on = (key: string, state: QueueItem["state"]): QueueItem => {
  if (base === undefined) throw new Error("the recorded night has no ticket");
  return { ...base, key, state };
};
const sizes = (items: QueueItem[]): number[] => { const { maps } = flowPick(items, ""); return [maps.work.size, maps.left.size, maps.all.size]; };

describe("which maps the flow shows", () => {
  const items = [on("p/a#1", "done"), on("p/b#1", "running"), on("p/b#2", "done"), on("p/c#1", "queued"), on("p/d#1", "review"), on("p/e#1", "failed")];
  it("opens on the maps at work: a worker, the checks or the review has a ticket", () => {
    expect(flowPick(items, "").show).toBe("work");
    expect([...flowPick(items, "").maps.work]).toEqual(["p/b", "p/d"]);
    expect(sizes(items)).toEqual([2, 4, 5]);
  });
  it("with nothing at work opens on what is not done, and with all done on everything", () => {
    expect(flowPick([on("p/a#1", "done"), on("p/c#1", "queued")], "").show).toBe("left");
    expect(flowPick([on("p/a#1", "done")], "").show).toBe("all");
  });
  it("keeps the choice asked for, but never shows an empty one", () => {
    expect(flowPick(items, "all").show).toBe("all");
    expect(flowPick([on("p/a#1", "done")], "work").show).toBe("all");
  });
});
