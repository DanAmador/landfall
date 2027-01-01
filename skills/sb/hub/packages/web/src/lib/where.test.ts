import type { DevicesAnswer, QueueItem, State } from "@sb-hub/contract";
import { describe, expect, it } from "vitest";
import { doing, placesOf, unityWords, whereOf } from "./where.ts";

const item = (key: string, state: QueueItem["state"], more: object = {}): QueueItem =>
  ({ key, kind: "ticket", state, note: "", started: 50, runner: "main", ...more }) as unknown as QueueItem;
const MARK = "0123456789abcdef0123456789abcdef";
const stateOf = (items: QueueItem[], locks: Record<string, string> = {}): State =>
  ({ queue: { items }, locks: Object.fromEntries(Object.entries(locks).map(([k, by]) => [k, { by, at: 1 }])) }) as unknown as State;
const devices = (more: object = {}): DevicesAnswer => ({
  devices: [{ name: "laptop", host: "me@laptop", on: true, accounts: [], state: "ready", words: "", fix: null, where: null, looking: false, at: 1, running: 0, claude: null, ...more }],
  projects: [], here: "mac", key: null,
  editors: [{ project: "/p/game", device: null, state: "free", by: null }, { project: "/p/game", device: "laptop", state: "free", by: null }],
});

describe("whereOf", () => {
  it("puts a worker on the computer it was started on, and every later step on this one", () => {
    const s = stateOf([]);
    expect(whereOf(s, item("g/a#1", "running", { machine: "laptop" }))).toBe("laptop");
    expect(whereOf(s, item("g/a#1", "running"))).toBeNull();
    expect(whereOf(s, item("g/a#1", "review", { machine: "laptop" }))).toBeNull();
    expect(whereOf(s, item("g/a#1", "queued", { machine: "laptop" }))).toBeUndefined();
    expect(whereOf(s, item("g/a#1", "recheck"))).toBeUndefined();
  });

  it("follows the Unity turn: a check on the laptop, and a landing that holds this one's too", () => {
    const check = item("g/a#1", "checking");
    const s = stateOf([check], { "unity:game@laptop": `sb-hub elsewhere g/a#1 ${MARK}` });
    expect(whereOf(s, check)).toBe("laptop");
    expect(doing(s, check)).toBe("Playing its checks in Unity");
    expect(whereOf(s, item("g/a#11", "checking"))).toBeNull(); // not another ticket whose number starts the same
    const turn = item("g/a#2", "running", { machine: "laptop" });
    expect(whereOf(stateOf([turn], { "unity:game": "sb-hub landing g/a#2" }), turn)).toBeNull();
    expect(whereOf(stateOf([turn], { "unity:game": "sb-hub landing g/a#2", "unity:game@laptop": "sb-hub landing g/a#2" }), turn)).toBe("laptop");
  });
});

describe("placesOf", () => {
  it("is empty with one computer, and names one the work itself is on before the list is read", () => {
    expect(placesOf(stateOf([item("g/a#1", "running")]), { ...devices(), devices: [] })).toEqual([]);
    expect(placesOf(stateOf([item("g/a#1", "running", { machine: "laptop" })]), undefined).map((p) => [p.name, p.jobs.length])).toEqual([[null, 0], ["laptop", 1]]);
  });

  it("gives each computer its work, its Unity and who waits for it", () => {
    const s = stateOf(
      [item("g/a#1", "running"), item("g/a#2", "checking"), item("g/a#3", "recheck", { note: "could not land yet: waits for Unity: g/a#1" }), item("g/a#4", "done")],
      { "unity:game": "sb-hub landing g/a#1", "unity:game@laptop": `sb-hub elsewhere g/a#2 ${MARK}` },
    );
    const [here, there] = placesOf(s, devices());
    expect(here?.jobs.map((j) => [j.item.key, j.doing])).toEqual([["g/a#1", "In its Unity turn"]]);
    expect(there?.jobs.map((j) => [j.item.key, j.doing, j.since])).toEqual([["g/a#2", "Playing its checks in Unity", null]]);
    expect(here && unityWords(here)).toBe("Unity is in use · 1 waiting for it");
    expect(there && unityWords(there)).toBe("Unity is in use");
  });

  it("says who else uses a Unity, and why a computer takes no work", () => {
    const busy = (by: string): string => placesOf(stateOf([], { "unity:game@laptop": by }), devices()).slice(1).map(unityWords).join();
    expect(busy(`sb-hub elsewhere copy of main ${MARK}`)).toBe("Unity is in use: getting the newest version");
    expect(busy("sb-hub play g/fight")).toBe("Unity is in use: the review of fight");
    expect(busy("my chat")).toBe("Unity is in use: my chat");
    expect(placesOf(stateOf([]), devices({ on: false }))[1]?.away).toBe("Switched off");
    const off = placesOf(stateOf([]), devices({ state: "off" })).slice(1);
    expect(off.map((p) => [p.away, unityWords(p)])).toEqual([["Not reachable", "Unity is out of reach"]]);
  });
});
