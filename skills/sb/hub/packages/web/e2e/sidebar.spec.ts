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

test("the sidebar hides maps without work by default, opens a project's rest across reloads, and loads old act=1 links", async ({ page }, info) => {
  await page.route("**/api/tickets", async (route) => {
    const res = await route.fetch();
    const rows = (await res.json()) as Record<string, unknown>[];
    const base = rows.find((r) => r.map === "demo/board");
    if (base) {
      rows.push(
        { ...base, map: "demo/stuck", map_title: "A stuck map", num: 1, state: "waits for you", reason: "a grilling ticket needs you", queued: false, file: "/vault/demo/stuck/issues/1.md" },
        { ...base, map: "demo/later", map_title: "A blocked map", num: 1, state: "blocked", reason: "after demo/board#1", queued: false, file: "/vault/demo/later/issues/1.md" },
        { ...base, map: "quiet/hold", map_title: "Held map", num: 1, state: "blocked", reason: "after demo/board#1", queued: false, file: "/vault/quiet/hold/issues/1.md" },
      );
    }
    await route.fulfill({ response: res, json: rows });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/next/?view=run");
  const side = page.getByRole("navigation", { name: "Projects and maps" });

  // Active only switch is gone; maps without work are hidden behind the per-project rest line
  await expect(side.getByRole("switch", { name: "Active only" })).toHaveCount(0);
  await expect(side.getByRole("button", { name: /^board / })).toBeVisible();
  await expect(side.getByRole("button", { name: /^stuck/ })).toHaveCount(0);
  await expect(side.getByRole("button", { name: /^hold/ })).toHaveCount(0);
  const demoMore = side.getByRole("button", { name: "2 more: 1 waits for you, 1 blocked" });
  await expect(demoMore).toHaveAttribute("aria-expanded", "false");
  await expect(side.getByRole("button", { name: "1 more: 1 blocked" })).toBeVisible();
  await page.screenshot({ path: shotPath(info, "sidebar-1440-closed.png") });

  // Open demo's rest: dimmed maps appear with their reasons
  await demoMore.click();
  await expect(demoMore).toHaveAttribute("aria-expanded", "true");
  await expect(side.getByRole("button", { name: /^stuck.*waits for you/ })).toBeVisible();
  await expect(side.getByRole("button", { name: /^later.*blocked/ })).toBeVisible();
  await page.screenshot({ path: shotPath(info, "sidebar-1440-open.png") });

  // Reload: demo's rest stays open
  await page.reload();
  await expect(side.getByRole("button", { name: "2 more: 1 waits for you, 1 blocked" })).toHaveAttribute("aria-expanded", "true");
  await expect(side.getByRole("button", { name: /^stuck.*waits for you/ })).toBeVisible();

  // Old link with act=1 still opens the page cleanly
  await page.goto("/next/?view=run&act=1");
  await expect(side.getByRole("button", { name: /^board / })).toBeVisible();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("on a phone the sidebar folds maps without work and opens a project's rest", async ({ page }, info) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.route("**/api/tickets", async (route) => {
    const res = await route.fetch();
    const rows = (await res.json()) as Record<string, unknown>[];
    const base = rows.find((r) => r.map === "demo/board");
    if (base) {
      rows.push(
        { ...base, map: "demo/stuck", map_title: "A stuck map", num: 1, state: "waits for you", reason: "a grilling ticket needs you", queued: false, file: "/vault/demo/stuck/issues/1.md" },
        { ...base, map: "demo/later", map_title: "A blocked map", num: 1, state: "blocked", reason: "after demo/board#1", queued: false, file: "/vault/demo/later/issues/1.md" },
        { ...base, map: "quiet/hold", map_title: "Held map", num: 1, state: "blocked", reason: "after demo/board#1", queued: false, file: "/vault/quiet/hold/issues/1.md" },
      );
    }
    await route.fulfill({ response: res, json: rows });
  });
  await page.goto("/next/?view=run");
  await page.getByRole("button", { name: "Projects and maps" }).click();
  const nav = page.getByRole("navigation", { name: "Projects and maps" });
  const more = nav.getByRole("button", { name: "2 more: 1 waits for you, 1 blocked" });
  await expect(more).toBeVisible();
  await expect(nav.getByRole("button", { name: /^stuck/ })).toHaveCount(0);
  await page.screenshot({ path: shotPath(info, "sidebar-375-closed.png") });
  await more.click();
  await expect(nav.getByRole("button", { name: /^stuck.*waits for you/ })).toBeVisible();
  await page.screenshot({ path: shotPath(info, "sidebar-375-open.png") });
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("a map can be hidden, shown under Show all with Unhide, a finished one closed, and axe finds no serious issue on the list", async ({ page }, info) => {
  test.slow();
  let finished = ["demo/finished"];
  await page.route("**/api/maps/finished", (route) => route.fulfill({ json: finished }));
  await page.route("**/api/map/close", (route) => {
    const { map } = route.request().postDataJSON() as { map: string };
    finished = finished.filter((m) => m !== map);
    return route.fulfill({ json: { ok: true } });
  });
  await page.route("**/api/tickets", async (route) => {
    const res = await route.fetch();
    const rows = (await res.json()) as Record<string, unknown>[];
    const base = rows.find((r) => r.map === "demo/board");
    if (base) {
      rows.push(
        { ...base, map: "demo/extra", map_title: "Extra map", num: 1, state: "ready", reason: "ready", queued: false, file: "/vault/demo/extra/issues/1.md" },
        { ...base, map: "demo/stuck", map_title: "A stuck map", num: 1, state: "waits for you", reason: "a grilling ticket needs you", queued: false, file: "/vault/demo/stuck/issues/1.md" },
      );
    }
    await route.fulfill({ response: res, json: rows });
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/next/?view=run");
  const side = page.getByRole("navigation", { name: "Projects and maps" });
  await expect(side.getByRole("button", { name: /^extra / })).toBeVisible();

  // Hide demo/extra from its row menu
  await side.getByRole("button", { name: "More for extra" }).click();
  await page.getByRole("menuitem", { name: "Hide" }).click();
  await expect(side.getByRole("button", { name: /^extra / })).toHaveCount(0);
  await page.screenshot({ path: shotPath(info, "sidebar-default.png") });

  const defaultAxe = await new AxeBuilder({ page }).include('nav[aria-label="Projects and maps"]').analyze();
  expect(defaultAxe.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);

  // Turn on Show all: hidden map and folded map both appear
  await side.getByRole("button", { name: /Show all/ }).click();
  await expect(side.getByRole("button", { name: /^extra/ })).toBeVisible();
  await expect(side.getByRole("button", { name: /^stuck/ })).toBeVisible();
  await page.screenshot({ path: shotPath(info, "sidebar-show-all.png") });

  const showAllAxe = await new AxeBuilder({ page }).include('nav[aria-label="Projects and maps"]').analyze();
  expect(showAllAxe.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);

  // The finished map has a row to close: it asks once, then leaves the list
  await side.getByRole("button", { name: "More for finished" }).click();
  await page.getByRole("menuitem", { name: "Close map" }).click();
  await expect(page.getByText("Close finished? It moves to the archive.")).toBeVisible();
  await page.screenshot({ path: shotPath(info, "close-map-asks.png") });
  await page.getByRole("dialog").getByRole("button", { name: "Close map" }).click();
  await expect(side.getByRole("button", { name: /^finished/ })).toHaveCount(0);

  // Unhide restores demo/extra to the default list
  await side.getByRole("button", { name: "More for extra" }).click();
  await page.getByRole("menuitem", { name: "Unhide" }).click();
  await side.getByRole("button", { name: /Show all/ }).click();
  await expect(side.getByRole("button", { name: /^extra / })).toBeVisible();
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
