import { readFileSync } from "node:fs";
import { join } from "node:path";
import { GoalRoute, type RouteNode } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { layoutRoute, queuedRouteWords, routeState, type RouteBox, type RouteFrame } from "./route.ts";

/** The route the hub itself wrote in its contract test: a goal with a blocker in its own map and one in another. */
const recorded = GoalRoute.parse((JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/route.json"), "utf8")) as { body: unknown }).body);

const node = (key: string): RouteNode => ({ key, map: key.split("#")[0] ?? "", num: Number(key.split("#")[1]), title: key, status: "open", blocked_by: [], state: "ready", reason: "ready", queued: false, item: null });
const holds = (f: RouteFrame, b: RouteBox): boolean => b.x >= f.x && b.y >= f.y && b.x + b.w <= f.x + f.w && b.y + b.h <= f.y + f.h;
const apart = (a: RouteFrame, b: RouteFrame): boolean => a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y;

function check(route: GoalRoute): ReturnType<typeof layoutRoute> {
  const l = layoutRoute(route, new Map(), []);
  const at = new Map(l.boxes.map((b) => [b.id, b]));
  for (const e of l.edges) expect((at.get(e.from)?.y ?? 0) + (at.get(e.from)?.h ?? 0)).toBeLessThanOrEqual(at.get(e.to)?.y ?? 0);
  for (const f of l.frames) for (const b of l.boxes) expect(holds(f, b)).toBe(b.node.map === f.map);
  for (const [i, f] of l.frames.entries()) for (const g of l.frames.slice(i + 1)) expect(apart(f, g)).toBe(true);
  return l;
}

describe("layoutRoute", () => {
  it("puts every blocker above what it blocks, the goal last, and frames the hub's two maps", () => {
    const l = check(recorded);
    expect(l.edges).toHaveLength(2);
    expect(l.frames.map((f) => f.title).sort()).toEqual(["four", "three"]);
    expect(new Set(l.frames.map((f) => f.hue)).size).toBe(2);
    const goal = l.boxes.find((b) => b.goal);
    expect(goal?.id).toBe("repo/four#9");
    expect(Math.max(...l.boxes.map((b) => b.y))).toBe(goal?.y);
  });

  it("keeps each map's boxes together when the route goes back and forth between maps", () => {
    const keys = ["p/a#1", "p/b#1", "p/a#2", "p/c#1", "p/b#2", "p/a#3"];
    const edges = [["p/a#1", "p/b#1"], ["p/b#1", "p/a#2"], ["p/c#1", "p/b#2"], ["p/a#2", "p/a#3"], ["p/b#2", "p/a#3"], ["p/a#1", "p/a#3"]].map(([from, to]) => ({ from: from ?? "", to: to ?? "" }));
    const l = check({ goal: "p/a#3", waves: [keys.map(node)], edges, cleared: 0, would_add: 6 });
    expect(l.frames).toHaveLength(3);
    expect(new Set(l.frames.map((f) => f.hue)).size).toBe(3);
  });

  it("gives two maps of different projects two colours", () => {
    const l = check({ goal: "b/y#1", waves: [[node("a/x#1")], [node("b/y#1")]], edges: [{ from: "a/x#1", to: "b/y#1" }], cleared: 0, would_add: 2 });
    expect(new Set(l.frames.map((f) => f.hue)).size).toBe(2);
  });

  it("gives a reference that names nothing a box and no frame", () => {
    const gone: RouteNode = { ...node("x#1"), key: "missing:gone", map: "", num: null, title: "gone", status: "missing", state: null, reason: null };
    const l = check({ goal: "p/a#1", waves: [[gone], [node("p/a#1")]], edges: [{ from: "missing:gone", to: "p/a#1" }], cleared: 0, would_add: 0 });
    expect(l.boxes).toHaveLength(2);
    expect(l.frames.map((f) => f.map)).toEqual(["p/a"]);
  });
});

describe("routeState", () => {
  it("colours the hub's own nodes by what runs or waits for them", () => {
    expect(recorded.waves.flat().map((n) => [n.key, routeState(n, true).state])).toEqual([["repo/three#10", "queued"], ["repo/four#11", "running"], ["repo/four#9", "can run"]]);
  });
});

describe("queuedRouteWords", () => {
  it("names each left-out ticket with its reason", () => {
    expect(queuedRouteWords({ added: ["a#1"], left_out: [{ key: "a#2", reason: "claimed" }] }, () => "Two")).toBe("Queued 1 ticket. Left out: Two (claimed).");
    expect(queuedRouteWords({ added: ["a#1", "a#2"], left_out: [] }, (k) => k)).toBe("Queued 2 tickets.");
  });
});
