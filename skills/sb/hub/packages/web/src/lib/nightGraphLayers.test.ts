import { describe, expect, it } from "vitest";
import { addLinks, State, type MapRoute, type QueueItem } from "@sb-hub/contract";
import recordedMap from "../../../contract/fixtures/map.json";
import recorded from "../../../contract/fixtures/state.json";
import { EVERYTHING } from "./board.ts";
import { chainOf } from "./layers.ts";
import { NODE_W } from "./map.ts";
import type { NightInput, TicketInfo } from "./nightGraph.ts";
import { HOUR_H, keptOf, LAYER_H, layerGraph, LOST_H, whoColour, type LayerGraph, type WorkInput } from "./nightGraphLayers.ts";

const T = new Date(2026, 10, 14, 21, 0, 0).getTime() / 1000;
const H = 3600;
const item = (key: string, state: QueueItem["state"], more: Record<string, unknown> = {}): QueueItem =>
  ({ key, kind: "ticket", agent: null, state, note: "", commit: null, tries: 0, started: null, ended: null, links: { ticket: null, map: null, board: null, report: null, log: null }, ...more });
const t = (title: string, after: string[] = []): TicketInfo => ({ title, after });
const info: NightInput["info"] = {
  maps: new Map([["alpha/one", "Map: the first"], ["alpha/two", "The second"], ["beta/x", "Elsewhere"]]),
  tickets: new Map([
    ["alpha/one#1", t("First")],
    ["alpha/one#2", t("Second", ["alpha/one#1"])],
    ["alpha/two#1", t("Third", ["alpha/one#2", "alpha/one#1"])],
    ["alpha/two#5", t("Alone")],
    ["beta/x#1", t("Across", ["alpha/one#1"])],
  ]),
};
const items = (): QueueItem[] => [
  item("alpha/two#1", "queued"),
  item("alpha/one#1", "done", { started: T, ended: T + H }),
  item("alpha/one#2", "running", { started: T + H }),
  item("alpha/two#5", "failed", { started: T, ended: T + H / 2 }),
  item("beta/x#1", "queued"),
];
const run = (its = items(), more: Partial<WorkInput> = {}) => layerGraph({ items: its, maps: ["alpha/one", "alpha/two", "beta/x"], info, scope: EVERYTHING, now: T + 2 * H, ...more });

describe("layerGraph", () => {
  const g = run();
  const box = (id: string, x = g) => x.boxes.find((b) => b.id === id);

  it("gives each project its steps, and the tickets nothing links a row of their own", () => {
    expect(g.steps.map((s) => [s.id, s.name])).toEqual([
      ["alpha:1", "Step 1"], ["alpha:2", "Step 2"], ["alpha:3", "Step 3"], ["alpha:loose", "No links"], ["beta:1", "Step 1"],
    ]);
    const y = (id: string): number => box(id)?.y ?? 0;
    expect(y("alpha/one#1")).toBeLessThan(y("alpha/one#2"));
    expect(y("alpha/one#2")).toBeLessThan(y("alpha/two#1"));
    expect(y("alpha/two#1")).toBeLessThan(y("alpha/two#5"));
  });

  it("tells the state and the minutes worked in words; a finished ticket with none kept says so", () => {
    const w = run(items(), { kept: new Map([["alpha/one#1", 65], ["alpha/two#1", 13]]) });
    expect(box("alpha/one#1", w)?.foot).toBe("Done · 1 h 5 min");
    expect(box("alpha/one#2", w)?.foot).toBe("Running · 1 h");
    expect(box("alpha/two#5", w)?.foot).toMatch(/ · time not kept$/);
    expect(box("beta/x#1", w)?.foot).toBe("Queued");
    // it waits again after a try that was cut short: what was worked still shows
    expect(box("alpha/two#1", w)?.foot).toBe("Queued · 13 min");
    expect(box("alpha/two#1", w)?.block).toBeCloseTo((13 / 60) * HOUR_H);
  });

  it("a ticket the run never started has no block and nothing missing", () => {
    expect(box("beta/x#1", run(items().map((i) => (i.key === "beta/x#1" ? { ...i, state: "skipped" as const, ended: T } : i))))).toMatchObject({ block: 0, work: { mins: null, lost: false } });
  });

  it("an account keeps its colour whatever else ran; chats and an unknown account have their own", () => {
    expect(["main", "spare", "old", "chat", null].map((w) => whoColour(w, ["main", "spare"], ["old", "spare"]))).toEqual(["var(--who-1)", "var(--who-2)", "var(--who-3)", "var(--who-chat)", "var(--who-none)"]);
  });

  it("draws only the arrows that say something new, and marks the ones that still hold a ticket back", () => {
    expect(g.edges.map((e) => [e.id, e.holds, e.across])).toEqual([
      ["alpha/one#1>alpha/one#2", false, false], ["alpha/one#2>alpha/two#1", true, false], ["alpha/one#1>beta/x#1", false, true],
    ]);
  });

  it("names a box's map where a project shows more than one", () => {
    expect(box("alpha/one#1")?.mapTitle).toBe("the first");
    expect(box("beta/x#1")?.mapTitle).toBe("");
  });

  it("moves nothing sideways when a ticket starts or ends, or the queue changes order; down only by the work above it", () => {
    const later = run([...items().map((i) => (i.key === "alpha/one#2" ? { ...i, state: "done" as const, ended: T + 2 * H } : i.key === "alpha/two#1" ? { ...i, state: "running" as const, started: T + 2 * H } : i))].reverse(), { now: T + 3 * H });
    expect(g.boxes.map((b) => [b.id, box(b.id, later)?.x, box(b.id, later)?.row])).toEqual(g.boxes.map((b) => [b.id, b.x, b.row]));
    // the second ticket worked an hour before the first look and has no minutes kept after it: its row lost that hour less the strip
    const moved = (id: string): number => (box(id, later)?.y ?? NaN) - (box(id)?.y ?? NaN);
    expect(["alpha/one#1", "alpha/one#2", "beta/x#1"].map(moved)).toEqual([0, 0, 0]);
    expect(moved("alpha/two#1")).toBeCloseTo(LOST_H - HOUR_H);
    expect(moved("alpha/two#5")).toBeCloseTo(LOST_H - HOUR_H + HOUR_H);
  });

  it("narrowed to one map draws only its tickets, a hidden map too, and names no map on its boxes", () => {
    const one = layerGraph({ items: items(), maps: ["alpha/one", "alpha/two", "beta/x"], info, scope: EVERYTHING, now: T + 2 * H, only: "alpha/two", hidden: new Set(["alpha/two"]) });
    expect(one.boxes.map((b) => b.id).sort()).toEqual(["alpha/two#1", "alpha/two#5"]);
    expect(one.edges).toEqual([]);
    expect(one.columns.map((c) => c.project)).toEqual(["alpha"]);
    expect(box("alpha/two#1", one)?.mapTitle).toBe("");
  });

  it("drops a hidden map with its arrows; its chip stays", () => {
    const h = run(items(), { hidden: new Set(["alpha/two"]) });
    expect(h.boxes.map((b) => b.map)).not.toContain("alpha/two");
    expect(h.edges.map((e) => e.to)).not.toContain("alpha/two#1");
    expect(h.frames.find((f) => f.map === "alpha/two")?.hidden).toBe(true);
  });
});

/** Every two things that would cover each other: a tag over a box, over another tag, or over the head of an arrow into a box. */
function covered(g: LayerGraph): string[] {
  interface Rect { id: string; x: number; y: number; w: number; h: number }
  const hits = (a: Rect, b: Rect): boolean => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  const boxes = g.boxes.map((b): Rect => ({ id: b.id, x: b.x, y: b.y, w: NODE_W, h: b.h }));
  const heads = g.edges.flatMap((e): Rect[] => {
    const end = e.points?.at(-1);
    return end === undefined ? [] : [{ id: `head of ${e.id}`, x: end.x - 6, y: end.y - 10, w: 12, h: 10 }];
  });
  return g.tags.flatMap((t, n) => [...boxes, ...heads, ...g.tags.slice(n + 1)].filter((o) => hits(t, o)).map((o) => `${t.id} over ${o.id}`));
}

describe("layerGraph's tags for other maps", () => {
  const links: NightInput["info"] = {
    maps: new Map([["game/level-editor", "Map: the editor"], ["game/physics", "Map: physics"], ["game/release", "Map: the release"], ["game/levels", "Map: levels"]]),
    tickets: new Map([
      ["game/levels#1", t("Read a level", ["game/level-editor#1", "game/physics#1"])],
      ["game/levels#2", t("Draw it", ["game/levels#1"])],
      ["game/levels#3", t("Only here", ["game/levels#1"])],
      ["game/release#1", t("Ship", ["game/levels#2"])],
      ["game/level-editor#1", t("Save a level")],
      ["game/physics#1", t("Fall")],
    ]),
  };
  const its = [...links.tickets.keys()].map((k) => item(k, "queued"));
  const open = (only: string) => layerGraph({ items: its, maps: [...links.maps.keys()], info: links, scope: EVERYTHING, now: T, only });
  const g = open("game/levels");

  it("gives a ticket with blockers in two other maps one tag naming both, and none to a ticket linked only inside its map", () => {
    const [from, ...more] = g.tags.filter((x) => x.ticket === "game/levels#1");
    expect(more).toEqual([]);
    expect(from).toMatchObject({ side: "from", name: "Level editor", more: 1, target: "game/level-editor#1", map: "game/level-editor", project: "game" });
    expect(from?.hover).toBe("Level editor: Save a level\nPhysics: Fall");
    expect(g.tags.filter((x) => x.ticket === "game/levels#3")).toEqual([]);
    expect(g.tags.filter((x) => x.ticket === "game/levels#2")).toMatchObject([{ side: "to", name: "Release", more: 0, target: "game/release#1" }]);
    expect(covered(g)).toEqual([]);
  });

  it("keeps every link of the run, so a path is followed through a map not drawn", () => {
    expect(chainOf(open("game/release").links, "game/release#1")).toContain("game/level-editor#1");
  });

  it("makes room for them, the tickets nothing links inside the map too", () => {
    const e = open("game/physics");
    const [box] = e.boxes;
    expect(e.tags).toMatchObject([{ side: "to", ticket: "game/physics#1", name: "Levels" }]);
    expect(e.steps.map((s) => s.name)).toEqual(["No links here"]);
    expect(e.columns[0]?.h).toBeGreaterThan((box?.y ?? 0) + (box?.h ?? NaN) + 8 + 20);
  });

  it("covers no box, tag or arrow's head with the hub's recorded queue, linked across its maps", () => {
    const real = recorded.body.queue.items as unknown as QueueItem[];
    const tickets = real.filter((i) => i.kind === "ticket").map((i) => i.key).sort();
    const [a = "", b = "", c = "", d = ""] = tickets;
    // the recorded queue's tickets wait for nothing: the links are added here, both ways across its two maps
    const linkedUp: NightInput["info"] = { maps: new Map(), tickets: new Map([[a, t("a")], [b, t("b", [a])], [c, t("c", [a, b])], [d, t("d", [b, c])]]) };
    const maps = [...new Set(tickets.map((k) => k.replace(/#\d+$/, "")))];
    expect(maps).toHaveLength(2);
    for (const only of maps) {
      const r = layerGraph({ items: real, maps, info: linkedUp, scope: EVERYTHING, now: T, only });
      expect(r.tags.length).toBeGreaterThan(0);
      expect(covered(r)).toEqual([]);
    }
  });
});

/** Each arrow that runs through a box, its title part or its block; an arrow only touches the two boxes it joins. */
function through(g: LayerGraph): string[] {
  const IN = 0.01;
  return g.edges.flatMap((e) => (e.points ?? []).slice(1).flatMap((q, n) => {
    const p = e.points?.[n] ?? q;
    const [l, r, t2, b2] = [Math.min(p.x, q.x), Math.max(p.x, q.x), Math.min(p.y, q.y), Math.max(p.y, q.y)];
    return g.boxes.filter((b) => l < b.x + NODE_W - IN && r > b.x + IN && t2 < b.y + b.h - IN && b2 > b.y + IN).map((b) => `${e.id} through ${b.id}`);
  }));
}

describe("the work below each ticket, on the hub's recorded queue and map (contract/fixtures: state.json, map.json)", () => {
  // as the page gets it: the server adds each item's links to what the hub said
  const real = State.parse(addLinks("GET /api/state", recorded.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} })).queue.items;
  const route = recordedMap.body as unknown as Pick<MapRoute, "map" | "tickets">;
  const tickets = real.filter((i) => i.kind === "ticket").map((i) => i.key).sort();
  const [a = "", b = "", c = "", d = ""] = tickets;
  const maps = [...new Set(tickets.map((k) => k.replace(/#\d+$/, "")))];
  // the recorded queue's tickets wait for nothing: here one leads to two, and the last waits for the first over a row
  const tied: NightInput["info"] = { maps: new Map(), tickets: new Map([[a, t("a")], [b, t("b", [a])], [c, t("c", [a])], [d, t("d", [b])]]) };
  const draw = (its = real, kept = keptOf([route])): LayerGraph => layerGraph({ items: its, maps, info: tied, scope: EVERYTHING, now: recorded.body.now, kept });
  /** The tickets below each other in the steps, and what every drawing must hold to. */
  const holds = (g: LayerGraph, kept: ReadonlyMap<string, number>): void => {
    for (const s of new Set(g.boxes.map((x) => `${x.project}:${String(x.row)}`))) expect(new Set(g.boxes.filter((x) => `${x.project}:${String(x.row)}` === s).map((x) => x.y)).size).toBe(1);
    for (const s of g.steps.filter((x) => !x.id.endsWith("loose"))) expect(g.boxes.some((x) => x.y === s.y)).toBe(true);
    for (const x of g.boxes) {
      expect([x.id, x.block]).toEqual([x.id, ((kept.get(x.id) ?? 0) / 60) * HOUR_H]);
      expect(x.h).toBe(LAYER_H + x.block);
    }
    expect(through(g)).toEqual([]);
    for (const e of g.edges) {
      const [from, to] = [g.boxes.find((x) => x.id === e.from), g.boxes.find((x) => x.id === e.to)];
      expect(e.points?.[0]?.y).toBeCloseTo((from?.y ?? NaN) + (from?.h ?? NaN));
      expect(e.points?.at(-1)?.y).toBe(to?.y);
    }
  };

  it("every box of a step has the same top, each block is its minutes at the one scale, and no arrow runs through a box", () => {
    const kept = keptOf([route]);
    expect(kept.get("repo/one#2")).toBe(12.5); // as the hub recorded it
    holds(draw(), kept);
    expect(draw().boxes.find((x) => x.id === "repo/one#2")?.block).toBeCloseTo(8.75);
    // the same tickets, one of nearly 7 hours beside one of 11 minutes
    const far = new Map([[a, 20], [b, 11], [c, 411], [d, 95]]);
    const g = draw(real, far);
    expect(g.edges.length).toBe(3);
    holds(g, far);
    expect(g.boxes.find((x) => x.id === d)?.y).toBeGreaterThan((g.boxes.find((x) => x.id === c)?.y ?? NaN) + LAYER_H + 411 * 0.7);
  });

  it("a queued ticket has no block; a finished one with no minutes kept has the hatched strip", () => {
    const none = new Map<string, number>();
    for (const x of draw(real, none).boxes) expect([x.item.state, x.block, x.work.lost]).toEqual(["queued", 0, false]);
    const g = draw(real.map((i) => (i.key === a ? { ...i, state: "done" as const } : i)), none);
    expect(g.boxes.find((x) => x.id === a)).toMatchObject({ block: LOST_H, work: { mins: null, lost: true } });
    expect(g.boxes.filter((x) => x.block > 0).map((x) => x.id)).toEqual([a]);
    expect(through(g)).toEqual([]);
  });
});
