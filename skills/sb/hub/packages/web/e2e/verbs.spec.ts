/**
 * Each verb on the thing it belongs to (ticket 338): Explain answers in place; Bring it home, Close and Hand off open a
 * Claude chat with the `/sb` line in it and do nothing by themselves.
 */
import { readFileSync } from "node:fs";
import { expect, test, type Locator, type Page } from "@playwright/test";

test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  await request.post("/api/__restore");
});

/** What the fixture's quick session answers: recorded from a real hub by test_contract_fixtures. */
const ANSWER = (JSON.parse(readFileSync(new URL("../../contract/fixtures/quick.json", import.meta.url), "utf8")) as { body: { answer: string } }).body.answer;

/** The `/sb` line a chat link fills in. */
const line = async (link: Locator): Promise<string> => {
  const href = (await link.getAttribute("href")) ?? "";
  expect(href).toMatch(/^claude:\/\/code\/new\?/);
  return new URL(href).searchParams.get("q") ?? "";
};

/** A picture of the screen, for the report, when SB_SHOTS names a folder. */
const shot = async (page: Page, name: string): Promise<void> => {
  if (process.env.SB_SHOTS) await page.screenshot({ path: `${process.env.SB_SHOTS}/${name}.png` });
};

test("Explain on a failed ticket asks the hub about it and shows the answer in its panel", async ({ page, request }) => {
  await request.post("/api/__fell");
  await page.goto("/next/?view=run&fm=demo%2Fboard&t=demo%2Fboard%232");
  const panel = page.getByTestId("docked-ticket");
  await expect(panel.getByText("Drag a ticket into the queue").first()).toBeVisible();
  const sent = page.waitForRequest((r) => r.url().endsWith("/api/quick") && r.method() === "POST");
  await panel.getByRole("button", { name: "Explain" }).click();
  expect((await sent).postDataJSON()).toEqual({ words: "explain this: ticket demo/board#2 “Drag a ticket into the queue” failed: ended without a commit", on: { project: "demo", map: "demo/board", ticket: "demo/board#2" } });
  await expect(panel.getByTestId("answer")).toContainText(ANSWER.split("\n")[0]?.replace(/[*`#]/g, "").slice(0, 30) ?? "");
});

test("Explain on a question answers under its card", async ({ page }) => {
  await page.goto("/next/?rt=todo");
  const card = page.getByRole("article", { name: /^Question from/ }).first();
  await card.getByRole("button", { name: "Explain" }).click();
  await expect(card.getByTestId("answer")).toContainText(ANSWER.split("\n")[0]?.replace(/[*`#]/g, "").slice(0, 30) ?? "");
});

test("Bring it home beside work stuck on a branch opens a chat with /sb land", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/next/?rt=todo");
  const link = page.getByTestId("home-not-landed").getByRole("link", { name: "Bring it home" });
  await expect(link).toHaveCount(1);
  expect(await line(link)).toBe("/sb land sb/demo-board-006");
  await link.scrollIntoViewIfNeeded();
  await shot(page, "bring-home-375");
});

test("Close shows only on a map with no open ticket, and opens a chat with /sb close", async ({ page }) => {
  const head = page.getByTestId("map-head");
  await page.goto("/next/?project=demo&map=demo%2Fboard");
  await expect(head.getByRole("button", { name: "Queue this map" })).toBeVisible();
  await expect(head.getByRole("link", { name: "Close the map" })).toHaveCount(0);
  // the same map with every ticket ended
  await page.route(/\/api\/map\?/, async (route) => {
    const res = await route.fetch();
    const body = (await res.json()) as { tickets: { status: string; state: string }[] };
    body.tickets = body.tickets.map((t) => ({ ...t, status: "resolved", state: "done" }));
    await route.fulfill({ response: res, json: body });
  });
  await page.reload();
  expect(await line(head.getByRole("link", { name: "Close the map" }))).toBe("/sb close demo/board");
  await shot(page, "close-map-1440");
});

test("Hand off on a chat's row opens a chat with /sb handoff", async ({ page }) => {
  await page.goto("/next/?view=run");
  const link = page.getByTestId("other-chats").getByRole("link", { name: "Hand off" }).first();
  expect(await line(link)).toMatch(/^\/sb handoff the chat “.+” \(session .+\)$/);
  await link.scrollIntoViewIfNeeded();
  await shot(page, "hand-off-1440");
});
