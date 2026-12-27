import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { addLinks, WindowUse } from "@sb-hub/contract";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Board } from "./Board.tsx";

const contract = join(import.meta.dirname, "../../../contract/fixtures");
/** The figures the hub's own code worked out from a night of events (tests/test_hub_window.py records them). */
const figures = WindowUse.parse(JSON.parse(readFileSync(join(contract, "state/windows.json"), "utf8")));
const state = (windows: unknown): unknown => {
  const fx = JSON.parse(readFileSync(join(contract, "state.json"), "utf8")) as { route: string; body: object };
  return addLinks(fx.route as "GET /api/state", { ...fx.body, now: Math.max(...figures.accounts.flatMap((a) => a.windows.map((w) => w.end))), windows }, { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
};
const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.stubGlobal("ResizeObserver", class { observe(): void { /* nothing */ } unobserve(): void { /* nothing */ } disconnect(): void { /* nothing */ } });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const app = (windows: unknown): void => {
  vi.stubGlobal("fetch", vi.fn((input: string) => Promise.resolve(input.startsWith("/api/state") ? json(state(windows)) : json({ ok: false }, 404))));
  render(<QueryClientProvider client={new QueryClient()}><Board /></QueryClientProvider>);
};

const openAgents = async (): Promise<void> => {
  fireEvent.mouseDown(await screen.findByRole("tab", { name: /^Agents/ }), { button: 0 });
  await screen.findByTestId("agents");
};

describe("how well the five-hour limits were used", () => {
  it("is in the Agents view: how busy, what was used, and each account's windows, one of them in words", async () => {
    app(figures);
    await openAgents();
    expect(screen.getByRole("button", { name: `${String(Math.round((figures.share ?? 0) * 100))}% busy of the time an agent worked. What this means` })).not.toBeNull();
    for (const a of figures.accounts) {
      const chart = screen.getByRole("list", { name: `Windows of ${a.name}` });
      expect(within(chart).getAllByRole("listitem")).toHaveLength(a.windows.length);
    }
    fireEvent.click(screen.getByRole("button", { name: /95% of the limit used; an agent worked 4.5 of the 4.7 hours/ }));
    expect(screen.getByTestId("window-words").textContent).toMatch(/^main\. From .+: 95% of the limit used/);
  });

  it("explains a number on a tap", async () => {
    app(figures);
    await openAgents();
    fireEvent.click(screen.getByRole("button", { name: /% used of each five-hour limit/ }));
    expect(screen.getByRole("tooltip").textContent).toMatch(/^How full a five-hour limit was/);
    fireEvent.scroll(screen.getByTestId("agents"));
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("is left out while the hub has no reading", async () => {
    app({ ...figures, share: null, accounts: [] });
    await openAgents();
    expect(screen.queryByTestId("usage-history")).toBeNull();
  });
});
