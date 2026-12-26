/**
 * The run's graph by steps, the default layout: a frame per project, and in it a row per step. Step 1 waits for no
 * other ticket of the run, each next step for the one above it (lib/layers.ts places the boxes and the arrows).
 * Tickets nothing links stand apart below. A box is a title part of one size, its top on its step's line, and below it
 * a block as deep as the minutes worked on the ticket, at one scale for every map; a row is as deep as its deepest box,
 * and what comes below moves down for it. In one opened map a ticket linked to another map's wears a tag that names it:
 * above the box for what it waits for, below for what waits for it, and its row makes the room. Pure: no React, no DOM.
 */
import type { MapRoute, QueueItem } from "@sb-hub/contract";
import { CHAT_RUNNER, itemMapKey } from "./board.ts";
import { workerOf } from "./crew.ts";
import { directLinks, layoutLayers, type Link, type Point } from "./layers.ts";
import { NODE_W } from "./map.ts";
import { cardsOf, COL_GAP, countsLine, footOf, GAP, HEAD, JOBS, phaseOf, projectOf, tally, took, type NightBox, type NightFrame, type NightInput, type NightMemo } from "./nightGraph.ts";
import { workedMinutes } from "./work.ts";

/** A box's title part: two lines of title, its state and minutes, who worked on it, what it does now. */
export const LAYER_H = 96;
/** How deep an hour of work is, in every map; no block is cut off. */
export const HOUR_H = 42;
/** The strip below a ticket that ran with no minutes kept. */
export const LOST_H = 6;
/** The room at a frame's left for its steps' names. */
export const STEP_W = 96;
const STEP_H = 20;
/** A frame's room around what it holds. */
export const PAD = 16;
/** Between the last step and the tickets nothing links. */
export const APART = 40;
/** A project of single tickets only: how many side by side. */
const LOOSE_ACROSS = 4;
export const TAG_H = 20;
/** A tag above its box is within the box's width; one below starts right of the arrow that leaves the box, and reaches into the gap between two boxes. */
export const TAG_FROM_W = 180;
export const TAG_TO_W = 112;
/** How far above its box a tag starts, leaving the heads of the arrows into the box clear; and how far below. */
export const TAG_UP = 36;
export const TAG_DOWN = 8;
/** How far right of its box's middle a tag below it starts. */
export const TAG_ASIDE = 12;
/** What a row adds above and below itself for its tags. */
const TAG_TOP = TAG_UP;
const TAG_FOOT = TAG_DOWN + TAG_H + 2;

/** What was worked on a ticket. */
export interface Work {
  /** Minutes, a running try's so far too; null when none is known. */
  mins: number | null;
  /** It ran, and no minutes of it were kept. */
  lost: boolean;
  /** The account of its newest try (CHAT_RUNNER: the owner's chats) and the model; null when not known. */
  who: string | null;
  model: string | null;
}
export interface LayerBox extends NightBox {
  /** Its map's name; "" when the frame shows one map only. */
  mapTitle: string;
  work: Work;
  /** The part of `h` that is its block, below LAYER_H. */
  block: number;
}
export interface LayerStep {
  id: string;
  /** "Step 3", or "No links" for the tickets nothing links. */
  name: string;
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface LayerFrame {
  project: string;
  x: number;
  w: number;
  h: number;
  ids: string[];
}
export interface LayerEdge {
  id: string;
  from: string;
  to: string;
  /** From one project's frame to another's. */
  across: boolean;
  /** The way it takes; none for one across frames. */
  points: Point[] | null;
  /** What it comes from is not done: the ticket it points at still waits. */
  holds: boolean;
}
/** A ticket's link to other maps: "From Level editor +2". */
export interface LayerTag {
  id: string;
  side: "from" | "to";
  /** The box it hangs on. */
  ticket: string;
  /** The first of the maps, by its short name, and how many maps more. */
  name: string;
  more: number;
  /** Every linked ticket, a line per map. */
  hover: string;
  /** What a click opens: the first linked ticket, its map's card (groupOf) and its project. */
  target: string;
  map: string;
  project: string;
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface LayerGraph {
  frames: NightFrame[];
  columns: LayerFrame[];
  steps: LayerStep[];
  boxes: LayerBox[];
  edges: LayerEdge[];
  /** Only in an opened map. */
  tags: LayerTag[];
  /** Every link of the run, those through maps not drawn too: what a picked ticket's path is counted on. */
  links: Link[];
  line: string;
  memo: NightMemo;
}

export const collator = new Intl.Collator("en", { numeric: true });

/** The card a ticket belongs to on the maps layer: its map, or its project's jobs. */
export const groupOf = (i: QueueItem): string => (i.kind === "job" ? `jobs:${projectOf(i)}` : itemMapKey(i));

/** A map's short name: "Home page" for sb-workflow/home-page. */
export const nameOf = (map: string): string => {
  const s = (map.split("/").pop() ?? map).replaceAll("-", " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

/** The minutes on each ticket's note (`run_minutes`), by key. */
export const keptOf = (routes: readonly (Pick<MapRoute, "map" | "tickets"> | undefined)[]): Map<string, number> =>
  new Map(routes.flatMap((m) => (m?.tickets ?? []).flatMap((t): [string, number][] => (t.run_minutes == null ? [] : [[`${m?.map ?? ""}#${String(t.num)}`, t.run_minutes]]))));

/** A ticket still in the queue keeps the minutes of an earlier try; one that never started has none to miss. */
export function workOf(i: QueueItem, kept: ReadonlyMap<string, number> | undefined, now: number): Work {
  const mins = workedMinutes({ run_minutes: kept?.get(i.key) ?? null }, i, now);
  const by = workerOf(i, now);
  return {
    mins, lost: mins === null && phaseOf(i) === "ran" && (i.state !== "skipped" || i.started != null),
    who: by?.name ?? i.spend?.account ?? null, model: by?.model ?? i.spend?.model ?? null,
  };
}

/** How many account colours index.css has (--who-1 on). */
const WHO_COLOURS = 8;
/** An account's colour, by its place among the installed ones, so it is the same in every map; one no longer installed comes after them. */
export function whoColour(who: string | null, installed: readonly string[], gone: readonly string[]): string {
  if (who === null) return "var(--who-none)";
  if (who === CHAT_RUNNER) return "var(--who-chat)";
  const at = [...installed, ...gone.filter((g) => !installed.includes(g))].indexOf(who);
  return `var(--who-${String((Math.max(0, at) % WHO_COLOURS) + 1)})`;
}

export interface WorkInput extends NightInput {
  /** keptOf the run's maps. */
  kept?: ReadonlyMap<string, number> | undefined;
}
export interface LayerInput extends WorkInput {
  /** The one map opened from its card (groupOf): only its tickets are drawn, hidden or not. */
  only?: string | undefined;
}

export function layerGraph(input: LayerInput): LayerGraph {
  const { only } = input;
  const { all, after, scoped, mapOrder, cardOf, frames, shown: every } = cardsOf(input);
  const shown = only === undefined ? every : scoped.filter((i) => groupOf(i) === only);
  const now = input.now ?? Date.now() / 1000;
  const works = new Map(shown.map((i) => [i.key, workOf(i, input.kept, now)]));
  const blockOf = (k: string): number => {
    const w = works.get(k);
    return w?.mins != null ? (w.mins / 60) * HOUR_H : w?.lost === true ? LOST_H : 0;
  };

  const keys = new Set(shown.map((i) => i.key));
  const links = directLinks([...shown].sort((a, b) => collator.compare(a.key, b.key)).flatMap((i) => after(i.key).filter((a) => keys.has(a)).map((a): Link => [a, i.key])));
  const linked = new Set(links.flat());
  const byKey = new Map(shown.map((i) => [i.key, i]));
  const over = (k: string): boolean => byKey.get(k)?.state === "done";

  const cols = [...new Set([...(input.prev?.cols ?? []), ...mapOrder.map((m) => m.split("/")[0] ?? m), ...shown.map(projectOf)])];
  const columns: LayerFrame[] = [];
  const steps: LayerStep[] = [];
  const boxes: LayerBox[] = [];
  const edges: LayerEdge[] = [];
  // what links each drawn ticket to other maps, over the whole run, hidden maps too
  const runLinks = all.flatMap((i) => after(i.key).map((a): Link => [a, i.key]));
  const everyByKey = new Map(all.map((i) => [i.key, i]));
  const mapIndex = (i: QueueItem): number => mapOrder.indexOf(itemMapKey(i));
  const ports = new Map<string, Partial<Record<LayerTag["side"], QueueItem[]>>>();
  if (only !== undefined) {
    for (const link of runLinks) {
      const [from, to] = [everyByKey.get(link[0]), everyByKey.get(link[1])];
      if (from === undefined || to === undefined || groupOf(from) === groupOf(to)) continue;
      for (const [side, mine, other] of [["from", to, from], ["to", from, to]] as const) {
        if (!keys.has(mine.key)) continue;
        const its = ports.get(mine.key) ?? {};
        its[side] = [...(its[side] ?? []), other];
        ports.set(mine.key, its);
      }
    }
  }
  const tags: LayerTag[] = [];
  const tag = (ticket: string, side: LayerTag["side"], bx: number, y: number): void => {
    const linkedTo = [...(ports.get(ticket)?.[side] ?? [])].sort((a, b) => mapIndex(a) - mapIndex(b) || collator.compare(a.key, b.key));
    const [first] = linkedTo;
    if (first === undefined) return;
    const by = new Map<string, QueueItem[]>();
    for (const i of linkedTo) by.set(groupOf(i), [...(by.get(groupOf(i)) ?? []), i]);
    const called = (i: QueueItem): string => (i.kind === "job" ? JOBS : nameOf(itemMapKey(i)));
    tags.push({
      id: `${side}:${ticket}`, side, ticket, name: called(first), more: by.size - 1,
      hover: [...by.values()].map((its) => `${its[0] === undefined ? "" : called(its[0])}: ${its.map((i) => cardOf(i).title).join("; ")}`).join("\n"),
      target: first.key, map: groupOf(first), project: projectOf(first),
      ...(side === "from" ? { x: bx, y: y - TAG_UP, w: TAG_FROM_W } : { x: bx + NODE_W / 2 + TAG_ASIDE, y: y + LAYER_H + blockOf(ticket) + TAG_DOWN, w: TAG_TO_W }),
      h: TAG_H,
    });
  };
  /** The room a row of these tickets makes for its tags and its deepest block. */
  const roomOf = (its: readonly string[]): { top: number; foot: number } => ({
    top: its.some((k) => ports.get(k)?.from !== undefined) ? TAG_TOP : 0,
    foot: Math.max(0, ...its.map((k) => blockOf(k) + (ports.get(k)?.to !== undefined ? TAG_FOOT : 0))),
  });
  /** How far down each row moves for the room of the rows above it and its own, and what all rows add. */
  const shifts = (rooms: readonly { top: number; foot: number }[]): { down: number[]; all: number } => {
    let above = 0;
    const down = rooms.map((r) => {
      const d = above + r.top;
      above = d + r.foot;
      return d;
    });
    return { down, all: above };
  };

  let x = 0;
  for (const p of cols) {
    // in the order of their names, never of the queue: a ticket that starts or moves up in line keeps its place
    const mine = shown.filter((i) => projectOf(i) === p).sort((a, b) => collator.compare(a.key, b.key));
    if (mine.length === 0) continue;
    const several = new Set(mine.map(itemMapKey)).size > 1;
    const left = x + STEP_W;
    const place = (key: string, bx: number, y: number, row: number): void => {
      const i = byKey.get(key);
      if (i === undefined) return;
      const card = cardOf(i);
      const phase = phaseOf(i);
      const work = works.get(key) ?? { mins: null, lost: false, who: null, model: null };
      const words = [footOf({ ...i, ended: null }, null), work.mins !== null ? took(work.mins * 60) : work.lost ? "time not kept" : ""];
      tag(key, "from", bx, y);
      tag(key, "to", bx, y);
      boxes.push({
        ...card, phase, row, lane: 0, x: bx, y, h: LAYER_H + blockOf(key), work, block: blockOf(key), foot: words.filter(Boolean).join(" · "),
        mapTitle: several ? (frames.find((f) => f.map === card.map)?.title ?? "").replace(/^Map: /, "") : "",
      });
    };
    const step = (id: string, name: string, y: number): void => {
      steps.push({ id, name, x, y, w: 0, h: STEP_H });
    };

    const inSteps = mine.filter((i) => linked.has(i.key)).map((i) => i.key);
    const own = new Set(inSteps);
    const l = layoutLayers(inSteps, links.filter(([a, b]) => own.has(a) && own.has(b)), { w: NODE_W, h: LAYER_H });
    const rows = l.rows.map((_, r) => inSteps.filter((k) => l.at.get(k)?.layer === r));
    const rooms = rows.map(roomOf);
    const { down, all: added } = shifts(rooms);
    for (const [r, top] of l.rows.entries()) step(`${p}:${String(r + 1)}`, `Step ${String(r + 1)}`, HEAD + top + (down[r] ?? 0));
    for (const [k, at] of l.at) place(k, left + at.x, HEAD + at.y + (down[at.layer] ?? 0), at.layer);
    for (const e of l.edges) {
      const points = e.points.map((q, n): Point => {
        // it leaves from the bottom of its box's block; a turn between two rows goes below all the row above it holds
        const end = n === 0 ? e.from : n === e.points.length - 1 ? e.to : null;
        const r = end === null ? l.rows.findLastIndex((top) => top <= q.y) : (l.at.get(end)?.layer ?? 0);
        return { x: left + q.x, y: HEAD + q.y + (down[r] ?? 0) + (end === null ? (rooms[r]?.foot ?? 0) : n === 0 ? blockOf(e.from) : 0) };
      });
      edges.push({ id: `${e.from}>${e.to}`, from: e.from, to: e.to, across: false, holds: !over(e.from), points });
    }

    const loose = mine.filter((i) => !linked.has(i.key)).map((i) => i.key);
    let w = l.w;
    let bottom = HEAD + l.h + added;
    if (loose.length > 0) {
      const fits = Math.floor((l.w + GAP) / (NODE_W + GAP));
      const across = Math.min(loose.length, Math.max(LOOSE_ACROSS, fits));
      const top = inSteps.length > 0 ? bottom + APART : HEAD;
      const count = Math.ceil(loose.length / across);
      const under = shifts(Array.from({ length: count }, (_, m) => roomOf(loose.slice(m * across, (m + 1) * across))));
      for (const [n, k] of loose.entries()) {
        const m = Math.floor(n / across);
        place(k, left + (n % across) * (NODE_W + GAP), top + m * (LAYER_H + GAP) + (under.down[m] ?? 0), l.rows.length + m);
      }
      const h = count * (LAYER_H + GAP) - GAP + under.all;
      step(`${p}:loose`, loose.some((k) => ports.has(k)) ? "No links here" : "No links", top);
      w = Math.max(w, across * (NODE_W + GAP) - GAP);
      bottom = top + h;
    }
    const width = STEP_W + w + PAD;
    for (const s of steps) if (s.w === 0) s.w = width;
    columns.push({ project: p, x, w: width, h: bottom + PAD, ids: mine.map((i) => i.key) });
    x += width + COL_GAP;
  }
  for (const [a, b] of links) {
    const [from, to] = [byKey.get(a), byKey.get(b)];
    if (from === undefined || to === undefined || projectOf(from) === projectOf(to)) continue;
    edges.push({ id: `${a}>${b}`, from: a, to: b, across: true, holds: !over(a), points: null });
  }
  return { frames, columns, steps, boxes, edges, tags, links: runLinks, line: countsLine(tally(scoped)), memo: { cols, lanes: new Map() } };
}
