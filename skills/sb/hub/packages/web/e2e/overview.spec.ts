import { expect, test, type Page } from "@playwright/test";

// Home's Overview tab, what the bare link opens: tickets by stage, then a track per map whose every stop opens its ticket.
test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
});
const overview = (page: Page) => page.getByTestId("overview");
const track = (page: Page, map: string) => overview(page).locator(`[data-testid="overview-map"][data-map="${map}"]`);
const stops = (page: Page, map: string) => track(page, map).getByRole("list", { name: /^Tickets of/ }).locator("a[data-key]");

test("the bare link opens the overview: every ticket is at one stage, has one stop, and its counts show nowhere else", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto("/next/");
  await expect(page.getByRole("tab", { name: /^Overview/ })).toHaveAttribute("aria-selected", "true");
  await expect(overview(page)).toBeVisible();
  await expect(page.getByTestId("head-counts")).toHaveCount(0);
  await expect(stops(page, "demo/board").first()).toBeVisible();
  const counts = await overview(page).locator("[data-testid^='stage-']").evaluateAll((all) => all.map((b) => Number(/\d+/.exec(b.textContent)?.[0] ?? NaN)));
  const drawn = await overview(page).getByRole("list", { name: /^Tickets of/ }).locator("a[data-key]").count();
  expect(counts.reduce((a, b) => a + b, 0)).toBe(drawn);
  // a map with a worker on it comes first, and names what it works on
  await expect(overview(page).getByTestId("overview-map").first().locator("[data-kind=running]").first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("a stop opens its ticket over the overview, a map lists its tickets by name, and a stage lights its own", async ({ page }) => {
  await page.goto("/next/");
  const five = stops(page, "demo/board").and(page.locator("[data-key='demo/board#5']"));
  await expect(five).toHaveAttribute("href", /t=demo%2Fboard%235/); // a new tab opens the same ticket
  await five.click();
  await expect(page).toHaveURL(/t=demo%2Fboard%235/);
  await expect(page.getByRole("dialog")).toContainText("Run the board against the real hub");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(overview(page)).toBeVisible();

  const name = track(page, "demo/board").getByRole("button");
  await name.click();
  await expect(name).toHaveAttribute("aria-expanded", "true");
  const named = track(page, "demo/board").getByRole("list", { name: /by name$/ }).getByRole("link");
  await expect(named).toHaveCount(await stops(page, "demo/board").count());
  await expect(named.filter({ hasText: "Run the board against the real hub" })).toHaveCount(1);

  await page.getByTestId("stage-working").click();
  await expect(page.getByTestId("stage-working")).toHaveAttribute("aria-pressed", "true");
  await expect(five).not.toHaveClass(/opacity-20/);
  await expect(overview(page).locator("a[data-kind=next]").first()).toHaveClass(/opacity-20/);
});

test("a picked map shows its graph, and the Overview tab leads back to every map", async ({ page }) => {
  await page.goto("/next/?project=demo&map=demo%2Fboard");
  await expect(page.getByRole("tab", { name: /^Flow/ })).toHaveAttribute("aria-selected", "true");
  await page.getByRole("tab", { name: /^Overview/ }).click();
  await expect(overview(page)).toBeVisible();
  await expect(page).not.toHaveURL(/map=/);
});

test("on a phone the overview fits the screen's width and every stop is 40 px to tap", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/next/");
  await expect(stops(page, "demo/board").first()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  const small = await overview(page).locator("a[data-key]").evaluateAll((all) => all.filter((a) => a.getBoundingClientRect().height < 40).length);
  expect(small).toBe(0);
});
