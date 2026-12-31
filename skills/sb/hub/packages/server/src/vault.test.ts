import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { findTicket, linkContext, remembered } from "./vault.ts";

describe("what the disk said is remembered for a moment", () => {
  it("asks once per path, a no included, and again once the moment is over", () => {
    let at = 0;
    const asked: string[] = [];
    const there = remembered((p) => { asked.push(p); return p === "/a"; }, () => at);
    expect([there("/a"), there("/b"), there("/a"), there("/b")]).toEqual([true, false, true, false]);
    expect(asked).toEqual(["/a", "/b"]);
    at = 2999;
    there("/a");
    expect(asked).toHaveLength(2);
    at = 3000;
    there("/a");
    expect(asked).toEqual(["/a", "/b", "/a"]);
  });

  it("does not remember a look that failed", () => {
    let there = false;
    const real = remembered((p) => { if (!there) throw new Error("ENOENT"); return p; }, () => 0);
    expect(() => real("/a")).toThrow();
    there = true;
    expect(real("/a")).toBe("/a");
  });

  it("lists a map's folders once for all its tickets, and finds each open or done", () => {
    const vault = realpathSync(mkdtempSync(join(tmpdir(), "vault-")));
    const issues = join(vault, "wayfinder", "repo", "one", "issues");
    mkdirSync(join(issues, "done"), { recursive: true });
    writeFileSync(join(issues, "002-b.md"), "x");
    writeFileSync(join(issues, "done", "001 a.md"), "x");
    const listed: string[] = [];
    const names = remembered((d) => { listed.push(d); return d.endsWith("done") ? ["001 a.md"] : ["002-b.md"]; }, () => 0);
    expect([1, 2, 3].map((n) => findTicket(vault, "repo/one", n, names))).toEqual([join(issues, "done", "001 a.md"), join(issues, "002-b.md"), null]);
    expect(listed).toEqual([issues, join(issues, "done")]);
    const ctx = linkContext(vault);
    expect([1, 2, 3].map((n) => ctx.findTicket("repo/one", n))).toEqual([join(issues, "done", "001 a.md"), join(issues, "002-b.md"), null]);
    expect(ctx.findTicket("repo/none", 1)).toBeNull();
    expect(ctx.real(join(issues, "002-b.md"))).toBe(join(issues, "002-b.md"));
    rmSync(vault, { recursive: true });
  });
});
