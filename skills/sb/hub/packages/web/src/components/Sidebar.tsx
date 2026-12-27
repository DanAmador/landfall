/** The sidebar: Everything, then each project with maps that have work, and one line to open the rest with their reasons. On a phone it is a sheet. */
import { IconAlertTriangle, IconArchive, IconChevronDown, IconChevronRight, IconDots, IconEye, IconEyeOff, IconMenu2, IconX } from "@tabler/icons-react";
import type { QueueItem } from "@sb-hub/contract";
import { useState, useSyncExternalStore } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { isScoped, itemInScope, type Scope } from "@/lib/board.ts";
import type { Counts, Sidebar as Tree, SidebarMap } from "@/lib/sidebar.ts";
import { setLink } from "@/lib/link.ts";
import { say } from "@/lib/notice.ts";
import { Store } from "@/lib/store.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";

const REST_KEY = "sbhub.sidebarRest";
const HIDDEN_KEY = "sbhub.hiddenMaps";

function readStringSet(key: string): ReadonlySet<string> {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return new Set();
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((x): x is string => typeof x === "string"));
  } catch {
    return new Set();
  }
}

const openRestStore = new Store<ReadonlySet<string>>(typeof window === "undefined" ? new Set() : readStringSet(REST_KEY));
const hiddenMapsStore = new Store<ReadonlySet<string>>(typeof window === "undefined" ? new Set() : readStringSet(HIDDEN_KEY));
const showAllStore = new Store<boolean>(false);

let hiddenSubs = 0;
function subscribeHidden(listener: () => void): () => void {
  if (hiddenSubs === 0 && typeof window !== "undefined") {
    hiddenMapsStore.set(readStringSet(HIDDEN_KEY));
  }
  hiddenSubs++;
  const unsub = hiddenMapsStore.subscribe(listener);
  return () => {
    unsub();
    hiddenSubs--;
  };
}

export function useOpenRest(): ReadonlySet<string> {
  return useSyncExternalStore(openRestStore.subscribe, openRestStore.get, openRestStore.get);
}

export function useHiddenMaps(): ReadonlySet<string> {
  return useSyncExternalStore(subscribeHidden, hiddenMapsStore.get, hiddenMapsStore.get);
}

export function useShowAll(): boolean {
  return useSyncExternalStore(showAllStore.subscribe, showAllStore.get, showAllStore.get);
}

export function setShowAll(on: boolean): void {
  showAllStore.set(on);
}

function toggleShowAll(): void {
  showAllStore.set(!showAllStore.get());
}

export function setMapHidden(map: string, hide: boolean): void {
  const next = new Set(hiddenMapsStore.get());
  if (hide) next.add(map);
  else next.delete(map);
  hiddenMapsStore.set(next);
  try {
    localStorage.setItem(HIDDEN_KEY, JSON.stringify([...next]));
  } catch {
    // a private window: the hidden state lasts until reload
  }
}

function toggleOpenRest(project: string): void {
  const next = new Set(openRestStore.get());
  if (next.has(project)) next.delete(project);
  else next.add(project);
  openRestStore.set(next);
  try {
    localStorage.setItem(REST_KEY, JSON.stringify([...next]));
  } catch {
    // a private window: the open state lasts until reload
  }
}

const rowCls = (on: boolean): string =>
  cn(
    "flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
    on && "bg-accent font-medium",
  );

/** Can run now · queued; 0 counts are left out. */
function CountPair({ c }: { c: Counts }): React.JSX.Element | null {
  if (c.canRun === 0 && c.queued === 0) return null;
  return (
    <span className="ml-auto flex shrink-0 items-center gap-1.5 text-xs tabular-nums">
      <span
        className="min-w-4 text-right font-medium text-foreground"
        title={c.canRun > 0 ? `${String(c.canRun)} can run now` : undefined}
        aria-label={c.canRun > 0 ? `${String(c.canRun)} can run now` : undefined}
      >
        {c.canRun > 0 ? c.canRun : ""}
      </span>
      <span
        className="min-w-4 text-right font-medium text-foreground"
        title={c.queued > 0 ? `${String(c.queued)} queued` : undefined}
        aria-label={c.queued > 0 ? `${String(c.queued)} queued` : undefined}
      >
        {c.queued > 0 ? c.queued : ""}
      </span>
    </span>
  );
}

/** A green dot beside a name when a worker runs there. */
function Dot({ on }: { on: boolean }): React.JSX.Element | null {
  return on ? <span role="img" aria-label="running" title="a worker is running" className="size-2 shrink-0 rounded-full bg-ok" /> : null;
}

const MENU_ITEM = "flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm transition-colors hover:bg-accent focus-visible:bg-accent focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4 [&_svg]:shrink-0";

function MapMenu({ m, disabled, onCloseAsk }: { m: SidebarMap; disabled: boolean; onCloseAsk: (m: SidebarMap) => void }): React.JSX.Element {
  const [open, setOpen] = useState(false);
  const step = (ev: React.KeyboardEvent<HTMLDivElement>): void => {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
    ev.preventDefault();
    const all = [...ev.currentTarget.querySelectorAll<HTMLElement>("[role=menuitem]:not([disabled])")];
    const at = all.findIndex((x) => x === document.activeElement);
    all[(at + (ev.key === "ArrowDown" ? 1 : -1) + all.length) % all.length]?.focus();
  };
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-haspopup="menu"
          aria-label={`More for ${m.title}`}
          title={`More for ${m.title}`}
          className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground opacity-70 transition-opacity hover:bg-accent hover:text-foreground hover:opacity-100 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <IconDots className="size-3.5" aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent role="menu" data-row-menu aria-label={`More for ${m.title}`} className="w-44 p-1" align="end" onKeyDown={step}>
        <button
          type="button"
          role="menuitem"
          className={MENU_ITEM}
          onClick={() => {
            setOpen(false);
            setMapHidden(m.map, !m.hidden);
          }}
        >
          {m.hidden ? <IconEye aria-hidden /> : <IconEyeOff aria-hidden />}
          {m.hidden ? "Unhide" : "Hide"}
        </button>
        {m.open === 0 && (
          <button
            type="button"
            role="menuitem"
            disabled={disabled}
            className={MENU_ITEM}
            onClick={() => {
              setOpen(false);
              onCloseAsk(m);
            }}
          >
            <IconArchive aria-hidden />
            Close map
          </button>
        )}
      </PopoverContent>
    </Popover>
  );
}

function MapRow({
  m,
  project,
  on,
  disabled,
  pick,
  onCloseAsk,
}: {
  m: SidebarMap;
  project: string;
  on: boolean;
  disabled: boolean;
  pick: (p: string, m: string) => void;
  onCloseAsk: (m: SidebarMap) => void;
}): React.JSX.Element {
  const note = m.reason !== "" ? m.reason : m.hidden && !m.running ? "hidden" : "";
  return (
    <div className="group flex items-center gap-0.5 pl-6">
      <button
        type="button"
        aria-current={on ? "page" : undefined}
        title={m.map}
        className={rowCls(on)}
        onClick={() => { pick(project, m.map); }}
      >
        <span className={cn("truncate", m.dimmed ? "text-muted-foreground" : "text-foreground/90")}>{m.title}</span>
        {note !== "" && <span className="ml-auto shrink-0 text-xs text-muted-foreground">{note}</span>}
        <Dot on={m.running} />
        <CountPair c={m} />
      </button>
      <MapMenu m={m} disabled={disabled} onCloseAsk={onCloseAsk} />
    </div>
  );
}

function ProjectTree({ tree, scope, onPick }: { tree: Tree; scope: Scope; onPick: () => void }): React.JSX.Element {
  const { writes, down, busy } = useBoard();
  const showAll = useShowAll();
  const [shut, setShut] = useState<ReadonlySet<string>>(new Set());
  const [closing, setClosing] = useState<SidebarMap | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const flip = (set: ReadonlySet<string>, p: string): Set<string> => {
    const n = new Set(set);
    if (n.has(p)) n.delete(p);
    else n.add(p);
    return n;
  };
  const toggle = (p: string): void => {
    setShut((s) => flip(s, p));
  };
  const pick = (project: string, map: string): void => {
    setLink({ project, map });
    onPick();
  };
  const confirmClose = async (): Promise<void> => {
    if (closing === null) return;
    const target = closing;
    setSubmitting(true);
    const out = await writes.closeMap(target.map);
    setSubmitting(false);
    setClosing(null);
    say(out);
    if (out.ok && scope.map === target.map) {
      setLink({ project: scope.project, map: "" });
    }
  };
  return (
    <>
    <nav aria-label="Projects and maps" className="flex flex-col gap-0.5 text-sm">
      <div className="flex items-center justify-end px-2 pb-1 text-xs text-muted-foreground">
        <span className="pr-0.5 font-medium">can run · queued</span>
      </div>
      <div className="flex">
        <button type="button" aria-current={!isScoped(scope) ? "page" : undefined} className={rowCls(!isScoped(scope))} onClick={() => { pick("", ""); }}>
          <span className="truncate">Everything</span>
          <Dot on={tree.all.running} />
          <CountPair c={tree.all} />
        </button>
      </div>
      {tree.projects.map((p) => {
        const shown = p.maps.filter((m) => !m.dimmed);
        const restRows = p.maps.filter((m) => m.dimmed);
        const hasShown = shown.length > 0;
        const open = !shut.has(p.project) || scope.project === p.project;
        const onProject = scope.project === p.project && scope.map === "";
        return (
          <div key={p.project} className="flex flex-col">
            <div className="flex items-center">
              {hasShown ? (
                <button
                  type="button"
                  aria-label={`${open ? "Collapse" : "Expand"} ${p.project}`}
                  aria-expanded={open}
                  className="rounded-md p-1 text-muted-foreground hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                  onClick={() => { toggle(p.project); }}
                >
                  {open ? <IconChevronDown className="size-3.5" aria-hidden /> : <IconChevronRight className="size-3.5" aria-hidden />}
                </button>
              ) : (
                <span className="w-[22px] shrink-0" aria-hidden />
              )}
              <button type="button" aria-current={onProject ? "page" : undefined} className={rowCls(onProject)} onClick={() => { pick(p.project, ""); }}>
                <span className={cn("truncate", !hasShown && !onProject && "text-muted-foreground")}>{p.project}</span>
                <Dot on={p.running} />
                <CountPair c={p} />
              </button>
            </div>
            {(!hasShown || open) && (
              <>
                {shown.map((m) => <MapRow key={m.map} m={m} project={p.project} on={scope.map === m.map} disabled={down || busy} pick={pick} onCloseAsk={setClosing} />)}
                {p.rest.length > 0 && !showAll && (
                  <div className="flex pl-6">
                    <button
                      type="button"
                      aria-expanded={p.restOpen}
                      onClick={() => { toggleOpenRest(p.project); }}
                      className="flex min-w-0 flex-1 items-start gap-1.5 rounded-md px-2 py-1 text-left text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                    >
                      {p.restOpen ? <IconChevronDown className="mt-0.5 size-3 shrink-0" aria-hidden /> : <IconChevronRight className="mt-0.5 size-3 shrink-0" aria-hidden />}
                      <span className="leading-snug">{p.restLine}</span>
                    </button>
                  </div>
                )}
                {(p.restOpen || showAll) && restRows.map((m) => <MapRow key={m.map} m={m} project={p.project} on={scope.map === m.map} disabled={down || busy} pick={pick} onCloseAsk={setClosing} />)}
              </>
            )}
          </div>
        );
      })}
      <div className="mt-2 border-t pt-2">
        <button
          type="button"
          aria-pressed={showAll}
          onClick={toggleShowAll}
          className={cn(
            "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
            showAll && "bg-accent font-medium text-foreground",
          )}
        >
          {showAll ? <IconEye className="size-3.5 shrink-0" aria-hidden /> : <IconEyeOff className="size-3.5 shrink-0" aria-hidden />}
          <span>Show all</span>
          {tree.hiddenCount > 0 && (
            <span className="ml-auto tabular-nums">{`${String(tree.hiddenCount)} hidden`}</span>
          )}
        </button>
      </div>
    </nav>
    <Dialog open={closing !== null} onOpenChange={(o) => { if (!o && !submitting) setClosing(null); }}>
      <DialogContent className="max-w-sm">
        <DialogTitle>{closing ? `Close ${closing.title}?` : "Close map?"}</DialogTitle>
        <DialogDescription>{closing ? `Close ${closing.title}? It moves to the archive.` : ""}</DialogDescription>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" disabled={submitting} onClick={() => { setClosing(null); }}>
            Cancel
          </Button>
          <Button variant="destructive" disabled={submitting} onClick={() => { void confirmClose(); }}>
            {submitting ? "Closing…" : "Close map"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
    </>
  );
}

/** The wide screen's column. */
export function SidebarColumn({ tree, scope }: { tree: Tree; scope: Scope }): React.JSX.Element {
  return (
    <aside aria-label="Sidebar" className="sticky top-[57px] hidden h-[calc(100dvh-57px)] w-64 shrink-0 overflow-y-auto border-r px-2 py-3 lg:block">
      <ProjectTree tree={tree} scope={scope} onPick={() => undefined} />
    </aside>
  );
}

/** The phone's sheet behind the menu button. */
export function SidebarSheet({ tree, scope, open, onOpenChange }: { tree: Tree; scope: Scope; open: boolean; onOpenChange: (o: boolean) => void }): React.JSX.Element {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="right-auto left-0 w-72 max-w-[85vw] sm:max-w-xs sm:border-r sm:border-l-0 data-[state=open]:slide-in-from-left data-[state=closed]:slide-out-to-left">
        <div className="border-b px-4 pt-5 pb-3">
          <SheetTitle>Projects</SheetTitle>
          <SheetDescription>Pick one to narrow every view.</SheetDescription>
        </div>
        <div className="flex-1 overflow-y-auto px-2 py-3">
          <ProjectTree
            tree={tree}
            scope={scope}
            onPick={() => {
              onOpenChange(false);
            }}
          />
        </div>
      </SheetContent>
    </Sheet>
  );
}

export function MenuButton({ onClick }: { onClick: () => void }): React.JSX.Element {
  return (
    <button
      type="button"
      aria-label="Projects and maps"
      onClick={onClick}
      className="inline-flex size-8 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none lg:hidden"
    >
      <IconMenu2 className="size-5" aria-hidden />
    </button>
  );
}

/** What the filter hides: the running and queued items outside the pick. */
export function hiddenByScope(scope: Scope, items: readonly QueueItem[]): { running: number; queued: number } {
  const out = items.filter((i) => !itemInScope(scope, i));
  return { running: out.filter((i) => i.state === "running").length, queued: out.filter((i) => i.state === "queued").length };
}

/**
 * The breadcrumb on top, as a warning: Everything / project / map, with an x that clears it, and what the filter
 * hides, so a picked map never reads as the other maps' tickets being gone. Nothing when nothing is picked.
 */
export function Breadcrumb({ scope, items }: { scope: Scope; items: readonly QueueItem[] }): React.JSX.Element | null {
  if (!isScoped(scope)) return null;
  const crumb = "rounded px-1 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none";
  const hidden = hiddenByScope(scope, items);
  const what = scope.map === "" ? "one project" : "one map";
  const parts = [hidden.running > 0 && `${String(hidden.running)} running`, hidden.queued > 0 && `${String(hidden.queued)} queued`].filter(Boolean);
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-warn/40 bg-warn-soft px-3 py-2 text-sm text-foreground">
      <span className="flex items-center gap-2 font-medium">
        <IconAlertTriangle className="size-4 shrink-0 text-warn" aria-hidden />
        Showing {what} only{parts.length > 0 ? `: ${parts.join(" and ")} elsewhere ${hidden.running + hidden.queued === 1 ? "is" : "are"} hidden` : ""}
      </span>
    <nav aria-label="Breadcrumb" className="flex items-center gap-1 text-sm">
      <button type="button" className={crumb} onClick={() => { setLink({ project: "", map: "" }); }}>
        Everything
      </button>
      <span aria-hidden>/</span>
      {scope.map === "" ? (
        <span className="px-1 font-medium" aria-current="location">{scope.project}</span>
      ) : (
        <>
          <button type="button" className={crumb} onClick={() => { setLink({ project: scope.project, map: "" }); }}>
            {scope.project}
          </button>
          <span aria-hidden>/</span>
          <span className="px-1 font-medium" aria-current="location">{scope.map.split("/").pop()}</span>
        </>
      )}
      <button
        type="button"
        aria-label="Clear the filter"
        title="Clear the filter"
        className="ml-1 inline-flex size-6 items-center justify-center rounded-md hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        onClick={() => { setLink({ project: "", map: "" }); }}
      >
        <IconX className="size-3.5" aria-hidden />
      </button>
    </nav>
    </div>
  );
}
