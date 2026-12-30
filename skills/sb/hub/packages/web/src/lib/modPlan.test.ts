// @vitest-environment node
import { readFileSync } from "node:fs";
import { expect, it } from "vitest";
import { bundlePlan, PLAN_FILE } from "../../mod/bundle.ts";

it("the hub-board mod carries this page's plan as it is now (else: node mod/bundle.ts)", async () => {
  expect(readFileSync(PLAN_FILE, "utf8")).toBe(await bundlePlan());
});
