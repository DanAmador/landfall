/** The vault on disk, for the links the API carries: where a ticket note is, and whether a file is there. */
import { existsSync, readdirSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import { basename, join } from "node:path";
import type { LinkContext } from "@sb-hub/contract";

/** SB_VAULT, as sbmap and sbhub.py read it, else ~/Documents/Second Brain. */
export const vaultDir = (env: Readonly<Record<string, string | undefined>>): string => env.SB_VAULT ?? join(homedir(), "Documents", "Second Brain");

/** The names in a folder; none when it is not there. */
function names(dir: string): readonly string[] {
  try {
    return readdirSync(dir);
  } catch {
    return [];
  }
}

/** How long an answer from the disk is good for: a note made just now has its link within this. */
const REMEMBER_MS = 3000;

/**
 * `look` asked once per path in REMEMBER_MS. Every answer of the board carries some 800 links, and this server does one
 * thing at a time: while it looks them up, no page gets an answer (30 to 50 ms on a busy Mac, 9 with this).
 */
export function remembered<T>(look: (path: string) => T, now: () => number = () => performance.now()): (path: string) => T {
  let known = new Map<string, T>();
  let since = -Infinity;
  return (path) => {
    if (now() - since >= REMEMBER_MS) {
      known = new Map();
      since = now();
    }
    const had = known.get(path);
    if (had !== undefined) return had;
    const got = look(path);
    known.set(path, got);
    return got;
  };
}

/** wayfinder/<map>/issues/[done/]NNN[ -]*.md, the first by name, as sbhub.py's _ticket_file finds it. */
export function findTicket(vault: string, map: string, num: number, list: (dir: string) => readonly string[] = names): string | null {
  if (map.split("/").some((p) => p === "" || p === "." || p === "..")) return null;
  const issues = join(vault, "wayfinder", map, "issues");
  const prefix = String(num).padStart(3, "0");
  for (const dir of [issues, join(issues, "done")]) {
    const hit = list(dir).filter((n) => n.endsWith(".md") && (n.startsWith(`${prefix} `) || n.startsWith(`${prefix}-`))).sort()[0];
    if (hit !== undefined) return join(dir, hit);
  }
  return null;
}

export function linkContext(vault: string): LinkContext {
  const list = remembered(names);
  const root = existsSync(vault) ? realpathSync(vault) : vault;
  return {
    exists: remembered((p) => existsSync(p)),
    real: remembered((p) => realpathSync.native(p)),
    findTicket: (map, num) => findTicket(vault, map, num, list),
    runs: {},
    vault: { root, name: basename(root) },
  };
}
