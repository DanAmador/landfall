/** The page link holds the view, the filters and the open ticket, so a reload or a shared link opens the same board. */
import { useSyncExternalStore } from "react";
import { SHOWS, type Show } from "./board.ts";
import { Store } from "./store.ts";

/**
 * Home is the landing view and holds the live run: its overview, its flow, what waits for you and the queue (`rt`). The top bar has a
 * tab for each of them (TABS), none for Home itself. The old links to the Run view (?view=run, runs, queue, sessions,
 * waits) land on the tab that shows the same thing now. Agents holds the accounts, their limits and their models.
 */
export const VIEWS = ["home", "agents", "history"] as const;
export type View = (typeof VIEWS)[number];
export const DEFAULT_VIEW: View = "home";

/** Home's own tabs: the whole run on one screen (the main one), the graph with its agents, what waits for you, and the queue; "maps" is the Queue tab, map by map. */
export const RUN_TABS = ["overview", "flow", "todo", "queue", "maps"] as const;
export type RunTab = (typeof RUN_TABS)[number];
export const DEFAULT_RUN_TAB: RunTab = "overview";

/** The top bar's tabs, in order: Home's four, then the other views. The number keys pick them. */
export const TABS = ["overview", "flow", "todo", "queue", "agents", "history"] as const;
export type Tab = (typeof TABS)[number];
/** The tab a link is on; the queue map by map is the Queue tab too. */
export const tabOf = (l: Pick<Link, "view" | "rt">): Tab => (l.view !== "home" ? l.view : l.rt === "maps" ? "queue" : l.rt);
/** What picking a tab changes in the link. */
export const toTab = (t: Tab): Partial<Link> => (t === "agents" || t === "history" ? { view: t } : t === "overview" ? { view: "home", rt: t, map: "", fm: "", fs: "" } : { view: "home", rt: t });
/** A picked map, a map opened in the graph and the graph's own filter are things of the Flow tab: a link that names one is on it. */
const onFlow = (l: Link): Link => (l.rt === "overview" && (l.map !== "" || l.fm !== "" || l.fs !== "") ? { ...l, rt: "flow" } : l);
/** The old Run view's links, and a Run tab the page no longer has, meant its graph. */
const RUN_VIEWS: readonly (string | null)[] = ["run", "runs", "sessions"];

/** Which maps the flow's cards show: the ones at work, the ones not finished, or every one. "" is the page's own choice. */
export const FLOW_SHOWS = ["work", "left", "all"] as const;
export type FlowShow = (typeof FLOW_SHOWS)[number];

export interface Link {
  readonly view: View;
  /** Home's open tab. The old ?view=queue lands on Queue, ?view=waits on To do. */
  readonly rt: RunTab;
  /** The map opened from its card in the run's graph (groupOf in nightGraphLayers.ts); "" shows the cards. */
  readonly fm: string;
  /** Which of the run's maps the cards show (FLOW_SHOWS). */
  readonly fs: FlowShow | "";
  /** The Queue's search words, and which open tickets. */
  readonly q: string;
  /** The sidebar's pick: a project, and one of its maps. Both empty is Everything. */
  readonly project: string;
  readonly map: string;
  readonly s: Show;
  /** The open ticket's key, "p:<path>" for a project, or "". */
  readonly t: string;
  /** The route view's goal ticket, `<map>#<num>`; "" shows the view picked. */
  readonly goal: string;
  /** History: the open run's key, and the open picture's name. */
  readonly run: string;
  readonly pic: string;
  /** History's filters: time range, outcome, has pictures ("1"), account, model. */
  readonly range: string;
  readonly out: string;
  readonly pics: string;
  readonly acct: string;
  readonly model: string;
  /** History: the open run's id (a night). */
  readonly night: string;
  /** The open session's id: Home opens its panel. */
  readonly sess: string;
  /** A map's landing: "table" for the ticket table, else the graph. */
  readonly mv: string;
  /** The map graph's picked state chip: boxes of another state dim. Empty picks none. */
  readonly ms: string;
  /** The ticket table's chosen state, type and priority, its sort ("-title" is descending) and its page. */
  readonly ts: string;
  readonly tt: string;
  readonly tp: string;
  readonly sort: string;
  readonly page: string;
}

const KEYS = ["view", "rt", "fm", "fs", "q", "project", "map", "s", "t", "goal", "run", "night", "pic", "range", "out", "pics", "acct", "model", "sess", "mv", "ms", "ts", "tt", "tp", "sort", "page"] as const;

export function readLink(search: string): Link {
  const s = new URLSearchParams(search);
  const v = s.get("view");
  const show = s.get("s");
  const rt = s.get("rt");
  return onFlow({
    view: VIEWS.find((x) => x === v) ?? DEFAULT_VIEW,
    rt: RUN_TABS.find((x) => x === rt) ?? (v === "queue" ? "queue" : v === "waits" ? "todo" : RUN_VIEWS.includes(v) || rt !== null ? "flow" : DEFAULT_RUN_TAB),
    fm: s.get("fm") ?? "",
    fs: FLOW_SHOWS.find((x) => x === s.get("fs")) ?? "",
    q: s.get("q") ?? "",
    project: s.get("project") ?? "",
    map: s.get("map") ?? "",
    s: SHOWS.find((x) => x === show) ?? "ready",
    t: s.get("t") ?? "",
    goal: s.get("goal") ?? "",
    run: s.get("run") ?? "",
    night: s.get("night") ?? "",
    pic: s.get("pic") ?? "",
    range: s.get("range") ?? "",
    out: s.get("out") ?? "",
    pics: s.get("pics") ?? "",
    acct: s.get("acct") ?? "",
    model: s.get("model") ?? "",
    sess: s.get("sess") ?? "",
    mv: s.get("mv") === "table" ? "table" : "",
    ms: s.get("ms") ?? "",
    ts: s.get("ts") ?? "",
    tt: s.get("tt") ?? "",
    tp: s.get("tp") ?? "",
    sort: s.get("sort") ?? "",
    page: s.get("page") ?? "",
  });
}

export function writeLink(link: Link): string {
  const s = new URLSearchParams();
  for (const k of KEYS) {
    const v = link[k];
    if (v && !(k === "view" && v === DEFAULT_VIEW) && !(k === "rt" && v === DEFAULT_RUN_TAB) && !(k === "s" && v === "ready")) s.set(k, v);
  }
  const qs = s.toString();
  return qs ? `?${qs}` : "";
}

const link = new Store<Link>(typeof location === "undefined" ? readLink("") : readLink(location.search));

function subscribe(fn: () => void): () => void {
  const off = link.subscribe(fn);
  const pop = (): void => {
    link.set(readLink(location.search));
  };
  window.addEventListener("popstate", pop);
  return () => {
    off();
    window.removeEventListener("popstate", pop);
  };
}

/** Changes the link. `quiet` never adds a step for Back (the page settling its own address). */
export function setLink(change: Partial<Link>, quiet = false): void {
  const now = link.get();
  // a new project drops the map, which belonged to the old one
  const pChanged = change.project !== undefined && change.project !== now.project && change.map === undefined;
  // going to a view, a tab, a project or a map leaves the route view
  const leaves = change.goal === undefined && [change.view, change.rt, change.project, change.map].some((x) => x !== undefined);
  const to: Link = { ...now, ...change, ...(pChanged ? { map: "" } : {}), ...(leaves ? { goal: "" } : {}) };
  // the map opened in the graph belongs to one run seen one way: another view, run, project or map starts at the cards
  const next: Link = onFlow(change.fm === undefined && (["view", "night", "project", "map"] as const).some((k) => to[k] !== now[k]) ? { ...to, fm: "" } : to);
  // Going somewhere (another view, opening a run, a ticket or a picture) is a step Back returns from; a filter is not.
  const opens = (k: "run" | "t" | "pic"): boolean => now[k] === "" && next[k] !== "";
  const step = !quiet && (next.view !== now.view || next.fm !== now.fm || next.rt !== now.rt || next.goal !== now.goal || opens("run") || opens("t") || opens("pic"));
  try {
    history[step ? "pushState" : "replaceState"](null, "", `${location.pathname}${writeLink(next)}${location.hash}`);
  } catch {
    // a widget's frame (about:srcdoc, a blob) has no address to change: the view still switches in memory
  }
  link.set(next);
}

export function useLink(): Link {
  return useSyncExternalStore(subscribe, link.get, link.get);
}
