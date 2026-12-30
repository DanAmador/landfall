import { beforeEach, describe, expect, it, vi } from "vitest";
import { readLink, writeLink } from "./link.ts";

describe("the map opened in the run's graph (fm)", () => {
  it("a link keeps it, on Home", () => {
    const l = readLink("?fm=p%2Fa");
    expect([l.view, l.fm]).toEqual(["home", "p/a"]);
    expect(readLink(writeLink(l))).toEqual(l);
    const past = readLink("?view=history&night=n1&fm=p%2Fa");
    expect(readLink(writeLink(past))).toEqual(past);
    expect(readLink("?view=run").fm).toBe("");
  });

  describe("setLink", () => {
    const [push, replace] = [vi.fn(), vi.fn()];
    beforeEach(() => {
      vi.resetModules();
      push.mockClear();
      replace.mockClear();
      vi.stubGlobal("location", { search: "?view=run", pathname: "/next/", hash: "" });
      vi.stubGlobal("history", { pushState: push, replaceState: replace });
      return () => { vi.unstubAllGlobals(); };
    });

    it("opening a map and going back up are steps Back returns from; the page's own settling is not", async () => {
      const { setLink } = await import("./link.ts");
      setLink({ fm: "p/a" });
      expect(push).toHaveBeenLastCalledWith(null, "", "/next/?rt=flow&fm=p%2Fa");
      setLink({ fm: "" });
      expect(push).toHaveBeenCalledTimes(2);
      setLink({ fm: "p/b" }, true);
      expect(push).toHaveBeenCalledTimes(2);
      expect(replace).toHaveBeenLastCalledWith(null, "", "/next/?rt=flow&fm=p%2Fb");
    });

    it("another view, run, project or map starts at the cards; a ticket keeps the open map", async () => {
      const { setLink } = await import("./link.ts");
      const last = (): string => String([...push.mock.calls, ...replace.mock.calls].at(-1)?.[2]);
      setLink({ fm: "p/a" });
      setLink({ t: "p/a#1" });
      expect(last()).toContain("fm=p%2Fa");
      for (const go of [{ view: "history" }, { night: "n1" }, { project: "p" }, { map: "p/b" }] as const) {
        setLink({ fm: "p/a" });
        push.mockClear();
        replace.mockClear();
        setLink(go);
        expect(last()).not.toContain("fm=");
      }
    });
  });
});

describe("the old Run view's links", () => {
  it("land on the Home tab that shows the same thing now", () => {
    const at = (q: string): string[] => { const l = readLink(q); return [l.view, l.rt]; };
    for (const q of ["", "?project=sb", "?t=sb%2Fa%231"]) expect(at(q), q).toEqual(["home", "overview"]);
    // a picked map, an opened one and the old Run links show the graph
    for (const q of ["?view=run", "?view=runs", "?view=sessions", "?rt=running", "?project=sb&map=sb%2Fa", "?fm=sb%2Fa"]) expect(at(q), q).toEqual(["home", "flow"]);
    expect(at("?view=waits")).toEqual(["home", "todo"]);
    expect(at("?view=queue")).toEqual(["home", "queue"]);
    expect(at("?rt=maps")).toEqual(["home", "maps"]);
    expect(at("?view=history")).toEqual(["history", "overview"]);
  });
  it("keeps which maps the flow shows, and drops a word it does not know", () => {
    expect(writeLink(readLink("?fs=all"))).toBe("?rt=flow&fs=all");
    expect(readLink("?fs=other").fs).toBe("");
  });
});
