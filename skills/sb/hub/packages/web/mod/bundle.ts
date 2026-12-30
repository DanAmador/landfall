/**
 * The hub-board mod (mods/hub-board) shows the same time left as this page, so it carries this page's own plan as one
 * plain file, `hooks/plan.js`. A mod can import nothing outside its folder, so the file is written, never edited:
 * `node mod/bundle.ts` after a change to what plan.ts reads. bundle.test.ts fails while it is out of date.
 */
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { build } from "vite";

const web = join(import.meta.dirname, "..");
export const PLAN_FILE = join(web, "../../../../../mods/hub-board/hooks/plan.js");
const HEAD = "// Written by skills/sb/hub/packages/web/mod/bundle.ts from the hub page's plan.ts. Do not edit.\n";

export async function bundlePlan(): Promise<string> {
  const out = await build({
    configFile: false,
    root: web,
    logLevel: "silent",
    resolve: { alias: { "@sb-hub/contract": join(web, "../contract/src/index.ts") } },
    build: {
      write: false,
      minify: false,
      target: "es2022",
      lib: { entry: join(import.meta.dirname, "plan.ts"), formats: ["es"], fileName: "plan" },
      rolldownOptions: { treeshake: { moduleSideEffects: false } },
    },
  });
  const chunk = [out].flat().flatMap((o) => ("output" in o ? o.output : [])).find((f) => f.type === "chunk");
  if (chunk === undefined) throw new Error("the plan's bundle is empty");
  return HEAD + chunk.code;
}

if (import.meta.main) writeFileSync(PLAN_FILE, await bundlePlan());
