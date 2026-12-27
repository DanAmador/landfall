import { join } from "node:path";
import { expect, test } from "@playwright/test";

/** A hub answer with the server's problem header: the board still draws, and a quiet line names the field (ticket 152).
 * SB_SHOTS=<folder> saves a picture at phone and desktop width. */
const SHOTS = process.env.SB_SHOTS;

for (const [name, width, height] of [["375", 375, 812], ["1440", 1440, 900]] as const) {
  test(`the board draws and the banner names the field, at ${name} px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.route(/\/api\/state/, async (route) => {
      const real = await route.fetch();
      await route.fulfill({ response: real, headers: { ...real.headers(), "x-hub-problem": "locks.unity.tree" } });
    });
    await page.goto("/next/?view=run");
    await expect(page.getByText("the hub sent something this page does not know: locks.unity.tree")).toBeVisible();
    await expect(page.getByText(/The hub is not answering/)).toHaveCount(0);
    if (SHOTS) await page.screenshot({ path: join(SHOTS, `banner-${name}.png`) });
  });
}

// Finish it (ticket 352): the review found the landed work short, and one press sends the ticket on
for (const [name, width, height] of [["375", 375, 812], ["1440", 1440, 900]] as const) {
  test(`Finish it queues a ticket the review found short, at ${name} px`, async ({ page }) => {
    await page.request.post("/api/__short");
    try {
      await page.setViewportSize({ width, height });
      await page.goto("/next/?rt=todo");
      await page.getByTestId("home-landed").locator("summary").first().click();
      const row = page.getByTestId("home-list").locator("li[data-key='other/site#1']");
      const finish = row.getByRole("button", { name: "Finish it" });
      await expect(finish).toBeVisible();
      await expect(row.getByRole("button", { name: /Good enough|Run again/ })).toHaveCount(0);
      await row.getByRole("button", { name: /^More for/ }).click();
      const menu = page.getByRole("menu");
      await expect(menu.getByRole("menuitem", { name: "Good enough, close it" })).toBeVisible();
      await expect(menu.getByRole("menuitem", { name: "Run again" })).toBeVisible();
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `finish-home-${name}.png`), animations: "disabled" });
      // the ticket panel leads with it too
      await menu.getByRole("menuitem", { name: "Show details" }).click();
      const panel = page.getByRole("dialog");
      await expect(panel.getByRole("button", { name: "Finish it" })).toBeVisible();
      await panel.getByRole("button", { name: /^More for/ }).click();
      await expect(page.getByRole("menuitem", { name: "Run again" })).toBeVisible();
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `finish-panel-${name}.png`), animations: "disabled" });
      await page.keyboard.press("Escape");
      await panel.getByRole("button", { name: "Finish it" }).click();
      await expect(page.getByText(/^Sent on: one more try, told only what the review found missing/)).toBeVisible();
      const items = ((await (await page.request.get("/api/state")).json()) as { queue: { items: { key: string; state: string; finish?: boolean }[] } }).queue.items;
      expect(items.filter((i) => i.key === "other/site#1")).toMatchObject([{ state: "queued", finish: true }]);
      expect(items.find((i) => i.state === "queued")?.key).toBe("other/site#1"); // first in line
    } finally {
      await page.request.post("/api/__restore");
    }
  });
}

// a conflict the merge fixer gave up on fails no check: the hub refuses Finish it there, so Land again leads
test("a ticket that could not land leads with Land again, never Finish it", async ({ page }) => {
  await page.request.post("/api/__restore");
  await page.request.post("/api/__fell");
  try {
    await page.route(/\/api\/state/, async (route) => {
      const real = await route.fetch();
      if (!real.ok()) { await route.fulfill({ response: real }); return; }
      const s = (await real.json()) as { queue: { items: { key: string }[] } };
      const note = "could not land: merging main into sb/demo-board-2 conflicts in web/list.ts; the merge fixer ran past 30 minutes and was stopped. No worker runs again for it: its work stays on branch sb/demo-board-2.";
      s.queue.items = s.queue.items.map((i) => (i.key === "demo/board#2" ? { ...i, note, commit: "85bfcc87b", tree: "/tmp/demo-board-2", outcome: "broken_checkout" } : i));
      await route.fulfill({ response: real, json: s });
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/next/?view=run&t=demo%2Fboard%232");
    const panel = page.getByTestId("docked-ticket");
    await expect(panel.getByRole("button", { name: "Land again" })).toBeVisible();
    await expect(panel.getByRole("button", { name: "Finish it" })).toHaveCount(0);
    if (SHOTS) await page.screenshot({ path: join(SHOTS, "conflict-panel-1440.png"), animations: "disabled" });
  } finally {
    await page.request.post("/api/__restore");
  }
});

// a failed ticket's panel (ticket 338): the reason in words, the raw line under Details, one main button and one menu
for (const [name, width, height] of [["1440", 1440, 900], ["375", 375, 812]] as const) {
  test(`a failed ticket opened from the graph says why and Run again queues it, at ${name} px`, async ({ page }) => {
    await page.request.post("/api/__restore");
    await page.request.post("/api/__fell");
    try {
      await page.setViewportSize({ width, height });
      await page.goto("/next/?view=run&fm=demo%2Fboard");
      // below 768 px the map is a list, not a graph
      const box = width < 768 ? page.locator("[data-key='demo/board#2'], button").filter({ hasText: "Drag a ticket into the queue" }).first() : page.getByTestId("night-graph").locator(".react-flow__node-box").filter({ hasText: "Drag a ticket into the queue" });
      await box.click();
      const panel = width < 1280 ? page.getByRole("dialog") : page.getByTestId("docked-ticket");
      await expect(panel.getByText("ended without a commit", { exact: true }).first()).toBeVisible();
      await expect(panel.getByText("no commit after 85bfcc87b")).toBeHidden();
      await expect(panel.getByRole("button", { name: "Queue it" })).toHaveCount(0);
      await expect(panel.getByRole("button", { name: /^(Comment|Done|Drop|Model)$/ })).toHaveCount(0);
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `failed-panel-${name}.png`), animations: "disabled" });
      await panel.getByRole("button", { name: /^More for/ }).click();
      await expect(page.getByRole("menu").getByRole("menuitem").last()).toHaveText("Drop");
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `failed-more-${name}.png`), animations: "disabled" });
      await page.keyboard.press("Escape");
      await panel.getByText("Details", { exact: true }).click();
      await expect(panel.getByText("no commit after 85bfcc87b")).toBeVisible();
      await panel.getByRole("button", { name: "Run again" }).click();
      await expect.poll(async () => ((await (await page.request.get("/api/state")).json()) as { queue: { items: { key: string; state: string }[] } }).queue.items.find((i) => i.key === "demo/board#2")?.state).toBe("queued");
      await expect(panel.getByTestId("sheet-badge")).toHaveText("queued");
    } finally {
      await page.request.post("/api/__restore");
    }
  });
}

test("a landed ticket's panel has no Run again", async ({ page }) => {
  await page.request.post("/api/__restore");
  await page.goto("/next/?view=run&fm=demo%2Fboard&t=demo%2Fboard%237");
  const panel = page.getByTestId("docked-ticket");
  await expect(panel.getByText("0123456789abcdef".slice(0, 9)).first()).toBeVisible();
  await expect(panel.getByRole("button", { name: "Run again" })).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "Queue it" })).toHaveCount(0);
  // one whose review found it short: Finish it leads, and Run again is only in the menu
  await page.request.post("/api/__short");
  try {
    await page.goto("/next/?view=run&t=other%2Fsite%231");
    await expect(panel.getByRole("button", { name: "Finish it" })).toBeVisible();
    await expect(panel.getByRole("button", { name: "Run again" })).toHaveCount(0);
  } finally {
    await page.request.post("/api/__restore");
  }
});
