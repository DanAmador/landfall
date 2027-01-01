/**
 * Which computer each piece of work is on. The hub's own computer builds, checks, reviews and lands; another one runs a
 * worker (`machine` on its queue item) or plays a ticket's checks in its own Unity (a lock named `<tool>:<repo>@<computer>`).
 * Pure: no React.
 */
import type { DevicesAnswer, QueueItem, State } from "@sb-hub/contract";
import { CHAT_RUNNER, hm } from "./board.ts";

/** A computer's name; null is the one the hub runs on. */
export type Where = string | null;
export const HERE_WORDS = "This Mac";
export const whereWords = (w: Where): string => w ?? HERE_WORDS;

type Locks = State["locks"];
const AT_WORK: readonly QueueItem["state"][] = ["running", "checking", "landing", "review"];
const UNITY = "unity:";
/** The other computer a lock is for. */
const placeOf = (lock: string): Where => /@([^@]+)$/.exec(lock)?.[1] ?? null;
/** A holder's words: "sb-hub landing demo/board#5", "sb-hub elsewhere demo/board#5 <mark>", "sb-hub play demo/board". */
const wordsOf = (by: string): string[] => by.split(" ");

/** The Unity turn a ticket has now; the one on another computer when it holds both (its landing keeps this one's). */
function unityOf(locks: Locks, key: string): { at: Where } | null {
  const mine = Object.entries(locks).filter(([name, l]) => name.startsWith(UNITY) && wordsOf(l.by).includes(key)).map(([name]) => placeOf(name));
  return mine.length === 0 ? null : { at: mine.find((p) => p !== null) ?? null };
}

/** The computer a ticket is worked on right now; undefined for one nothing works on. */
export function whereOf(state: Pick<State, "locks">, i: QueueItem): Where | undefined {
  if (!AT_WORK.includes(i.state)) return undefined;
  const unity = unityOf(state.locks, i.key);
  if (unity !== null) return unity.at;
  return i.state === "running" ? (i.machine ?? null) : null;
}

/** What is done to a ticket at work, in a few words. */
export function doing(state: Pick<State, "locks">, i: QueueItem): string {
  const inUnity = unityOf(state.locks, i.key) !== null;
  if (i.state === "review") return inUnity ? "Review, playing in Unity" : "In review";
  if (inUnity) return i.state === "checking" ? "Playing its checks in Unity" : "In its Unity turn";
  if (i.state === "checking") return "In its checks";
  if (i.state === "landing") return "Landing";
  if (i.kind === "job") return "Hub job";
  return i.runner === CHAT_RUNNER ? "Worked on in a chat" : "Writing code";
}

export interface PlaceJob {
  readonly item: QueueItem;
  readonly doing: string;
  /** When its worker started, while one is on it. */
  readonly since: number | null;
}
export interface Place {
  readonly name: Where;
  /** What keeps it from taking work, in the page's words; null when it can. */
  readonly away: string | null;
  readonly jobs: readonly PlaceJob[];
  /** Its Unity: null when it has none. `by`: who uses it when no ticket in `jobs` does; `waiting`: tickets in line for it. */
  readonly unity: { readonly busy: boolean; readonly by: string | null; readonly waiting: number } | null;
}

const AWAY: Partial<Record<DevicesAnswer["devices"][number]["state"], string>> = { off: "Not reachable", setup: "Needs a step", resting: "Resting" };

/** Who uses a Unity that no ticket at work holds: a copy of the newest version, a review's play, or a chat. */
function otherHolder(by: string): string {
  if (by.includes("copy of main")) return "getting the newest version";
  const play = /^sb-hub play (.+)$/.exec(by)?.[1];
  if (play !== undefined) return `the review of ${play.split("/").pop() ?? play}`;
  return by.replace(/^sb-hub (elsewhere |landing )?/, "").replace(/ [0-9a-f]{32}$/, "");
}

/**
 * This computer first, then every other one: what each does now. `devices` is the hub's list, undefined until it is read
 * (or on a page that may not read it): the computers named by the work itself still show. Empty with one computer only.
 */
export function placesOf(state: Pick<State, "locks" | "queue">, devices: DevicesAnswer | undefined): Place[] {
  const atWork = state.queue.items.flatMap((item) => {
    const at = whereOf(state, item);
    return at === undefined ? [] : [{ item, at }];
  });
  const unityLocks = Object.entries(state.locks).filter(([name]) => name.startsWith(UNITY));
  const others = new Set((devices?.devices ?? []).map((d) => d.name));
  for (const at of [...atWork.map((w) => w.at), ...unityLocks.map(([name]) => placeOf(name))]) if (at !== null) others.add(at);
  if (others.size === 0) return [];
  // in line for this computer's Unity: a landing takes its turn here
  const inLine = state.queue.items.filter((i) => i.state === "recheck" && i.note.includes("waits for Unity")).length;
  return [null, ...[...others].sort((a, b) => a.localeCompare(b))].map((name): Place => {
    const jobs = atWork.filter((w) => w.at === name).map(({ item }) => ({ item, doing: doing(state, item), since: item.state === "running" ? (item.started ?? null) : null }));
    const held = unityLocks.filter(([lock]) => placeOf(lock) === name).map(([, l]) => l.by);
    const has = held.length > 0 || (devices?.editors ?? []).some((e) => e.device === name);
    const stray = held.find((by) => !atWork.some((w) => wordsOf(by).includes(w.item.key)));
    const d = devices?.devices.find((x) => x.name === name);
    return {
      name,
      away: d === undefined ? null : !d.on ? "Switched off" : (AWAY[d.state] ?? null),
      jobs,
      unity: has ? { busy: held.length > 0, by: stray === undefined ? null : otherHolder(stray), waiting: name === null ? inLine : 0 } : null,
    };
  });
}

/** How its Unity stands, in one line. */
export function unityWords(p: Place): string {
  if (p.unity === null) return "";
  const line = p.unity.waiting === 0 ? "" : ` · ${String(p.unity.waiting)} waiting for it`;
  if (!p.unity.busy) return `${p.away === null ? "Unity is free" : "Unity is out of reach"}${line}`;
  return `${p.unity.by === null ? "Unity is in use" : `Unity is in use: ${p.unity.by}`}${line}`;
}

/** When the hub last looked at it, for a computer that did not answer. */
export const lastLook = (devices: DevicesAnswer | undefined, name: Where): string => {
  const at = devices?.devices.find((d) => d.name === name)?.at;
  return at == null ? "" : `last checked ${hm(at)}`;
};
