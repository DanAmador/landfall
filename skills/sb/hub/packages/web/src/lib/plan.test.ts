import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { State, addLinks, type QueueItem, type TicketRow } from "@sb-hub/contract";
import { ticketIndex } from "./board.ts";
import { endsAt, runPlan, tookOf } from "./plan.ts";

const NOW = 1_000_000;
const MIN = 60;
type Extra = Record<string, unknown>;
const item = (key: string, st: QueueItem["state"], extra: Extra = {}): QueueItem => ({ key, kind: "ticket", agent: null, state: st, note: "", commit: null, tries: 0, started: null, ended: null, links: {}, ...extra }) as unknown as QueueItem;
const step = (state: string, at: number): Extra => ({ state, at, try: 1, note: "" });
/** A finished ticket whose first worker started `minutes` before it landed. */
const done = (key: string, minutes: number, extra: Extra = {}): QueueItem =>
  item(key, "done", { landed_at: NOW - 1000, stages: [step("queued", 0), step("running", NOW - 1000 - minutes * MIN), step("checking", NOW - 1100), step("landed", NOW - 1000), step("done", NOW - 10)], ...extra });
const q = (key: string, extra: Extra = {}): QueueItem => item(key, "queued", extra);
const running = (key: string, minutes: number, extra: Extra = {}): QueueItem => item(key, "running", { started: NOW - minutes * MIN, stages: [step("running", NOW - minutes * MIN)], ...extra });
const st = (items: QueueItem[], repos: Record<string, number> = {}, agents: string[] = []): State =>
  ({
    now: NOW,
    queue: { version: 1, items, maps: [], paused: false, agent: agents[0] ?? null, agents, stop_at: null, repos: Object.fromEntries(Object.entries(repos).map(([r, n]) => [r, { at_once: n, running: 0, side_by_side: n }])) },
    installed: Object.fromEntries(agents.map((a) => [a, { login: "ok" }])),
  }) as unknown as State;
const row = (key: string, repo: string, blocked: (number | string)[] = [], tier = "sonnet"): TicketRow =>
  ({ map: key.slice(0, key.indexOf("#")), num: Number(key.slice(key.indexOf("#") + 1)), title: `Title of ${key}`, blocked_by_open: blocked, repo, tier }) as unknown as TicketRow;
const planOf = (s: State, rows: TicketRow[]): ReturnType<typeof runPlan> => runPlan(s, ticketIndex(rows, s));
const mins = (s: State, rows: TicketRow[]): Record<string, [number, number]> =>
  Object.fromEntries(planOf(s, rows).rows.map((r) => [r.item.key, [(r.start - NOW) / MIN, (r.end - NOW) / MIN]]));

describe("how long a task takes", () => {
  it("reads a finished ticket from its first worker to its landing, not to its review", () => {
    expect(tookOf(done("a/m#1", 30))).toBe(30 * MIN);
  });
  it("starts again after a failed run, and says nothing without steps", () => {
    expect(tookOf(item("a/m#1", "done", { stages: [step("running", 0), step("failed", 600), step("queued", 50_000), step("running", 60_000), step("landed", 61_200)] }))).toBe(1200);
    expect(tookOf(item("a/m#1", "done"))).toBeNull();
  });
  it("takes its map's finished tickets of the same model, then its project's, then 90 minutes", () => {
    const s = st([
      ...[20, 30, 40].map((m, n) => done(`a/m#${String(n + 1)}`, m, { model: "sonnet", repo: "/a" })),
      ...[100, 110, 120].map((m, n) => done(`a/m#${String(n + 4)}`, m, { model: "opus", repo: "/a" })),
      q("a/m#7"), q("a/m#8"), q("a/new#1"), q("b/m#1"),
    ]);
    const rows = [row("a/m#7", "/a"), row("a/m#8", "/a", [], "opus"), row("a/new#1", "/a"), row("b/m#1", "/b")];
    const got = Object.fromEntries(planOf(s, rows).rows.map((r) => [r.item.key, [r.takes / MIN, r.basis]]));
    expect(got).toEqual({ "a/m#7": [30, "map"], "a/m#8": [110, "map"], "a/new#1": [30, "project"], "b/m#1": [90, "guess"] });
  });
  it("gives a running task the time of those that took longer than it has, and says when it is over them all", () => {
    const past = [20, 30, 100].map((m, n) => done(`a/m#${String(n + 1)}`, m, { model: "sonnet", repo: "/a" }));
    expect(planOf(st([...past, running("a/m#9", 50, { model: "sonnet", repo: "/a" })]), []).rows[0]).toMatchObject({ takes: 100 * MIN, over: false });
    expect(planOf(st([...past, running("a/m#9", 150, { model: "sonnet", repo: "/a" })]), []).rows[0]).toMatchObject({ end: NOW + 10 * MIN, over: true });
  });
});

describe("a task that keeps starting over", () => {
  /** Its runs each ended with the task back in line for its checks, `times` times, and it runs again now. */
  const again = (key: string, times: number, extra: Extra = {}): QueueItem =>
    item(key, "running", { model: "sonnet", repo: "/a", stages: [
      ...Array.from({ length: times }, (_, n) => [step("running", NOW - (300 - n * 15) * MIN), step("checking", NOW - (290 - n * 15) * MIN), step("recheck", NOW - (289 - n * 15) * MIN), step("checking", NOW - (287 - n * 15) * MIN)]).flat(),
      step("running", NOW - 5 * MIN),
    ], ...extra });
  const past = [20, 30, 600].map((m, n) => done(`a/m#${String(n + 1)}`, m, { model: "sonnet", repo: "/a" }));

  it("is stuck: it gets no hours of its own, and what waits for it is not moved back by them", () => {
    const s = st([...past, again("a/m#9", 3), q("a/m#10")]);
    const rows = planOf(s, [row("a/m#9", "/a"), row("a/m#10", "/a", [9])]).rows;
    expect(rows.map((r) => [r.item.key, r.stuck, r.over, (r.end - NOW) / MIN])).toEqual([["a/m#9", true, true, 10], ["a/m#10", false, false, 40]]);
    expect(endsAt(s, null)).toBe(0); // the end is not known: no time is shown
  });
  it("is not stuck for one wait after its worker and one failed go, nor for waiting many times in a row", () => {
    expect(planOf(st([...past, again("a/m#9", 2)]), []).rows[0]).toMatchObject({ stuck: false, takes: 600 * MIN });
    const waits = item("a/m#9", "recheck", { model: "sonnet", repo: "/a", stages: [step("running", NOW - 50 * MIN), ...Array.from({ length: 9 }, (_, n) => [step("checking", NOW - (40 - n * 2) * MIN), step("recheck", NOW - (39 - n * 2) * MIN)]).flat()] });
    expect(planOf(st([...past, waits]), []).rows[0]).toMatchObject({ stuck: false });
  });
  it("starts its count again after it failed, and times no other task once it landed", () => {
    const base = again("a/m#9", 3);
    const failed = { ...base, stages: [...(base.stages ?? []), step("failed", NOW - 4 * MIN), step("running", NOW - 2 * MIN)] } as unknown as QueueItem;
    expect(planOf(st([...past, failed]), []).rows[0]).toMatchObject({ stuck: false });
    const landed = { ...base, state: "landed", landed_at: NOW - 1, stages: [...(base.stages ?? []), step("landed", NOW - 1)] } as unknown as QueueItem;
    expect(planOf(st([...past.slice(0, 2), landed, q("a/m#10")]), [row("a/m#10", "/a")]).rows[0]).toMatchObject({ basis: "guess" });
  });
});

describe("a task in its checks", () => {
  it("has what checks take left, not what the whole task takes", () => {
    const past = [1, 2, 3].map((n) => done(`a/m#${String(n)}`, 60, { model: "sonnet", repo: "/a" })); // each: 100 s of checks
    const now = item("a/m#9", "checking", { model: "sonnet", repo: "/a", stages: [step("running", NOW - 50 * MIN), step("checking", NOW - 40)] });
    expect(planOf(st([...past, now]), []).rows[0]).toMatchObject({ start: NOW - 50 * MIN, end: NOW + 60, over: false });
  });
});

describe("when a task starts", () => {
  it("waits for its blocker though a place is free, also across maps", () => {
    const s = st([q("a/m#1"), q("a/m#2"), q("a/n#1")], { "/a": 4 });
    const rows = [row("a/m#1", "/a"), row("a/m#2", "/a", [1]), row("a/n#1", "/a", ["a/m#2"])];
    expect(mins(s, rows)).toEqual({ "a/m#1": [0, 90], "a/m#2": [90, 180], "a/n#1": [180, 270] });
    expect(planOf(s, rows).rows.map((r) => r.after)).toEqual([null, "a/m#1", "a/m#2"]);
  });
  it("does not wait for a blocker that has landed", () => {
    expect(mins(st([item("a/m#1", "landed"), q("a/m#2")]), [row("a/m#1", "/a"), row("a/m#2", "/a", [1])])["a/m#2"]).toEqual([0, 90]);
  });
  it("runs a project's tasks at its limit, projects side by side, and never past the accounts' places", () => {
    expect(endsAt(st([q("a/m#1", { repo: "/a" }), q("a/m#2", { repo: "/a" })], { "/a": 2 }), null)).toBe(NOW + 90 * MIN);
    expect(endsAt(st([q("a/m#1", { repo: "/a" }), q("a/m#2", { repo: "/a" }), q("b/m#1", { repo: "/b" })], {}, ["x", "y"]), null)).toBe(NOW + 180 * MIN);
    expect(endsAt(st([1, 2, 3, 4].map((n) => q(`a/m#${String(n)}`, { repo: "/a" })), { "/a": 4 }, ["x"]), null)).toBe(NOW + 4 * 90 * MIN);
  });
  it("marks the tasks that decide the end, not the one beside them", () => {
    const s = st([q("a/m#1"), q("a/m#2"), q("a/m#3")], { "/a": 4 });
    const p = planOf(s, [row("a/m#1", "/a"), row("a/m#2", "/a", [1]), row("a/m#3", "/a")]);
    expect(p.rows.filter((r) => r.decides).map((r) => r.item.key)).toEqual(["a/m#1", "a/m#2"]);
  });
  it("lists a task that waits for one nobody queued, and those behind it, with no time", () => {
    const p = planOf(st([q("a/m#3"), q("a/m#2")]), [row("a/m#1", "/a"), row("a/m#2", "/a", [1]), row("a/m#3", "/a", [2])]);
    expect(p.rows).toEqual([]);
    expect(p.held.map((h) => [h.item.key, h.by]).sort()).toEqual([["a/m#2", "a/m#1"], ["a/m#3", "a/m#2"]]);
  });
  it("ends when two tasks wait for each other", () => {
    expect(planOf(st([q("a/m#1"), q("a/m#2")]), [row("a/m#1", "/a", [2]), row("a/m#2", "/a", [1])]).held).toHaveLength(2);
  });
});

describe("endsAt", () => {
  it("is 0 with nothing queued, with only the morning job waiting, and once the run is stopping", () => {
    expect(endsAt(st([running("a/m#1", 5)]), null)).toBe(0);
    expect(endsAt(st([item("job-1", "queued", { kind: "job", close_off: true, project: "/x" })]), null)).toBe(0);
    expect(endsAt(st([q("a/m#1")]), null, true)).toBe(0);
  });
  it("reads the hub's real queue and state (contract fixture)", () => {
    const file = JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/state.json"), "utf8")) as { body: unknown };
    const real = State.parse(addLinks("GET /api/state", file.body, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }));
    const queued = real.queue.items.filter((i) => i.state === "queued").length;
    expect(queued).toBeGreaterThan(0);
    expect(endsAt(real, null)).toBeGreaterThan(real.now);
    expect(endsAt(real, null)).toBeLessThanOrEqual(real.now + 5400 * (queued + 1));
  });
});
