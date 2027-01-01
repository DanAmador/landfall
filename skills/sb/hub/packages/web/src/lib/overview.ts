/**
 * The Overview's rules: how many of the run's tickets stand at each stage, and a track per map with a stop per ticket,
 * finished on the left, at work in the middle, still to come on the right. Pure: no React.
 */
import type { QueueItem } from "@sb-hub/contract";
import { itemMap } from "./board.ts";
import { itemStatus, statusKind, type StatusKind } from "./status.ts";

/** The strip's stages in the order a ticket goes through them, and what stopped short, which stands apart. */
export const STAGES = ["queued", "working", "checks", "waiting", "done", "stopped"] as const;
export type Stage = (typeof STAGES)[number];
export const STAGE_WORDS: Readonly<Record<Stage, string>> = { queued: "Queued", working: "Working", checks: "Checks", waiting: "Waiting", done: "Done", stopped: "Stopped" };

const STAGE_OF: Readonly<Record<StatusKind, Stage>> = {
  next: "queued", running: "working", asks: "working", checking: "checks", waiting: "waiting", done: "done", landed: "done", short: "stopped", stopped: "stopped",
};
/** A track's order, left to right. */
const PLACE: Readonly<Record<StatusKind, number>> = { done: 0, landed: 1, short: 2, stopped: 3, running: 4, asks: 5, checking: 6, waiting: 7, next: 8 };
/** Which map comes first: one a worker is on, then one in checks, waiting, queued; a map with nothing left is last. */
const FIRST: Readonly<Record<Stage, number>> = { working: 0, checks: 1, waiting: 2, queued: 3, stopped: 4, done: 5 };

export interface Stop {
  readonly key: string;
  readonly item: QueueItem;
  readonly title: string;
  readonly kind: StatusKind;
  readonly stage: Stage;
  /** How it stands, in the page's own words. */
  readonly words: string;
  /** When its worker started, while one is on it. */
  readonly since: number | null;
}
export interface Track {
  readonly map: string;
  readonly stops: readonly Stop[];
  readonly working: readonly Stop[];
  /** The map that holds back every ticket this one has left; "" when it can go on. */
  readonly heldBy: string;
}
export interface Overview {
  readonly counts: Readonly<Record<Stage, number>>;
  readonly tracks: readonly Track[];
}

const mapOfKey = (key: string): string => key.replace(/#\d+$/, "");

/** The other map every open ticket of a map waits for, "" when one can start, runs, or they wait for more than one. */
function holder(map: string, items: readonly QueueItem[]): string {
  const left = items.filter((i) => !["done", "stopped"].includes(STAGE_OF[statusKind(i)]));
  if (left.length === 0 || left.some((i) => i.state !== "queued" || i.waits?.with == null)) return "";
  const others = new Set(left.map((i) => mapOfKey(i.waits?.with ?? "")).filter((m) => m !== map));
  return others.size === 1 ? ([...others][0] ?? "") : "";
}

export function overviewOf(items: readonly QueueItem[], titleOf: (i: QueueItem) => string): Overview {
  const counts: Record<Stage, number> = { queued: 0, working: 0, checks: 0, waiting: 0, done: 0, stopped: 0 };
  const maps = new Map<string, QueueItem[]>();
  for (const i of items) {
    if (i.kind === "job") continue; // a hub job is no ticket: the Queue tab lists it
    counts[STAGE_OF[statusKind(i)]] += 1;
    const map = itemMap(i);
    maps.set(map, [...(maps.get(map) ?? []), i]);
  }
  const tracks = [...maps].map(([map, list]): Track => {
    const stops = list
      .map((i): Stop => {
        const kind = statusKind(i);
        return { key: i.key, item: i, title: titleOf(i), kind, stage: STAGE_OF[kind], words: itemStatus(i).words, since: kind === "running" ? (i.started ?? null) : null };
      })
      .sort((a, b) => PLACE[a.kind] - PLACE[b.kind]);
    return { map, stops, working: stops.filter((s) => s.stage === "working"), heldBy: holder(map, list) };
  });
  const first = (t: Track): number => Math.min(...t.stops.map((s) => FIRST[s.stage]));
  return { counts, tracks: tracks.sort((a, b) => first(a) - first(b)) };
}
