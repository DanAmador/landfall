import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { QueueItem, State, TicketRow } from "@sb-hub/contract";
import { FinishedMaps } from "@sb-hub/contract";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { dismiss, useNotices } from "@/lib/notice.ts";
import { sidebarTree } from "@/lib/sidebar.ts";
import type { Outcome, Writes } from "@/lib/hub.ts";
import { BoardContext, type BoardData } from "./context.tsx";
import { setShowAll, SidebarColumn, useHiddenMaps, useShowAll } from "./Sidebar.tsx";

/** What the hub itself answered for a map sbmap built and finished (tests/test_contract_fixtures.py): repo/finished. */
const FINISHED = FinishedMaps.parse((JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures/maps-finished.json"), "utf8")) as { body: unknown }).body);

const NO_LINKS = { ticket: null, map: null, board: null, report: null, log: null };
const ticket = (map: string, num: number, more: Partial<TicketRow> = {}): TicketRow =>
  ({
    map, num, title: `${map} ${String(num)}`, why: "", type: "task", status: "open", priority: null, blocked_by: [], blocked_by_open: [], paths: [], tier: "sonnet",
    check: "tests", has_done_when: true, done_when: "", question: "", out: "", checks: ["true"], repo: "/r", file: "/f.md", map_title: map, map_order: 1, claimed_by: null,
    queued: false, state: "ready", reason: "ready", links: NO_LINKS, ...more,
  });
const state = (items: QueueItem[]): State => ({ queue: { items }, agents: {}, now: 0 }) as unknown as State;

function NoticeMirror(): React.JSX.Element {
  const notices = useNotices();
  return (
    <div>
      {notices.map((n) => (
        <div key={n.id} role={n.ok ? "status" : "alert"}>
          {n.words}
        </div>
      ))}
    </div>
  );
}

function makeStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() { return map.size; },
    clear: () => { map.clear(); },
    getItem: (k: string) => map.get(k) ?? null,
    key: (i: number) => [...map.keys()][i] ?? null,
    removeItem: (k: string) => { map.delete(k); },
    setItem: (k: string, v: string) => { map.set(k, v); },
  };
}

function Harness(props: {
  tickets: readonly TicketRow[] | null;
  finished?: readonly string[];
  items?: QueueItem[];
  scope?: { project: string; map: string };
  closeMap: (map: string) => Promise<Outcome>;
}): React.JSX.Element {
  const { tickets, closeMap } = props;
  const items = props.items ?? [];
  const scope = props.scope ?? { project: "", map: "" };
  const hidden = useHiddenMaps();
  const showAll = useShowAll();
  const s = state(items);
  const tree = sidebarTree(s, tickets, scope, undefined, hidden, showAll, props.finished);
  const board = {
    state: s,
    scope,
    tickets,
    down: false,
    busy: false,
    writes: { closeMap } as unknown as Writes,
  } as unknown as BoardData;
  return (
    <BoardContext value={board}>
      <SidebarColumn tree={tree} scope={scope} />
      <NoticeMirror />
    </BoardContext>
  );
}

let storage: Storage;

beforeEach(() => {
  storage = makeStorage();
  vi.stubGlobal("localStorage", storage);
  setShowAll(false);
});

afterEach(() => {
  vi.unstubAllGlobals();
  for (let i = 1; i < 50; i++) dismiss(i);
});

describe("Sidebar map menu: Close map and Hide", () => {
  it("shows Close map only on a map with no open ticket, on a row reached from the list, asks once, and posts the map", async () => {
    const closeMap = vi.fn((map: string): Promise<Outcome> => Promise.resolve({ ok: true, words: `Closed ${map}.` }));
    const rows = [ticket("repo/open", 1)];
    render(<Harness tickets={rows} finished={FINISHED} closeMap={closeMap} />); // nothing picked: the owner finds it in the list
    expect(screen.queryByRole("button", { name: "More for finished" })).toBeNull();
    expect(screen.getByText("1 more: 1 finished")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Show all/ }));

    // Open map has open tickets: no Close map item in its menu
    fireEvent.click(screen.getByRole("button", { name: "More for open" }));
    expect(screen.getByRole("menuitem", { name: "Hide" })).not.toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Close map" })).toBeNull();
    fireEvent.keyDown(screen.getByRole("menu", { name: "More for open" }), { key: "Escape" });

    // Finished map has 0 open tickets: Close map appears, asks once, and calls closeMap
    fireEvent.click(screen.getByRole("button", { name: "More for finished" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Close map" }));
    expect(screen.getByText("Close finished? It moves to the archive.")).not.toBeNull();
    expect(closeMap).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Close map" }));
    await waitFor(() => { expect(closeMap).toHaveBeenCalledWith("repo/finished"); });
  });

  it("offers no Close map while the ticket list is unread: a queued map only looks empty then", () => {
    const queued = { kind: "ticket", key: "demo/busy#1", map: "demo/busy", state: "queued" } as unknown as QueueItem;
    render(<Harness tickets={null} items={[queued]} closeMap={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "More for busy" }));
    expect(screen.getByRole("menuitem", { name: "Hide" })).not.toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Close map" })).toBeNull();
  });

  it("shows a refusal from POST /api/map/close as a toast", async () => {
    const closeMap = vi.fn((): Promise<Outcome> => Promise.resolve({ ok: false, words: "sbmap: 1 ticket(s) still open or claimed" }));
    render(<Harness tickets={[]} finished={FINISHED} scope={{ project: "repo", map: "repo/finished" }} closeMap={closeMap} />);

    fireEvent.click(screen.getByRole("button", { name: "More for finished" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Close map" }));
    fireEvent.click(screen.getByRole("button", { name: "Close map" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("sbmap: 1 ticket(s) still open or claimed");
  });

  it("hides a map, survives a reload via localStorage, and unhides under Show all", () => {
    const closeMap = vi.fn((): Promise<Outcome> => Promise.resolve({ ok: true, words: "Closed." }));
    const rows = [ticket("demo/alpha", 1), ticket("demo/beta", 1)];
    const { unmount } = render(<Harness tickets={rows} closeMap={closeMap} />);

    expect(screen.getByRole("button", { name: /^alpha/ })).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "More for alpha" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Hide" }));

    expect(screen.queryByRole("button", { name: /^alpha/ })).toBeNull();
    expect(JSON.parse(storage.getItem("sbhub.hiddenMaps") ?? "[]")).toEqual(["demo/alpha"]);

    // Simulate reload: unmount and remount with the same mocked storage
    unmount();
    render(<Harness tickets={rows} closeMap={closeMap} />);
    expect(screen.queryByRole("button", { name: /^alpha/ })).toBeNull();

    // Turn on Show all: hidden map appears with Unhide in its menu
    fireEvent.click(screen.getByRole("button", { name: /Show all/ }));
    expect(screen.getByRole("button", { name: /^alpha/ })).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "More for alpha" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Unhide" }));
    expect(JSON.parse(storage.getItem("sbhub.hiddenMaps") ?? "[]")).toEqual([]);
  });
});
