/** The route view's data: a goal ticket and everything it still needs, laid out top to bottom with a frame per map. Pure: no React, no DOM. */
import dagre from "@dagrejs/dagre";
import type { GoalRoute, RouteAnswer, RouteNode, TicketRow } from "@sb-hub/contract";
import { plural, projOf } from "./board.ts";
import { MAP_STATE_WORDS, mapState, NODE_H, NODE_W, type MapState } from "./map.ts";
import { HUES, JOB_HUE } from "./nightGraph.ts";

/** Room a frame keeps around its boxes, and above them for the map's name. */
export const FRAME_PAD = 12;
export const FRAME_HEAD = 38;

export interface RouteBox {
  /** `<map>#<num>`, or `missing:<ref>` for a reference that names nothing. */
  id: string;
  node: RouteNode;
  goal: boolean;
  state: MapState;
  words: string;
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface RouteFrame {
  map: string;
  title: string;
  hue: string;
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface RouteEdge {
  id: string;
  from: string;
  to: string;
}
export interface RouteLayout {
  boxes: RouteBox[];
  frames: RouteFrame[];
  edges: RouteEdge[];
}

/** A node's colour and words, from what runs or waits for it now. */
export function routeState(n: RouteNode, hasChecks: boolean): { state: MapState; words: string } {
  const say = (state: MapState, words = MAP_STATE_WORDS[state]): { state: MapState; words: string } => ({ state, words });
  if (n.status === "missing") return say("not ready", "Names no ticket");
  if (n.item === "running" || n.item === "checking" || n.item === "landing" || n.item === "review") return say("running");
  if (n.item === "landed") return say("done", "Landed");
  if (n.item === "asks" || n.status === "waits for the owner") return say("decision");
  return say(
    mapState({ state: n.state ?? "ready", status: n.status === "claimed" ? "claimed" : "open", place: n.queued ? 1 : null }, hasChecks, n.reason ?? ""),
  );
}

/**
 * Each map's colour: the run graph's (by its place among its project's maps, the queue's first). Two maps of different
 * projects would share one there, so the later one takes the next colour no frame has yet.
 */
function huesOf(maps: readonly string[], order: readonly string[]): ReadonlyMap<string, string> {
  const out = new Map<string, string>();
  const taken = new Set<string>();
  for (const map of maps) {
    const own = Math.max(0, order.filter((o) => projOf(o) === projOf(map)).indexOf(map));
    const tries = HUES.map((_, k) => HUES[(own + k) % HUES.length] ?? JOB_HUE);
    const hue = tries.find((h) => !taken.has(h)) ?? tries[0] ?? JOB_HUE;
    taken.add(hue);
    out.set(map, hue);
  }
  return out;
}

/**
 * Every node of the route in layers, blockers above what they block, the goal last. Dagre's compound layout keeps each
 * map's boxes together, so the frames around them do not overlap. `rows` are the open tickets (the map's title and the
 * ticket's checks), `queueMaps` the queue's maps in order (the colours).
 */
export function layoutRoute(route: GoalRoute, rows: ReadonlyMap<string, TicketRow>, queueMaps: readonly string[]): RouteLayout {
  const all = route.waves.flat();
  const known = new Set(all.map((n) => n.key));
  const edges = route.edges.filter((e) => known.has(e.from) && known.has(e.to) && e.from !== e.to).map((e) => ({ id: `${e.from}>${e.to}`, ...e }));
  const maps = [...new Set(all.map((n) => n.map).filter((m) => m !== ""))];
  const g = new dagre.graphlib.Graph({ compound: true });
  g.setGraph({ rankdir: "TB", nodesep: 40, ranksep: 64, marginx: 16, marginy: 40 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const m of maps) g.setNode(`frame:${m}`, {});
  for (const n of all) {
    g.setNode(n.key, { width: NODE_W, height: NODE_H });
    if (n.map !== "") g.setParent(n.key, `frame:${n.map}`);
  }
  for (const e of edges) g.setEdge(e.from, e.to);
  dagre.layout(g);
  const boxes = all.map((n): RouteBox => {
    const at = g.node(n.key) as { x: number; y: number };
    const row = rows.get(n.key);
    return { id: n.key, node: n, goal: n.key === route.goal, ...routeState(n, row === undefined || row.checks.length > 0), x: Math.round(at.x - NODE_W / 2), y: Math.round(at.y - NODE_H / 2), w: NODE_W, h: NODE_H };
  });
  const hues = huesOf(maps, [...new Set([...queueMaps, ...maps])]);
  const frames = maps.map((map): RouteFrame => {
    const its = boxes.filter((b) => b.node.map === map);
    const x = Math.min(...its.map((b) => b.x)) - FRAME_PAD;
    const y = Math.min(...its.map((b) => b.y)) - FRAME_HEAD;
    const title = its.map((b) => rows.get(b.id)?.map_title).find((t) => t !== undefined) ?? map.split("/").pop() ?? map;
    return { map, title, hue: hues.get(map) ?? JOB_HUE, x, y, w: Math.max(...its.map((b) => b.x + b.w)) + FRAME_PAD - x, h: Math.max(...its.map((b) => b.y + b.h)) + FRAME_PAD - y };
  });
  return { boxes, frames, edges };
}

export const queueButtonWords = (n: number): string => `Queue ${plural(n, "ticket")}`;

/** The toast after 'Queue N tickets': how many went in, and each one left out with its reason. */
export function queuedRouteWords(a: Pick<RouteAnswer<"POST /api/queue/route">, "added" | "left_out">, titleOf: (key: string) => string): string {
  const out = a.left_out.map((l) => `${titleOf(l.key)} (${l.reason})`);
  return `Queued ${plural(a.added.length, "ticket")}.${out.length > 0 ? ` Left out: ${out.join("; ")}.` : ""}`;
}
