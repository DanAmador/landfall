/** The sidebar's tree: per map and project, what can run now and what is queued; a running dot; maps with work listed, the rest summarized by reason. Pure. */
import type { QueueItem, State, TicketRow } from "@sb-hub/contract";
import { folder, itemMapKey, projOf, tkey, type Scope } from "./board.ts";
import { chatItems } from "./night.ts";

export interface Counts {
  /** Tickets in state ready that are not yet in line. */
  readonly canRun: number;
  /** Tickets in line: queued, or running. */
  readonly queued: number;
  /** A worker is running here. */
  readonly running: boolean;
}
export interface SidebarMap extends Counts {
  readonly map: string;
  readonly title: string;
  /** Open tickets in this map (0 when every ticket ended or none are open). */
  readonly open: number;
  /** Its tickets cannot run only because the map has no checks. */
  readonly noChecks: boolean;
  /** Every ticket of it ended (GET /api/maps/finished) and nothing of it is in line: it can be closed. */
  readonly finished: boolean;
  /** Why a map has nothing to run or queue, in a few words ("finished" when every ticket ended); "" when it is busy or empty. */
  readonly reason: string;
  /** Shown only because its project's rest was opened or Show all is on (nothing running, queued or ready, and not picked; or hidden). */
  readonly dimmed: boolean;
  /** Hidden by the owner in this browser; stays out of the list unless running, picked, or Show all is on. */
  readonly hidden: boolean;
}
export interface SidebarProject extends Counts {
  readonly project: string;
  /** Maps listed now: those with work plus any picked map, followed by the rest when restOpen is true, and hidden maps when Show all is on. */
  readonly maps: readonly SidebarMap[];
  /** Maps with nothing running, queued or ready (and not picked, and not hidden). */
  readonly rest: readonly SidebarMap[];
  /** Maps hidden by the owner that are neither running nor picked. */
  readonly hidden: readonly SidebarMap[];
  /** One-line summary of rest with their reasons ("8 more: 6 wait for you, 2 blocked"); "" when rest is empty. */
  readonly restLine: string;
  /** Whether the rest is currently opened for this project. */
  readonly restOpen: boolean;
}
export interface Sidebar {
  readonly all: Counts;
  readonly projects: readonly SidebarProject[];
  /** How many maps are currently hidden (not running and not picked). */
  readonly hiddenCount: number;
}

const NO_CHECKS = "no check commands";
const REASON_ORDER = ["waits for you", "no checks", "claimed", "blocked", "finished"] as const;
const hasWork = (c: Counts): boolean => c.running || c.queued > 0 || c.canRun > 0;

function reasonCount(reason: string, n: number): string {
  if (reason === "waits for you") return n === 1 ? "1 waits for you" : `${String(n)} wait for you`;
  return `${String(n)} ${reason}`;
}

function restSummary(rest: readonly SidebarMap[]): string {
  if (rest.length === 0) return "";
  const counts = new Map<string, number>();
  for (const m of rest) {
    if (m.reason !== "") counts.set(m.reason, (counts.get(m.reason) ?? 0) + 1);
  }
  const seen = new Set<string>();
  const parts: string[] = [];
  for (const r of REASON_ORDER) {
    const n = counts.get(r);
    if (n !== undefined && n > 0) {
      parts.push(reasonCount(r, n));
      seen.add(r);
    }
  }
  for (const [r, n] of [...counts.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    if (!seen.has(r) && n > 0) parts.push(reasonCount(r, n));
  }
  return parts.length > 0 ? `${String(rest.length)} more: ${parts.join(", ")}` : `${String(rest.length)} more`;
}

export function sidebarTree(
  state: State,
  tickets: readonly TicketRow[] | null,
  scope?: Scope,
  open?: ReadonlySet<string>,
  hidden?: ReadonlySet<string>,
  showAll = false,
  /** Maps whose tickets have all ended: no row of `tickets` names them. */
  finished: readonly string[] = [],
): Sidebar {
  const live = new Set<string>();
  // the chats' tickets run too, so their projects and maps count as running
  const items = [...state.queue.items, ...chatItems(state, undefined)];
  for (const i of items) if (i.state === "queued" || i.state === "running") live.add(i.key);
  const proj = new Map<string, Set<string>>();
  const see = (project: string, map: string): void => {
    if (project === "") return;
    const set = proj.get(project) ?? new Set<string>();
    if (map !== "") set.add(map);
    proj.set(project, set);
  };
  const canRun = new Map<string, number>();
  const noChecks = new Map<string, number>();
  const inLine = new Map<string, number>();
  const runs = new Map<string, number>();
  const titles = new Map<string, string>();
  const openTickets = new Map<string, number>();
  const waits = new Map<string, number>();
  const claimed = new Map<string, number>();
  const bump = (m: Map<string, number>, k: string): void => {
    m.set(k, (m.get(k) ?? 0) + 1);
  };
  const jobProject = (i: QueueItem): string => folder(i.kind === "job" ? i.project : undefined);
  for (const t of tickets ?? []) {
    see(projOf(t.map), t.map);
    titles.set(t.map, t.map.split("/").pop() ?? t.map);
    if (t.state === "ready" && !live.has(tkey(t))) bump(canRun, t.map);
    bump(openTickets, t.map);
    if (t.state === "waits for you") bump(waits, t.map);
    if (t.state === "claimed") bump(claimed, t.map);
    if (t.reason === NO_CHECKS) bump(noChecks, t.map);
  }
  const ended = new Set(finished);
  for (const map of ended) see(projOf(map), map);
  const jobsLine = new Map<string, number>();
  const jobsRun = new Map<string, number>();
  for (const i of items) {
    if (i.state !== "queued" && i.state !== "running") continue;
    // the morning close-off waits for its hour nearly all the time: it is no project of the owner's until it runs
    if (i.state === "queued" && i.kind === "job" && i.close_off === true) continue;
    const map = itemMapKey(i);
    const project = map === "" ? jobProject(i) : projOf(map);
    see(project, map);
    if (map === "") {
      bump(jobsLine, project);
      if (i.state === "running") bump(jobsRun, project);
    } else {
      bump(inLine, map);
      if (i.state === "running") bump(runs, map);
    }
  }
  const pickedMap = scope?.map ?? "";
  if (pickedMap !== "") see(projOf(pickedMap), pickedMap);
  const mapRow = (map: string): SidebarMap => {
    const c = canRun.get(map) ?? 0;
    const q = inLine.get(map) ?? 0;
    const running = (runs.get(map) ?? 0) > 0;
    const openCount = openTickets.get(map) ?? 0;
    const stuck = c === 0 && q === 0 && !running && openCount > 0;
    const noC = c === 0 && (noChecks.get(map) ?? 0) > 0;
    let reason = "";
    if (stuck) reason = noC ? "no checks" : waits.has(map) ? "waits for you" : claimed.has(map) ? "claimed" : "blocked";
    const isFinished = ended.has(map) && openCount === 0 && q === 0 && !running;
    if (isFinished) reason = "finished";
    const isHidden = hidden?.has(map) ?? false;
    const isHiddenRow = isHidden && !running && map !== pickedMap;
    const dimmed = isHiddenRow || (!running && q === 0 && c === 0 && map !== pickedMap);
    return {
      map,
      title: titles.get(map) ?? map.split("/").pop() ?? map,
      open: openCount,
      canRun: c,
      queued: q,
      running,
      noChecks: noC,
      finished: isFinished,
      reason,
      dimmed,
      hidden: isHidden,
    };
  };
  let hiddenCount = 0;
  const projects = [...proj.entries()]
    .sort(([x], [y]) => x.localeCompare(y))
    .map(([project, maps]): SidebarProject | null => {
      const rank = (m: SidebarMap): number => (m.running ? 0 : m.canRun > 0 ? 1 : m.queued > 0 ? 2 : m.reason !== "" && !m.finished ? 3 : 4);
      const rows = [...maps].sort((x, y) => x.localeCompare(y)).map(mapRow).sort((x, y) => rank(x) - rank(y)); // stable: ties stay by name
      const hiddenRows = rows.filter((m) => m.hidden && !m.running && (pickedMap === "" || m.map !== pickedMap));
      const visibleRows = rows.filter((m) => !(m.hidden && !m.running && (pickedMap === "" || m.map !== pickedMap)));
      hiddenCount += hiddenRows.length;
      const shown = visibleRows.filter((m) => hasWork(m) || (pickedMap !== "" && m.map === pickedMap));
      const rest = visibleRows.filter((m) => !hasWork(m) && (pickedMap === "" || m.map !== pickedMap));
      const jobQ = jobsLine.get(project) ?? 0;
      const jobR = jobsRun.get(project) ?? 0;
      if (!showAll && shown.length === 0 && rest.length === 0 && jobQ === 0 && jobR === 0 && scope?.project !== project) {
        return null;
      }
      const restOpen = rest.length > 0 && (showAll || (open?.has(project) ?? false));
      const listed = [...shown, ...(restOpen ? rest : []), ...(showAll ? hiddenRows : [])];
      return {
        project,
        canRun: visibleRows.reduce((n, m) => n + m.canRun, 0),
        queued: visibleRows.reduce((n, m) => n + m.queued, 0) + jobQ,
        running: visibleRows.some((m) => m.running) || jobR > 0,
        maps: listed,
        rest,
        hidden: hiddenRows,
        restLine: restSummary(rest),
        restOpen,
      };
    })
    .filter((p): p is SidebarProject => p !== null);
  return {
    all: {
      canRun: projects.reduce((n, p) => n + p.canRun, 0),
      queued: projects.reduce((n, p) => n + p.queued, 0),
      running: state.queue.items.some((i) => i.state === "running"),
    },
    projects,
    hiddenCount,
  };
}
