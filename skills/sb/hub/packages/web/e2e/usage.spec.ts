import { expect, test } from "@playwright/test";

/** The Agents view shows an Antigravity agent's tokens: agy prints no quota share, so it is shown, never paced. */
test("an account that shows no quota has its tokens of today in place of the bars", async ({ page }) => {
  await page.goto("/next/?view=agents");
  // the account list shows agy's tokens in place of the 5-hour and week bars it has no reading for
  const row = page.getByTestId("agents").locator('[data-account="agy"]');
  await expect(row.getByTestId("agy-tokens")).toBeVisible();
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^Today 1\.3M tokens over 3 runs · no quota share, not paced$/);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/accounts-agy.png` });
});

test("shows the agy quota limit and reset time on the account when limited_until is active", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { now: number; installed: Record<string, Record<string, unknown>> };
    if (body.installed.agy) {
      body.installed.agy.limited_until = body.now + 2 * 86400;
    }
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=agents");
  const row = page.getByTestId("agents").locator('[data-account="agy"]');
  await expect(row.getByTestId("account-now")).toHaveText(/^At its limit until \S+ .+$/);
  await expect(row.getByTestId("agy-tokens")).toHaveText(/^Today 1\.3M tokens over 3 runs/);
});

test("shows agy's 5-hour and weekly quota bars when agy usage readings are present", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { now: number; installed: Record<string, Record<string, unknown>> };
    if (body.installed.agy) {
      body.installed.agy.limited_until = null;
      body.installed.agy.usage = {
        five_hour: 0.08,
        five_hour_resets: body.now + 5400,
        seven_day: 0.03,
        seven_day_resets: body.now + 6 * 86400,
        at: body.now - 10,
      };
    }
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?view=agents");
  const row = page.getByTestId("agents").locator('[data-account="agy"]');
  await expect(row.getByTestId("bar-5 hours")).toContainText("8%");
  await expect(row.getByTestId("bar-week")).toContainText("3%");
  await expect(row.getByTestId("agy-tokens")).toHaveText("Today 1.3M tokens over 3 runs");
});

test("a signed-out account says since when and how to sign in, in place of its old usage", async ({ page }) => {
  await page.route("**/api/state", async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { now: number; installed: Record<string, Record<string, unknown>> };
    Object.assign(body.installed.main ?? {}, { login: "expired", login_at: body.now - 600, dir: "/home/me/.claude" });
    await route.fulfill({ response: res, json: body });
  });
  await page.goto("/next/?rt=flow");
  const tab = page.getByRole("tab", { name: /^Agents\b/ });
  await expect(tab).toHaveAccessibleName(/main signed out$/); // the dot on the tab, said in words
  await expect(page.getByTestId("agents-dot")).toBeVisible();
  await tab.click();
  const row = page.getByTestId("agents").locator('[data-account="main"]');
  await expect(row.getByTestId("account-now")).toHaveText(/^Signed out since /);
  await expect(row.getByTestId("sign-in")).toContainText("CLAUDE_CONFIG_DIR=/home/me/.claude claude");
  await expect(row.getByTestId("sign-in")).toContainText("then type /login");
  await expect(row.getByTestId("bar-5 hours")).toHaveCount(0);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/agents-signed-out.png` });
  await page.setViewportSize({ width: 375, height: 800 });
  // polled: the page re-fits a moment after the resize
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/agents-signed-out-phone.png` });
});

/** The time zone where it is now between midnight and one: the chart's newest day starts at its right edge there. */
function justAfterMidnight(): string {
  const utc = new Date().getUTCHours();
  if (utc === 0) return "Etc/GMT";
  return utc <= 12 ? `Etc/GMT+${String(utc)}` : `Etc/GMT-${String(24 - utc)}`; // Etc/GMT+5 is five hours behind UTC
}

for (const [scheme, width, zone] of [["light", 1440, undefined], ["dark", 375, justAfterMidnight()]] as const) {
  test.describe(() => {
    if (zone !== undefined) test.use({ timezoneId: zone });
    test(`the Agents view explains itself: who can work, a box for each ticket that fits, the last days in words (${scheme}, ${String(width)} px)`, async ({ page, request }) => {
      const { default: AxeBuilder } = await import("@axe-core/playwright");
      await request.post("/api/__windows");
      // an account with room: its tickets cost little, as the hub learns after a few
      await page.route("**/api/state*", async (route) => {
        const res = await route.fetch();
        const body = (await res.json()) as { now: number; installed: Record<string, { costs?: unknown }>; windows?: { accounts: { windows: { end: number }[] }[] } };
        // one minute into the new day whenever this runs: only then is its line in the chart at the very edge
        if (zone !== undefined) body.now -= (body.now % 3600) - 60;
        // the recorded windows, moved so that the last one ended an hour ago
        const ends = body.windows?.accounts.flatMap((a) => a.windows) ?? [];
        const by = body.now - 3600 - Math.max(...ends.map((w) => w.end));
        for (const w of ends) w.end += by;
        if (body.installed.main !== undefined) body.installed.main.costs = { sonnet: { avg: 0.05, n: 9 }, opus: { avg: 0.1, n: 9 } };
        await route.fulfill({ response: res, json: body });
      });
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/next/?view=agents");
      const models = page.getByTestId("agents");
      await expect(models.getByTestId("pool-title")).toContainText(/accounts? can work/);
      const five = models.locator('[data-account="main"]').getByTestId("bar-5 hours");
      await expect(five.getByTestId("room").first()).toBeVisible();
      await five.getByRole("button").hover();
      await expect(page.getByRole("tooltip")).toContainText("% used");
      await five.getByRole("button").click(); // the click leaves open what hover opened
      await page.waitForTimeout(300);
      await expect(page.getByRole("tooltip")).toContainText("% used");
      await page.keyboard.press("Escape");
      await expect(page.getByRole("tooltip")).toHaveCount(0);
      await expect(models).toBeVisible(); // Escape closed the explanation alone
      await models.getByRole("button", { name: /95% of the limit used/ }).click();
      await expect(models.getByTestId("window-words")).toContainText("95% of the limit used");
      await page.keyboard.press("ArrowLeft");
      await expect(models.getByTestId("window-words")).toContainText("80% of the limit used");
      expect(await models.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(true);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      if (process.env.SB_E2E_SHOTS) await page.getByRole("region", { name: /^Last \d+ days$/ }).screenshot({ path: `${process.env.SB_E2E_SHOTS}/last-days-${String(width)}.png` });
      const bad = (await new AxeBuilder({ page }).include('[data-testid="agents"]').analyze()).violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
      await request.post("/api/__restore");
    });
  });
}
