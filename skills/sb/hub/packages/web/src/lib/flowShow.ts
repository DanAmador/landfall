/**
 * Which maps the live run's flow shows: the ones at work, the ones not finished, or every one. Left alone it is the
 * smallest that says something, so Home opens on what happens now, not on a long run's finished maps. Pure: no React, no DOM.
 */
import type { QueueItem } from "@sb-hub/contract";
import type { FlowShow } from "./link.ts";
import { groupOf } from "./nightGraphLayers.ts";

const RESTS: ReadonlySet<QueueItem["state"]> = new Set(["queued", "done", "failed", "skipped"]);

export interface FlowPick {
  /** What is shown: the asked one while it has a map, else the first that has. */
  readonly show: FlowShow;
  /** The maps in each, by groupOf's name. */
  readonly maps: Readonly<Record<FlowShow, ReadonlySet<string>>>;
}

export function flowPick(items: readonly QueueItem[], asked: FlowShow | ""): FlowPick {
  const of = (test: (i: QueueItem) => boolean): ReadonlySet<string> => new Set(items.filter(test).map(groupOf));
  // a worker, the checks or the review has a ticket of it now; a ticket of it is not done; any
  const maps = { work: of((i) => !RESTS.has(i.state)), left: of((i) => i.state !== "done"), all: of(() => true) };
  const own = maps.work.size > 0 ? "work" : maps.left.size > 0 ? "left" : "all";
  return { show: asked !== "" && maps[asked].size > 0 ? asked : own, maps };
}
