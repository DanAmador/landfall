/**
 * What the run still has to build, task by task: when each should start, how long it should take, what it waits for,
 * and which tasks decide the end. The run head's time left, its fold-out and the Queue tab's end all read this one plan.
 */
import type { Installed, QueueItem, State } from "@sb-hub/contract";
import { ESTIMATE, itemMapKey, itemProject, openBlockers, poolOf, type TicketIndex } from "./board.ts";
import { keysOf } from "./now.ts";
import { tierOf } from "./pace.ts";

/** What a time was read from: finished tasks of its map or its project, or nothing (the flat 90 minutes). */
export type Basis = "map" | "project" | "guess";

export interface PlanRow {
  readonly item: QueueItem;
  readonly running: boolean;
  readonly start: number;
  readonly end: number;
  /** The whole task, in seconds, from its start to its landing. */
  readonly takes: number;
  readonly basis: Basis;
  /** It runs longer than every finished task it is compared with: its end is not known. */
  readonly over: boolean;
  /** It keeps starting over (STUCK), so how long it has run says nothing about its end; it is `over` too. */
  readonly stuck: boolean;
  /** The task that has to land before this one starts; null when it waits for a free place or for nothing. */
  readonly after: string | null;
  /** It is one of the tasks that decide when the run ends. */
  readonly decides: boolean;
}

type Draft = Omit<PlanRow, "decides">;

/** A queued task that no queued work will free. */
export interface Held {
  readonly item: QueueItem;
  readonly by: string;
}

export interface Plan {
  /** In the order they start. */
  readonly rows: readonly PlanRow[];
  readonly held: readonly Held[];
  /** When the last task should land; 0 with no task. */
  readonly end: number;
}

/** A worker or the hub's checks have it: what waits for it cannot start before it lands. */
const WORKING: readonly QueueItem["state"][] = ["running", "checking", "landing", "recheck"];
const ENDED: readonly string[] = ["landed", "done", "failed", "skipped"];
const DAY = 86400;
/** Fewer finished tasks than this say nothing about the next one. */
const ENOUGH = 3;
/** A project's last tasks alone: how long they took months ago says little. */
const RECENT = 40;
/** What a task gets that has run longer than all before it. */
const OVER = 600;
/** A task whose run ended and went back to wait for its checks this many times has not got further each time. */
const STUCK = 3;

const median = (xs: readonly number[]): number => {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 === 1 ? (s[m] ?? 0) : ((s[m - 1] ?? 0) + (s[m] ?? 0)) / 2;
};

/** One go at a task, from its first worker to its landing. */
interface Go {
  readonly began: number;
  /** When its last worker ended and its checks took over; null while a worker has it. */
  readonly checks: number | null;
  readonly landed: number | null;
  /** How often a run of it ended and it went back to wait for its checks. */
  readonly again: number;
}

/** The first go that landed, else the one it is in now; null when its steps do not say. */
function goOf(i: QueueItem): Go | null {
  let began: number | null = null;
  let checks: number | null = null;
  let again = 0;
  let ran = false;
  for (const s of i.stages ?? []) {
    if (began !== null && (s.state === "landed" || s.state === "done")) return { began, checks, landed: s.at, again };
    if (ENDED.includes(s.state)) {
      began = checks = null;
      again = 0;
      ran = false;
    } else if (s.state === "running") {
      began ??= s.at;
      checks = null;
      ran = true;
    } else if (began !== null) {
      checks ??= s.at;
      if (ran && s.state === "recheck") {
        again += 1;
        ran = false;
      }
    }
  }
  return began === null ? null : { began, checks, landed: null, again };
}

const plausible = (secs: number, least: number): boolean => secs >= least && secs < DAY;

/** How long a finished task took from its first worker to its landing; null when its steps do not say. */
export function tookOf(i: QueueItem): number | null {
  const go = goOf(i);
  if (go?.landed == null) return null;
  return plausible(go.landed - go.began, 60) ? go.landed - go.began : null;
}

/** The go a task is in now: the steps after its last landing or failure. */
function goNow(i: QueueItem): Go | null {
  const stages = i.stages ?? [];
  const from = stages.reduce((n, s, at) => (ENDED.includes(s.state) ? at + 1 : n), 0);
  return goOf({ ...i, stages: stages.slice(from) });
}

/** The accounts' worker slots (2 for an account with a learned cost, else 1; never more than its own limit). */
const slotsOf = (state: State): number =>
  poolOf(state)
    .map((n) => state.installed[n])
    .filter((e): e is Installed => e !== undefined && e.login !== "expired")
    .reduce((n, e) => n + Math.min(e.max ?? 2, e.costs && Object.keys(e.costs).length > 0 ? 2 : 1), 0);

const isCloseOff = (i: QueueItem): boolean => i.kind === "job" && i.close_off === true;

export function runPlan(state: State, ix: TicketIndex | null): Plan {
  const { items } = state.queue;
  const byKey = ix?.byKey ?? new Map<string, never>();
  // a queued item names no repo of its own: its ticket does, else another item of its project
  const repos = new Map<string, string>();
  for (const i of items) if (i.repo != null) repos.set(itemProject(i, byKey.get(i.key)), i.repo);
  const repoOf = (i: QueueItem): string => {
    const project = itemProject(i, byKey.get(i.key));
    return i.repo ?? byKey.get(i.key)?.repo ?? repos.get(project) ?? project;
  };
  const sizeOf = (i: QueueItem): string => tierOf(i.model ?? byKey.get(i.key)?.tier);

  const past = items
    .flatMap((i) => {
      const took = i.kind === "ticket" ? tookOf(i) : null;
      const go = goOf(i);
      const checks = go?.landed != null && go.checks !== null ? go.landed - go.checks : null;
      // one that kept starting over says how long it was stuck, not how long such a task takes
      return took === null || (go?.again ?? 0) >= STUCK ? [] : [{ took, checks, map: itemMapKey(i), repo: repoOf(i), size: sizeOf(i), at: i.landed_at ?? i.ended ?? 0 }];
    })
    .sort((a, b) => a.at - b.at);
  /** How long tasks like it took: the whole of each (`took`), or its checks alone (`checks`). */
  const like = (i: QueueItem, part: "took" | "checks" = "took"): { times: readonly number[]; basis: Basis } => {
    const timesOf = (ps: readonly (typeof past)[number][]): number[] => ps.map((p) => p[part]).filter((t) => t !== null);
    if (i.kind === "ticket") {
      const [map, repo, size] = [itemMapKey(i), repoOf(i), sizeOf(i)];
      const own = past.filter((p) => p.map === map && p.size === size);
      if (own.length >= ENOUGH) return { times: timesOf(own), basis: "map" };
      const near = past.filter((p) => p.repo === repo);
      const same = near.filter((p) => p.size === size);
      const from = same.length >= ENOUGH ? same : near;
      if (from.length >= ENOUGH) return { times: timesOf(from.slice(-RECENT)), basis: "project" };
    }
    return { times: [ESTIMATE], basis: "guess" };
  };

  const working = items.filter((i) => WORKING.includes(i.state));
  const queued = items.filter((i) => i.state === "queued" && !isCloseOff(i));
  const holder = new Map([...working, ...queued].flatMap((i) => keysOf(i).map((k) => [k, i] as const)));
  const built = new Set(items.filter((i) => ["landed", "review", "done"].includes(i.state)).flatMap(keysOf));
  const waitsFor = (i: QueueItem): string[] => {
    const own = keysOf(i);
    const named = own.flatMap((k) => openBlockers(k, byKey));
    if (i.waits?.kind === "after" && i.waits.with?.includes("#") === true) named.push(i.waits.with);
    return [...new Set(named)].filter((k) => !own.includes(k) && !built.has(k));
  };

  const lanes = new Map<string, number[]>();
  const lanesOf = (repo: string): number[] => {
    const had = lanes.get(repo);
    if (had !== undefined) return had;
    const made = Array.from({ length: Math.max(1, state.queue.repos?.[repo]?.at_once ?? 1) }, () => state.now);
    lanes.set(repo, made);
    return made;
  };
  const slots = Array.from({ length: slotsOf(state) }, () => state.now);
  /** Takes the place that is free first until `end`. */
  const hold = (places: number[], end: number): void => {
    if (places.length > 0) places[places.indexOf(Math.min(...places))] = end;
  };

  const drafts = new Map<string, Draft>();
  /** Each queued task's last hold-up: the task whose landing let it start. */
  const freedBy = new Map<string, string>();
  for (const i of working) {
    const go = goNow(i);
    const start = Math.min(go?.began ?? i.started ?? state.now, state.now);
    // once its checks have it, only checks are left: what they took says more than the whole task did
    const since = i.state !== "running" && go?.checks != null ? go.checks : null;
    const { times, basis } = like(i, since === null ? "took" : "checks");
    const gone = state.now - (since ?? start);
    const stuck = (go?.again ?? 0) >= STUCK;
    const longer = stuck ? [] : times.filter((t) => t > gone);
    const end = state.now + (longer.length > 0 ? median(longer) - gone : OVER);
    const takes = end - start;
    hold(lanesOf(repoOf(i)), end);
    hold(slots, end);
    drafts.set(i.key, { item: i, running: true, start, end, takes, basis, over: longer.length === 0, stuck, after: null });
  }

  const held = new Map<string, Held>();
  let left = [...queued];
  while (left.length > 0) {
    let best: { item: QueueItem; start: number; after: string | null } | null = null;
    for (const i of left) {
      let ready = state.now;
      let after: string | null = null;
      let open = true;
      for (const k of waitsFor(i)) {
        const b = holder.get(k);
        if (b === undefined || held.has(b.key)) {
          held.set(i.key, { item: i, by: k });
          open = false;
          break;
        }
        const d = drafts.get(b.key);
        if (d === undefined) open = false;
        else if (after === null || d.end > ready) [ready, after] = [Math.max(ready, d.end), b.key];
      }
      if (!open) continue;
      const start = Math.max(ready, Math.min(...lanesOf(repoOf(i))), slots.length > 0 ? Math.min(...slots) : 0);
      if (best === null || start < best.start) best = { item: i, start, after };
    }
    left = left.filter((i) => !held.has(i.key));
    if (best === null) {
      // what is left waits for itself, or for one held in this pass, which the next pass sees
      if (left.length > 0 && left.every((i) => waitsFor(i).every((k) => { const b = holder.get(k); return b !== undefined && !held.has(b.key); }))) {
        for (const i of left) held.set(i.key, { item: i, by: waitsFor(i)[0] ?? "" });
        break;
      }
      continue;
    }
    const { item, start, after } = best;
    const { times, basis } = like(item);
    const takes = median(times);
    const freed = after !== null && drafts.get(after)?.end === start ? after : ([...drafts.values()].find((d) => d.end === start)?.item.key ?? null);
    hold(lanesOf(repoOf(item)), start + takes);
    hold(slots, start + takes);
    drafts.set(item.key, { item, running: false, start, end: start + takes, takes, basis, over: false, stuck: false, after });
    if (freed !== null) freedBy.set(item.key, freed);
    left = left.filter((i) => i !== item);
  }

  const all = [...drafts.values()];
  const last = all.reduce<Draft | null>((a, d) => (a === null || d.end > a.end ? d : a), null);
  const decides = new Set<string>();
  for (let key = last?.item.key; key !== undefined && !decides.has(key); key = freedBy.get(key)) decides.add(key);
  const rows = all
    .map((d) => ({ ...d, decides: decides.has(d.item.key) }))
    .sort((a, b) => Number(b.running) - Number(a.running) || a.start - b.start || a.end - b.end);
  return { rows, held: [...held.values()], end: last?.end ?? 0 };
}

/** When each map's last task should land, the latest map first; "" holds the jobs, which have no map. */
export function mapEnds(plan: Plan): readonly { readonly map: string; readonly end: number }[] {
  const ends = new Map<string, number>();
  for (const r of plan.rows) ends.set(itemMapKey(r.item), Math.max(ends.get(itemMapKey(r.item)) ?? 0, r.end));
  return [...ends].map(([map, end]) => ({ map, end })).sort((a, b) => b.end - a.end);
}

/**
 * When the queue should end. 0, so no time is shown, with nothing left to start, with a task that keeps starting over,
 * or once the run is stopping: nothing new starts, and the time would only creep.
 */
export function endsAt(state: State, ix: TicketIndex | null, stopping = false): number {
  if (stopping) return 0;
  const plan = runPlan(state, ix);
  return plan.rows.some((r) => !r.running) && !plan.rows.some((r) => r.stuck) ? plan.end : 0;
}
