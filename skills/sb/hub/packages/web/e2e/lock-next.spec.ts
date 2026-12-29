import { expect, test } from "@playwright/test";

// Ticket 417: the board shows who has a lock somebody asked the next turn on, who is next and for how long.
// SB_E2E_SHOTS=<folder> saves pictures.
const at = new Date(2026, 11, 30, 14, 32).getTime() / 1000;
test.afterEach(async ({ request }) => {
  await request.post("/api/__restore");
});

test("the board shows who is next on Unity and for how long, and a holder past its time in red", async ({ page, request }) => {
  const shot = async (name: string): Promise<void> => {
    if (process.env.SB_E2E_SHOTS) await page.screenshot({ path: `${process.env.SB_E2E_SHOTS}/${name}.png` });
  };
  const line = page.getByTestId("hub-update");
  await request.post("/api/__locks", { data: {
    locks: { "unity:game": { by: "sb-hub landing demo/board#5", at } },
    lock_next: { "unity:game": [{ by: "tools/play:7@chat", minutes: 4 }, { by: "tools/compile:9@chat", minutes: 2 }] },
  } });
  await page.goto("/next/?view=run");
  await expect(line).toHaveText(/^Unity in game is with landing demo\/board#5 since \d\d:\d\d( [AP]M)?\. Next: tools\/play@chat for up to 4 min, then tools\/compile@chat for up to 2 min$/);
  await shot("next-turn");
  await request.post("/api/__locks", { data: {
    locks: { "unity:game": { by: "tools/play:7@chat", at, next: 4, over: true } }, lock_next: { "unity:game": [{ by: "demo/board#5" }] },
  } });
  await expect(line).toHaveText(/longer than the 4 min it asked for\. Next: demo\/board#5$/);
  await shot("past-its-time");
  await page.setViewportSize({ width: 375, height: 800 });
  await line.scrollIntoViewIfNeeded();
  await expect(line).toBeInViewport();
  await shot("past-its-time-phone");
  await request.post("/api/__locks", { data: {} });
  await expect(line).toHaveCount(0);
});
