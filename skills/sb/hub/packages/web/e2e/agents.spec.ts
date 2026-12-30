/**
 * The Agents view on what the hub itself wrote: its recorded state and its recorded list of models per account
 * (contract/fixtures, written by tests/test_contract_fixtures.py). A pick is posted, shows, and goes back to the newest.
 */
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { addLinks, AgentsModelsAnswer, type State } from "@sb-hub/contract";

const body = (name: string): object => (JSON.parse(readFileSync(new URL(`../../contract/fixtures/${name}.json`, import.meta.url), "utf8")) as { body: object }).body;
const list = AgentsModelsAnswer.parse(body("agents-models")).accounts;
const posted = async (page: Page): Promise<unknown[]> => ((await (await page.request.get("/api/__calls")).json()) as { agentModel: unknown[] }).agentModel;

test.beforeEach(async ({ page }) => {
  await page.request.post("/api/__restore");
  const state = addLinks("GET /api/state", body("state"), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} });
  await page.route("**/api/state*", (route) => route.fulfill({ json: state }));
});

test("picks another model for one account and size, sees it, then goes back to the newest", async ({ page }) => {
  await page.goto("/next/?rt=flow");
  await page.getByRole("tab", { name: /^Agents\b/ }).click();
  const menu = page.getByRole("combobox", { name: "Smart model of agy" });
  const agy = list.agy;
  if (agy === undefined) throw new Error("the hub's recorded list has no agy");
  const newest = `Newest: ${agy.sizes.opus.model}`;
  // Newest first, then every name in the hub's order
  await expect(menu.locator("option")).toHaveText([newest, ...agy.offered]);
  await expect(menu.locator("option:checked")).toHaveText(newest);
  const other = agy.offered.find((m) => m !== agy.sizes.opus.model) ?? "";
  const before = (await posted(page)).length;
  await menu.selectOption(other);
  await expect.poll(async () => (await posted(page)).slice(before)).toEqual([{ name: "agy", tier: "opus", model: other }]);
  await expect(menu).toBeEnabled();
  await expect(menu.locator("option:checked")).toHaveText(other);
  // it is the hub's answer, not the page's memory
  await page.reload();
  await expect(menu.locator("option:checked")).toHaveText(other);
  await menu.selectOption({ label: "Newest" });
  await expect.poll(async () => (await posted(page)).slice(before + 1)).toEqual([{ name: "agy", tier: "opus", model: null }]);
  await expect(menu.locator("option:checked")).toHaveText(newest);
});

test("a refused pick goes back to the model that runs and says why", async ({ page }) => {
  await page.route("**/api/agents/model", (route) => route.fulfill({ status: 400, json: { error: "agy does not offer that" } }));
  await page.goto("/next/?view=agents");
  const menu = page.getByRole("combobox", { name: "Fast model of agy" });
  await menu.selectOption({ index: 1 });
  await expect(page.getByText("agy does not offer that")).toBeVisible();
  await expect(menu).toHaveValue("");
});

test("an account whose list is empty names its three models, with no menu and the reason", async ({ page }) => {
  await page.goto("/next/?view=agents");
  const codex = page.locator('[data-testid="account-line"][data-account="codex"]');
  for (const tier of ["haiku", "sonnet", "opus"] as const) await expect(codex.getByTestId(`model-${tier}`)).toContainText(list.codex?.sizes[tier].model ?? "?");
  await expect(codex.getByRole("group", { name: "Models of codex" }).getByRole("combobox")).toHaveCount(0);
  await expect(codex.getByTestId("no-models")).toContainText(list.codex?.why ?? "?");
});

test("the phone page shows every account's models and changes nothing", async ({ page }) => {
  // the phone server gives the same page and the same reads under /v/<token>/
  const html = await (await page.request.get("/next/")).text();
  await page.route(/\/v\/test-token\/(\?.*)?$/, (route) => route.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/v/test-token/api/**", async (route) => {
    const url = route.request().url();
    if (url.includes("/api/state")) await route.fallback(); // the recorded one
    else await route.continue({ url: url.replace("/v/test-token", "") });
  });
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto("/v/test-token/?view=agents");
  const agents = page.getByTestId("agents");
  for (const [name, a] of Object.entries(list)) {
    const row = agents.locator(`[data-testid="account-line"][data-account="${name}"]`);
    for (const tier of ["haiku", "sonnet", "opus"] as const) await expect(row.getByTestId(`model-${tier}`)).toContainText(new RegExp(a.sizes[tier].model, "i"));
  }
  await expect(agents.getByRole("group", { name: /^Models of / }).getByRole("combobox")).toHaveCount(0);
  for (const c of await agents.locator("select, [role=switch], [role=checkbox]").all()) await expect(c).toBeDisabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("sets a recorded project's device and limit in the same row", async ({ page }) => {
  const devices = body("devices") as { projects: { path: string; name: string; device: string | null }[] };
  await page.route("**/api/devices", (route) => route.fulfill({ json: devices }));
  let home: unknown;
  await page.route("**/api/devices/home", async (route) => {
    home = route.request().postDataJSON();
    for (const p of devices.projects) p.device = null;
    await route.fulfill({ json: devices });
  });
  await page.goto("/next/?view=agents");
  const row = page.locator('[data-testid="repo-line"][data-repo="repo"]');
  await row.getByLabel("Where repo runs").selectOption("");
  expect(home).toEqual({ repo: "/fixture/repo", name: null });
  const before = await page.request.get("/api/__calls").then((r) => r.json()) as { parallel: unknown[] };
  await row.getByLabel("Agents at once in repo").selectOption("3");
  await expect.poll(async () => ((await (await page.request.get("/api/__calls")).json()) as { parallel: unknown[] }).parallel.slice(before.parallel.length)).toEqual([{ repo: "/fixture/repo", n: 3 }]);
});

test("the line names the ticket that holds the queue, on Agents and in the run's head, and opens it", async ({ page }) => {
  // the recorded queue, unpaused: the first ticket is free and the others come after it
  const recorded = addLinks("GET /api/state", body("state"), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }) as State;
  const [first, ...rest] = recorded.queue.items.filter((i) => i.state === "queued" && i.kind === "ticket");
  if (first === undefined) throw new Error("the recorded queue has no ticket");
  delete first.waits;
  for (const i of rest) i.waits = { kind: "after", with: first.key, text: `comes after ${first.key}, which has not landed` };
  await page.route("**/api/state*", (route) => route.fulfill({ json: recorded }));
  const total = recorded.queue.items.filter((i) => i.state === "queued").length;
  const line = `${String(rest.length)} of ${String(total)} tickets wait behind `;
  await page.goto("/next/?rt=flow");
  await expect(page.getByTestId("holds")).toContainText(line);
  await page.getByRole("tab", { name: /^Agents\b/ }).click();
  await expect(page.getByTestId("holds")).toContainText(line);
  await page.getByTestId("holds").getByRole("button").click();
  await expect(page).toHaveURL((u) => u.searchParams.get("t") === first.key);
  await expect(page.getByRole("dialog")).toContainText(first.title ?? first.key);
});

test("the line says so when nothing is queued", async ({ page }) => {
  const recorded = addLinks("GET /api/state", body("state"), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }) as State;
  recorded.queue.items = [];
  await page.route("**/api/state*", (route) => route.fulfill({ json: recorded }));
  await page.goto("/next/?view=agents");
  await expect(page.getByTestId("holds")).toHaveText("Nothing is queued.");
});

test("a project with nothing queued shows its own number, not Automatic", async ({ page }) => {
  // the recorded state with its load taken away, as the hub sends an idle project: a limit and no entry in repos
  const state = addLinks("GET /api/state", body("state"), { exists: () => false, real: (p) => p, findTicket: () => null, runs: {} }) as { queue: { repos?: object; items: unknown[]; limits?: Record<string, number | null> } };
  const limit = state.queue.limits?.["/fixture/repo"];
  if (typeof limit !== "number") throw new Error("the recorded state has no number for /fixture/repo");
  state.queue.repos = {};
  state.queue.items = [];
  await page.route("**/api/state*", (route) => route.fulfill({ json: state }));
  await page.route("**/api/devices", (route) => route.fulfill({ json: body("devices") }));
  await page.goto("/next/?view=agents");
  await expect(page.getByLabel("Agents at once in repo")).toHaveValue(String(limit));
});
