/**
 * What holds the queue back: each queued item's `waits` links to the ticket it waits for, followed to their end, the
 * items counted per end, and the one line that names the biggest.
 */
import type { QueueItem, Waits } from "@sb-hub/contract";

/** Where an item's links end: a ticket, a cause with no ticket (the hub's words for it), or nothing that holds it. */
export type End =
  | { readonly kind: "ticket"; readonly key: string }
  | { readonly kind: Waits["kind"]; readonly text: string }
  | { readonly kind: "free" };

export interface Holds {
  /** Every queued item's end, by its key. */
  readonly ends: ReadonlyMap<string, End>;
  /** How many items wait per end, the biggest first; a ticket is not counted behind itself. */
  readonly groups: readonly { readonly end: Exclude<End, { kind: "free" }>; readonly count: number }[];
  readonly total: number;
}

/** A piece of the line: plain words, or a ticket to open. */
export type Part = string | { readonly key: string };

// one pause, one Start and "no account" are one end each, however the reasons read; the rest differ by their words
const ONE: ReadonlySet<string> = new Set(["account", "paused", "start"]);
const endId = (e: Exclude<End, { kind: "free" }>): string => (e.kind === "ticket" ? `ticket ${e.key}` : ONE.has(e.kind) ? e.kind : `${e.kind} ${e.text}`);

function follow(from: QueueItem, queued: ReadonlyMap<string, QueueItem>, place: ReadonlyMap<string, number>): End {
  const path: string[] = [];
  let at = from;
  for (;;) {
    const w = at.waits;
    if (w === undefined) return at === from ? { kind: "free" } : { kind: "ticket", key: at.key };
    if (w.with === null) return { kind: w.kind, text: w.text };
    path.push(at.key);
    const next = queued.get(w.with);
    if (next === undefined) return { kind: "ticket", key: w.with }; // running, parked, or not in the queue
    const seen = path.indexOf(next.key);
    if (seen >= 0) {
      // a loop ends at its first ticket in the queue's order, the same for all that lead into it
      const first = path.slice(seen).reduce((a, b) => ((place.get(b) ?? 0) < (place.get(a) ?? 0) ? b : a));
      return { kind: "ticket", key: first };
    }
    at = next;
  }
}

export function holds(items: readonly QueueItem[]): Holds {
  // the morning close-off is nearly always queued and waits for its hour by design: the Queue tab has its own line for it
  const list = items.filter((i) => i.state === "queued" && !(i.kind === "job" && i.close_off === true));
  const queued = new Map(list.map((i) => [i.key, i]));
  const place = new Map(list.map((i, n) => [i.key, n]));
  const ends = new Map<string, End>();
  const groups = new Map<string, { end: Exclude<End, { kind: "free" }>; count: number }>();
  for (const i of list) {
    const end = follow(i, queued, place);
    ends.set(i.key, end);
    if (end.kind === "free" || (end.kind === "ticket" && end.key === i.key)) continue;
    const id = endId(end);
    const g = groups.get(id) ?? { end, count: 0 };
    g.count += 1;
    groups.set(id, g);
  }
  // a stable sort: of two as big, the one the queue meets first
  return { ends, groups: [...groups.values()].sort((a, b) => b.count - a.count), total: list.length };
}

const WORDS: Record<Waits["kind"], (text: string) => string> = {
  account: (t) => `for an account: ${t}`,
  unity: (t) => `for Unity: ${t}`,
  time: (t) => `for a start time: ${t}`,
  paused: () => "for the pause to end",
  start: () => "for you to press Start",
  limit: (t) => `for a free place: ${t}`,
  build: (t) => `for a build: ${t}`,
  hub: (t) => `for the hub: ${t}`,
  files: (t) => `for files: ${t}`,
  after: (t) => `for another ticket: ${t}`,
};

/** The line in pieces. Under a third of the queue behind one end, it names the two biggest. */
export function holdsLine({ groups, total }: Holds): Part[] {
  if (total === 0) return ["Nothing is queued."];
  const [top, second] = groups;
  if (top === undefined) return [total === 1 ? "1 ticket is queued, and nothing holds it." : `${String(total)} tickets are queued, and nothing holds them.`];
  const wait = (n: number): string => (n === 1 ? "waits" : "wait");
  const why = (end: typeof top.end): Part[] => (end.kind === "ticket" ? [" behind ", { key: end.key }] : [` ${WORDS[end.kind](end.text)}`]);
  const line: Part[] = [`${String(top.count)} of ${String(total)} ${total === 1 ? "ticket" : "tickets"} ${wait(top.count)}`, ...why(top.end)];
  if (top.count * 3 < total && second !== undefined) line.push(`; ${String(second.count)} ${wait(second.count)}`, ...why(second.end));
  return line;
}
