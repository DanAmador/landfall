import { expect, test, type Page } from "@playwright/test";

/** SB_E2E_SHOTS=<folder> saves pictures. */
const shot = async (page: Page, name: string): Promise<void> => {
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/${name}.png` });
};

// With a second computer on the list, the Overview and the Flow say what each one does now, and a ticket says where it is.
test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
  await request.post("/api/__locks", { data: {} });
});
const place = (page: Page, name: string) => page.getByTestId("places").locator(`[data-place="${name}"]`);

test("with this computer only, nothing names one", async ({ page }) => {
  await page.goto("/next/");
  await expect(page.getByTestId("overview")).toBeVisible();
  await expect(page.getByTestId("places")).toHaveCount(0);
  await expect(page.getByTestId("where")).toHaveCount(0);
});

test("each computer shows its tickets and its Unity, on the Overview and on the Flow", async ({ page, request }) => {
  const state = (await (await request.get("/api/state")).json()) as { queue: { items: { key: string; state: string; kind: string }[] } };
  const on = state.queue.items.filter((i) => i.state === "running" && i.kind === "ticket").map((i) => i.key);
  const there = on[0] ?? "";
  expect(there).not.toBe("");
  await request.post("/api/devices/add", { data: { host: "me@laptop" } });
  await request.post("/api/__locks", { data: { locks: { "unity:demo@laptop": { by: `sb-hub elsewhere ${there} 0123456789abcdef0123456789abcdef`, at: 1 } } } });
  await page.goto("/next/");
  await expect(place(page, "laptop").locator(`[data-key="${there}"]`)).toBeVisible();
  await expect(place(page, "laptop").getByTestId("place-unity")).toHaveText("Unity is in use");
  await expect(place(page, "").locator(`[data-key="${there}"]`)).toHaveCount(0);
  await expect(page.getByTestId("overview").locator("[data-where=laptop]")).toHaveCount(1);
  await shot(page, "where-overview");

  await page.getByRole("tab", { name: /^Flow/ }).click();
  await expect(page.getByTestId("places")).toBeVisible();
  await expect(page.getByTestId("card-where").filter({ hasText: "On laptop: 1" })).toHaveCount(1);
  await page.goto(`/next/?rt=flow&fm=${encodeURIComponent(there.split("#")[0] ?? "")}`);
  await expect(page.locator(`.react-flow__node[data-id="${there}"]`).locator("[data-where=laptop]")).toBeVisible();
  await shot(page, "where-flow");

  await place(page, "laptop").locator(`[data-key="${there}"]`).click();
  await expect(page.getByTestId("docked-ticket").or(page.getByRole("dialog")).first().locator("[data-where=laptop]").first()).toBeVisible();
});

test("on a phone the computers stack and fit the width", async ({ page, request }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await request.post("/api/devices/add", { data: { host: "me@laptop" } });
  await page.goto("/next/");
  await expect(place(page, "laptop")).toBeVisible();
  const wide = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(wide).toBeLessThanOrEqual(375);
});
