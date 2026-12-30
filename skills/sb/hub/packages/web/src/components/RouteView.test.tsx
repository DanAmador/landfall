import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { addLinks, type LinkContext } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLink } from "@/lib/link.ts";
import { Board } from "./Board.tsx";

const bare: LinkContext = { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} };
/** Recorded from the real hub by its contract test. */
const fx = (name: string): { route: string; body: unknown } => JSON.parse(readFileSync(join(import.meta.dirname, "../../../contract/fixtures", name), "utf8")) as { route: string; body: unknown };
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const posted: unknown[] = [];
let wouldAdd = 1;

beforeEach(() => {
  posted.length = 0;
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
  vi.stubGlobal("fetch", vi.fn((input: string, init?: RequestInit) => {
    if (input.startsWith("/api/state")) return Promise.resolve(json(addLinks("GET /api/state", fx("state.json").body, bare)));
    if (input.startsWith("/api/route?")) return Promise.resolve(json({ ...(fx("route.json").body as object), would_add: wouldAdd }));
    if (input === "/api/queue/route") {
      posted.push(JSON.parse(init?.body as string));
      return Promise.resolve(json(addLinks("POST /api/queue/route", fx("queue-route.json").body, bare)));
    }
    return Promise.resolve(json({ ok: false, error: "not in this test" }, 404));
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  setLink({ goal: "" });
});

const routeGoal = (fx("route.json").body as { goal: string }).goal;
const open = (): void => {
  setLink({ goal: routeGoal });
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
};

describe("Route to here", () => {
  it("shows the count; one click posts the goal's key, and the toast names what was left out and why", async () => {
    wouldAdd = 1;
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Queue 1 ticket" }, { timeout: 8000 }));
    await waitFor(() => { expect(posted).toEqual([{ key: routeGoal }]); });
    expect(await screen.findByText("Queued 0 tickets. Left out: repo/two#7 (waits for you: a grilling ticket needs you).", undefined, { timeout: 8000 })).not.toBeNull();
  }, 30_000);

  it("has no queue button when nothing is left to queue", async () => {
    wouldAdd = 0;
    open();
    await screen.findByRole("heading", { name: "Route to Goal" }, { timeout: 8000 });
    expect(screen.queryByRole("button", { name: /^Queue \d/ })).toBeNull();
  }, 30_000);
});
