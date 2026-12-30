import { mkdirSync } from "node:fs";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type TestInfo } from "@playwright/test";

function shotPath(info: TestInfo, name: string): string {
  const dir = process.env.SHOT_DIR;
  if (dir) {
    mkdirSync(dir, { recursive: true });
    return join(dir, name);
  }
  return info.outputPath(name);
}

test.afterEach(async ({ request }) => {
  await request.post("/api/__restore");
});

test("a ticket's Route to here shows both maps and queues the route in one click; axe finds no serious issue", async ({ page }, info) => {
  test.slow(); // a whole-page axe scan can pass 30 s on a loaded machine
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/next/?view=run&t=demo%2Fboard%232");
  await page.getByRole("dialog").getByRole("button", { name: "Route to here" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  const graph = page.getByTestId("route-graph");
  await expect(graph.getByTestId("route-frame")).toHaveCount(2);
  await expect(graph.getByRole("button", { name: /^Draw the shop window/ })).toBeVisible();
  await expect(graph.getByRole("button", { name: /^Draw the header/ })).toBeVisible();
  await expect(graph.locator("[data-goal]")).toContainText("Drag a ticket into the queue");
  const queue = page.getByRole("button", { name: "Queue 3 tickets" });
  await expect(queue).toBeVisible();
  await page.screenshot({ path: shotPath(info, "route-1440.png") });

  const r = await new AxeBuilder({ page }).analyze();
  expect(r.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);

  // a box opens its ticket's panel over the route
  await graph.getByRole("button", { name: /^Draw the shop window/ }).click();
  await expect(page.getByRole("dialog")).toContainText("Draw the shop window");
  await page.keyboard.press("Escape");

  await queue.click();
  await expect(page.getByRole("status").filter({ hasText: "Queued 3 tickets." })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Queue \d+ tickets?$/ })).toHaveCount(0);

  // the tab already picked leaves the route view
  await page.getByRole("tab", { name: /^Flow/ }).click();
  await expect(graph).toHaveCount(0);
});

test("the command menu and the map graph's menu offer the route; on a phone both frames and the goal fit", async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/next/?project=demo&map=demo%2Fboard");
  // a box of another map: its menu has only the route
  await page.getByTestId("map-graph").getByRole("button", { name: /^Pick the shop's fonts/ }).click({ button: "right" });
  await expect(page.getByRole("menuitem")).toHaveText(["Route to here"]);
  await page.keyboard.press("Escape");

  await page.keyboard.press("ControlOrMeta+k");
  await page.getByRole("option", { name: "Route to here…" }).click();
  await page.getByRole("option", { name: /^Drag a ticket into the queue.*demo\/board #2/ }).last().click();
  await expect(page.getByTestId("route-graph").getByTestId("route-frame")).toHaveCount(2);

  await page.setViewportSize({ width: 375, height: 812 });
  await page.reload();
  const graph = page.getByTestId("route-graph");
  await expect(graph.getByTestId("route-frame")).toHaveCount(2);
  for (const f of await graph.getByTestId("route-frame").all()) await expect(f).toBeInViewport();
  await page.screenshot({ path: shotPath(info, "route-375.png") });
  await expect(graph.locator("[data-goal]")).toBeInViewport();
});
