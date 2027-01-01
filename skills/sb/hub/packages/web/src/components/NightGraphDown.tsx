/**
 * The run's graph, what Everything (or a project) shows where a map's own graph would. It opens on a card per map with
 * arrows between them (lib/mapCards.ts); a card opens that map's tickets: a row per step, each ticket below what it
 * waits for, as deep as the minutes worked on it and in the colour of the account that worked (lib/nightGraphLayers.ts).
 * The legend names the accounts; a click on one fades the others' tickets. A dashed tag on a box names the other map it
 * is linked to and opens it. The open map is the link's `fm`. With the Vertical setting it is a timeline instead: oldest at the top, the now line, the rows still to come dashed, one Done box.
 * Map chips above it show or hide each map. Below 768 px the same two layers are lists: the maps' cards, then a map's tickets by step (the Wi-Fi phone page and the timeline keep one list grouped by map). It reads the queue the page
 * already polls, so a box changes in place when its ticket does.
 */
import { IconArrowLeft, IconArrowUpRight, IconChevronDown, IconChevronRight, IconFilter, IconFlag, IconFocus2, IconFocusCentered, IconLoader2, IconRobot, IconStack2, IconTopologyStar3 } from "@tabler/icons-react";
import { Background, BaseEdge, Controls, Handle, MarkerType, MiniMap, Panel, Position, ReactFlow, useReactFlow, useStore, type Edge, type EdgeProps, type Node, type NodeProps, type ReactFlowInstance } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useEffect, useMemo, useRef, useState } from "react";
import type * as React from "react";
import type { MapTicket } from "@sb-hub/contract";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { agentLabel, workerOf } from "@/lib/crew.ts";
import { useMapRoutes } from "@/lib/hub.ts";
import { setLink, useLink, type FlowShow } from "@/lib/link.ts";
import { liveItems } from "@/lib/night.ts";
import { NODE_H, NODE_W, type MapNode } from "@/lib/map.ts";
import { atOnceOf, CLOCK_W, DONE_ID, focusOf, frozenInfo, HEAD, infoOf, nightGraph, spanOf, stageTip, type NightBox, type NightDone, type NightFold, type NightFoldable, type NightFrame, type NightMemo } from "@/lib/nightGraph.ts";
import { roundedPath, chainOf, type Point } from "@/lib/layers.ts";
import { mapCardGraph, nearCards, CARD_H, CARD_W, type MapCard, type MapCardGraph, type MapEdge } from "@/lib/mapCards.ts";
import { collator, groupOf, HOUR_H, keptOf, LAYER_H, layerGraph, workOf, STEP_W, TAG_ASIDE, TAG_DOWN, TAG_H, TAG_UP, whoColour, type LayerBox, type LayerEdge, type LayerGraph, type LayerStep, type LayerTag, type Work } from "@/lib/nightGraphLayers.ts";
import { flowPick, type FlowPick } from "@/lib/flowShow.ts";
import { useGraphLayout } from "@/lib/layout.ts";
import { IN_PHONE } from "@/lib/api.ts";
import { useWheelZoom } from "@/lib/wheel.ts";
import { cn } from "@/lib/utils";
import { itemInScope, itemProject } from "@/lib/board.ts";
import { ProjectChips, ScrollRow, tally } from "./bits.tsx";
import { Apart, Card, CARD_HANDLES, CardFace, type CardData } from "./MapCards.tsx";
import { Box, StateGlyph, TONE, useWide, type Data } from "./MapView.tsx";
import { WhereTag } from "./Places.tsx";
import { useNow } from "./QuestionCard.tsx";
import { useBoard } from "./context.tsx";
import { Follow, pickedClass } from "./graphPick.tsx";
import type { NightGraphProps } from "./NightGraph.tsx";

/** The queue item as the map graph's node: the same box, drawn by the same code. */
function nodeOf(b: NightBox, w: number, h: number): MapNode {
  const item = b.item;
  const num = Number(/#(\d+)$/.exec(b.id)?.[1] ?? 0);
  const ticket: MapTicket = {
    num, title: b.title, type: item.kind === "job" ? "other" : "task", status: "open", state: "ready", why: "", priority: null, tier: "", place: b.place,
    last_run: null, blocked_by: [], file: "", links: item.links,
  };
  return { id: b.id, ticket, title: b.title, state: b.state, other: b.map, x: 0, y: 0, w, h };
}

interface TextData extends Record<string, unknown> {
  text: string;
  now?: boolean;
}
/** A row's clock time, at its left. */
function Clock({ data }: NodeProps<Node<TextData>>): React.JSX.Element {
  return (
    <div className={cn("flex size-full items-center text-xs whitespace-nowrap tabular-nums", data.now === true ? "font-semibold text-brand" : "text-muted-foreground")}>{data.text}</div>
  );
}
interface FrameData extends Record<string, unknown> {
  text: string;
  ids: string[];
}
/**
 * A project's column as one framed group behind its boxes: its name and box count on top, and a button that fits the
 * view to just that column. The frame lets clicks through to the boxes; only its label takes them.
 */
function Head({ data }: NodeProps<Node<FrameData>>): React.JSX.Element {
  const rf = useReactFlow();
  return (
    <div className="size-full rounded-xl border border-dashed border-muted-foreground/30 bg-muted/25">
      <div className="pointer-events-auto flex h-9 items-center gap-2 px-3 text-sm">
        <span className="truncate font-semibold">{data.text}</span>
        <span className="text-xs text-muted-foreground tabular-nums">{data.ids.length}</span>
        <button
          type="button"
          aria-label={`Fit ${data.text} in view`}
          title="Fit this project in view"
          onClick={() => { void rf.fitView({ nodes: data.ids.map((id) => ({ id })), padding: 0.15, duration: 300 }); }}
          className="ml-auto inline-flex size-6 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <IconFocus2 className="size-3.5" aria-hidden />
        </button>
      </div>
    </div>
  );
}
/** The now line, across every column. */
function Now(): React.JSX.Element {
  return (
    <div className="relative size-full" aria-hidden>
      <div className="absolute inset-x-0 top-1/2 border-t-2 border-brand" />
    </div>
  );
}
interface DoneData extends Record<string, unknown> {
  d: NightDone;
}
/** Where every project's last ticket points: finished out of the night's total. */
function Done({ data }: NodeProps<Node<DoneData>>): React.JSX.Element {
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <div data-testid="night-done" className="flex size-full flex-col justify-center gap-0.5 rounded-lg border-2 border-foreground bg-card px-3 text-sm">
        <span className="flex items-center gap-1.5 font-semibold">
          <IconFlag className="size-4" aria-hidden />
          Done
        </span>
        <span className="text-xs text-muted-foreground tabular-nums">{data.d.line}</span>
      </div>
    </>
  );
}
interface FoldData extends Record<string, unknown> {
  f: NightFold;
  open: (map: string) => void;
}
/** A map's queued tickets as one box: its name, how many wait, and the first to start. A click shows them one by one. */
function Fold({ data }: NodeProps<Node<FoldData>>): React.JSX.Element {
  const { f } = data;
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <button
        type="button"
        data-testid="night-fold"
        aria-expanded={false}
        aria-label={`${f.title}: ${String(f.count)} queued, next ${f.next}. Show them`}
        title={`Show the ${String(f.count)} queued tickets of ${f.title}`}
        onClick={() => { data.open(f.map); }}
        className="relative flex size-full flex-col justify-between rounded-lg border-2 border-dashed border-border bg-muted/40 px-2.5 py-1.5 text-left text-xs shadow-sm hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none"
        style={{ borderLeftColor: f.hue, borderLeftWidth: 6, borderLeftStyle: "solid" }}
      >
        <span className="flex items-start gap-1.5">
          <IconStack2 className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <span className="line-clamp-2 leading-snug font-semibold">{f.title}</span>
        </span>
        <span className="flex items-center gap-1.5 text-[10px] leading-none text-muted-foreground">
          <span className="shrink-0 rounded-full bg-foreground/10 px-1.5 py-0.5 font-semibold text-foreground tabular-nums">{f.count} queued</span>
          <span className="truncate">Next: {f.next}</span>
          <IconChevronRight className="ml-auto size-3 shrink-0" aria-hidden />
        </span>
      </button>
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="!pointer-events-none !opacity-0" />
    </>
  );
}
interface RunData extends Data {
  /** The agent of its newest try, and the model it ran. */
  worker?: { readonly name: string; readonly model: string | null } | null;
  /** Its colour in the overview, where that is not its map's. */
  tint?: string;
}
/** The line a step's boxes hang from, with its name at the frame's left. */
function Step({ data }: NodeProps<Node<{ s: LayerStep }>>): React.JSX.Element {
  return <div data-testid="night-step" className="size-full border-t border-foreground/20 px-4 pt-1 text-xs leading-4 font-semibold whitespace-nowrap text-muted-foreground">{data.s.name}</div>;
}
/** An arrow on the way the layout found for it: down, sideways between two rows, down again. */
function Way({ id, data, style, markerStart, markerEnd }: EdgeProps<Edge<{ points: Point[] }>>): React.JSX.Element {
  return <BaseEdge id={id} path={roundedPath(data?.points ?? [])} {...(style && { style })} {...(markerStart !== undefined && { markerStart })} {...(markerEnd !== undefined && { markerEnd })} />;
}
/** An account and the model it ran, in words. */
const whoWords = (who: string | null, model: string | null): string => [who === null ? "Account not kept" : agentLabel(who), model].filter(Boolean).join(" · ");
/** A box's own lines in the steps: its map, and the account that worked on it (a running one's live line names it). */
function About({ b, colour }: { b: LayerBox; colour: string }): React.JSX.Element {
  return (
    <>
      {b.mapTitle !== "" && (
        <span className="flex items-center gap-1 text-[10px] leading-3">
          <span className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: b.hue }} aria-hidden />
          <span className="truncate">{b.mapTitle}</span>
        </span>
      )}
      {b.item.state !== "running" && (b.work.who !== null || b.block > 0) && (
        <span data-testid="box-agent" className={cn("flex items-center gap-1 text-[10px] leading-3", b.report !== null && "pr-14")}>
          <span className="size-2 shrink-0 rounded-[2px] ring-1 ring-card" style={{ backgroundColor: colour }} aria-hidden />
          <span className="truncate">{whoWords(b.work.who, b.work.model)}</span>
        </span>
      )}
    </>
  );
}
/** The work below a box's title part: as deep as its minutes, softer once done; hatched where none were kept. */
function Block({ b, colour }: { b: LayerBox; colour: string }): React.JSX.Element {
  const { lost } = b.work;
  return (
    <span
      data-testid="box-block"
      data-lost={lost}
      title={lost ? "Work time not kept" : undefined}
      className={cn("absolute -inset-x-0.5 top-[calc(100%+2px)] rounded-b-lg", lost ? "hatched" : b.item.state === "running" ? "growing" : b.item.state === "done" ? "opacity-50" : "opacity-85")}
      style={{ height: b.block, ...(lost ? { "--who": colour } : { backgroundColor: colour }) }}
    />
  );
}
/** Whose colour is whose, in a strip below the graph so it hides no box. A click on an account fades every other's tickets. */
function Legend({ people, colourOf, picked, pick }: { people: readonly { who: string | null; n: number }[]; colourOf: (who: string | null) => string; picked: string | null | undefined; pick: (who: string | null | undefined) => void }): React.JSX.Element {
  return (
    <div role="group" aria-label="Who worked" data-testid="who-legend" className="flex shrink-0 flex-wrap items-center gap-1 border-t px-3 py-1.5 text-xs">
      {people.map(({ who, n }) => (
        <button
          key={who ?? ""}
          type="button"
          aria-pressed={picked === who}
          title={picked === who ? "Show everyone's tickets again" : "Fade the others' tickets"}
          onClick={() => { pick(picked === who ? undefined : who); }}
          className={cn("inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", picked === who ? "border-foreground font-semibold" : "border-transparent hover:border-border")}
        >
          <span className="size-3 shrink-0 rounded-[3px]" style={{ backgroundColor: colourOf(who) }} aria-hidden />
          {whoWords(who, null)}
          <span className="text-muted-foreground tabular-nums">{n}</span>
        </button>
      ))}
    </div>
  );
}
/** The legend's scale, on the graph: how deep one hour of work is at this zoom. */
function Hour({ h }: { h: number }): React.JSX.Element {
  const zoom = useStore((s) => s.transform[2]);
  return (
    <Panel position="bottom-left" className="pointer-events-none !mb-4 !ml-14 flex items-end gap-1.5 rounded bg-card/90 px-1 text-xs leading-4 text-muted-foreground">
      <span data-testid="hour" className="w-1.5 border-y border-l border-current" style={{ height: h * zoom }} aria-hidden />
      1 h of work
    </Panel>
  );
}
/** The box every graph draws, with the agent that works (or worked) on it on its top edge. */
function RunBox(p: NodeProps<Node<RunData>>): React.JSX.Element {
  const w = p.data.worker ?? null;
  return (
    <>
      <Box {...p} />
      {w !== null && p.data.about === undefined && (
        <span data-testid="box-agent" className={cn("pointer-events-none absolute -top-2.5 right-2 inline-flex h-5 max-w-[80%] items-center gap-1 rounded-full border bg-card px-1.5 text-[11px] leading-none text-foreground", p.data.dim === true && "opacity-25")}>
          <IconRobot className="size-3 shrink-0" aria-hidden />
          <span className="truncate">{[agentLabel(w.name), w.model].filter(Boolean).join(" · ")}</span>
        </span>
      )}
    </>
  );
}
/** The other map a ticket comes from or leads to, with a short dashed arrow into the ticket or out of it; a click opens that map with the linked ticket picked. */
function Tag({ data }: NodeProps<Node<{ t: LayerTag; dim: boolean; open: (t: LayerTag) => void }>>): React.JSX.Element {
  const { t } = data;
  const from = t.side === "from";
  const word = from ? "From" : "To";
  return (
    <div className={cn("relative flex size-full items-center", data.dim && "opacity-25")}>
      <svg aria-hidden className="pointer-events-none absolute top-0 left-0 overflow-visible text-muted-foreground" width={1} height={1} fill="none" stroke="currentColor" strokeWidth={1.5}>
        {/* from: down into the box's left corner; to: down out of the box's middle, then across */}
        <path d={from ? `M10 ${String(TAG_H)}V${String(TAG_UP - 5)}` : `M${String(-TAG_ASIDE)} ${String(-TAG_DOWN)}V${String(TAG_H / 2)}H-5`} strokeDasharray="4 3" />
        <path d={from ? `M6 ${String(TAG_UP - 6)}L10 ${String(TAG_UP)}L14 ${String(TAG_UP - 6)}z` : `M-6 ${String(TAG_H / 2 - 4)}L0 ${String(TAG_H / 2)}L-6 ${String(TAG_H / 2 + 4)}z`} fill="currentColor" stroke="none" />
      </svg>
      <button
        type="button"
        data-testid="map-tag"
        title={t.hover}
        aria-label={`${word} ${t.name}${t.more > 0 ? ` and ${String(t.more)} more` : ""}: open it`}
        onClick={() => { data.open(t); }}
        className="nopan pointer-events-auto inline-flex h-full max-w-full items-center gap-1 rounded-md border border-dashed border-muted-foreground/60 bg-card px-1.5 text-[11px] leading-none text-muted-foreground hover:border-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      >
        <span className="truncate">{`${word} ${t.name}`}</span>
        {t.more > 0 && <span className="shrink-0 font-semibold">{`+${String(t.more)}`}</span>}
      </button>
    </div>
  );
}
const nodeTypes = { tag: Tag, box: RunBox, clock: Clock, head: Head, now: Now, done: Done, fold: Fold, step: Step, card: Card, apart: Apart };
const edgeTypes = { way: Way };
/** Where a step's box takes its arrows, and gives them below its block, said outright: they draw at once, before any box is measured. */
const handlesOf = (h: number) => [
  { type: "target" as const, position: Position.Top, x: NODE_W / 2, y: 0, width: 1, height: 1 },
  { type: "source" as const, position: Position.Bottom, x: NODE_W / 2, y: h, width: 1, height: 1 },
];
/** A row's name at the graph's left edge, in the gap above the row, once its own label has scrolled out on that side. */
function StepNames({ steps }: { steps: readonly LayerStep[] }): React.JSX.Element {
  const [x, y, zoom] = useStore((s) => s.transform);
  const height = useStore((s) => s.height);
  const left = -x / zoom;
  return (
    <div aria-hidden className="pointer-events-none absolute inset-0 z-4 overflow-hidden">
      {steps.filter((s) => s.x + STEP_W / 2 < left && s.x + s.w > left && s.y * zoom + y > 0 && s.y * zoom + y < height).map((s) => (
        <span key={s.id} data-testid="step-name" className="absolute left-1 rounded bg-foreground px-1.5 text-[11px] leading-4 font-semibold whitespace-nowrap text-background" style={{ top: s.y * zoom + y - 18 }}>
          {s.name}
        </span>
      ))}
    </div>
  );
}
/** Centres again as each map's links come in, which moves boxes to their steps; not once the owner has moved the view. */
function Recentre({ read, moved, centre }: { /** How many maps have been read. */ read: number; moved: React.RefObject<boolean>; centre: (rf: ReactFlowInstance) => void }): null {
  const rf = useReactFlow();
  const last = useRef(centre);
  useEffect(() => { last.current = centre; }, [centre]);
  useEffect(() => {
    // after the graph has taken the new boxes
    const t = setTimeout(() => { if (!moved.current) last.current(rf); }, 50);
    return () => { clearTimeout(t); };
  }, [read, moved, rf]);
  return null;
}

/** One switch per map with two or more queued tickets: folded into one box, or shown one by one. */
function FoldChips({ maps, toggle }: { maps: readonly NightFoldable[]; toggle: (map: string) => void }): React.JSX.Element {
  return (
    <ScrollRow label="Queued" className="flex-wrap text-xs">
      <span className="px-1 font-semibold text-muted-foreground">Queued</span>
      {maps.map((m) => (
        <button
          key={m.map}
          type="button"
          aria-pressed={m.open}
          title={m.open ? `Fold the ${String(m.count)} queued tickets of ${m.title} into one box` : `Show the ${String(m.count)} queued tickets of ${m.title}`}
          onClick={() => { toggle(m.map); }}
          className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border bg-card pr-2.5 pl-2 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {m.open ? <IconChevronDown className="size-3.5" aria-hidden /> : <IconChevronRight className="size-3.5" aria-hidden />}
          <span className="size-2.5 rounded-full" style={{ backgroundColor: m.hue }} aria-hidden />
          <span className="max-w-40 truncate">{m.title}</span>
          <span className="text-muted-foreground tabular-nums">{m.count}</span>
        </button>
      ))}
    </ScrollRow>
  );
}

/** One chip per map (spans, not list rows, so j and k skip them): pressed shows it, unpressed hides it with its arrows; the arrow opens the map's own graph. */
function Chips({ frames, hide, fit }: { frames: readonly NightFrame[]; hide: (map: string) => void; fit?: (project: string) => void }): React.JSX.Element {
  // grouped by project, each group led by the project's name
  const projectOf = (f: NightFrame): string => (f.map === "" ? "" : (f.map.split("/")[0] ?? ""));
  const order = [...new Set(frames.map(projectOf))];
  const sorted = order.flatMap((p) => frames.filter((f) => projectOf(f) === p));
  return (
    <ScrollRow label="Maps" className={cn("text-xs", fit !== undefined && "flex-wrap")}>
      {sorted.map((f, n) => (
        <span key={f.id} className="inline-flex shrink-0 items-center gap-1.5">
          {projectOf(f) !== "" && (n === 0 || projectOf(sorted[n - 1] ?? f) !== projectOf(f)) && (
            <span className={cn("inline-flex shrink-0 items-center", n > 0 && "ml-2 border-l pl-2")}>
              {fit === undefined ? (
                <span className="px-1 font-semibold text-muted-foreground">{projectOf(f)}</span>
              ) : (
                <button
                  type="button"
                  title={`Fit ${projectOf(f)} in view`}
                  onClick={() => { fit(projectOf(f)); }}
                  className="inline-flex h-7 items-center gap-1 rounded-md px-1 font-semibold text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                >
                  <IconFocus2 className="size-3.5" aria-hidden />
                  {projectOf(f)}
                </button>
              )}
            </span>
          )}
        <span className="inline-flex shrink-0 items-center rounded-full border bg-card">
          <button
            type="button"
            aria-pressed={!f.hidden}
            title={`${f.title}: ${f.line}. ${f.hidden ? "Show" : "Hide"} this map`}
            onClick={() => { hide(f.map); }}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-full pr-1.5 pl-2.5 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
              f.hidden ? "text-muted-foreground line-through" : "text-foreground",
            )}
          >
            <span className={cn("size-2.5 rounded-full", f.hidden && "opacity-40")} style={{ backgroundColor: f.hue }} aria-hidden />
            <span className="max-w-56 truncate">{f.title}</span>
            <span className="text-muted-foreground tabular-nums">{f.boxes.length}</span>
          </button>
          {f.map !== "" && (
            <button
              type="button"
              aria-label={`Open the map ${f.title}`}
              title="Show this map's own graph"
              onClick={() => { setLink({ project: f.map.split("/")[0] ?? "", map: f.map }); }}
              className="inline-flex size-7 items-center justify-center rounded-full text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            >
              <IconArrowUpRight className="size-3.5" aria-hidden />
            </button>
          )}
        </span>
        </span>
      ))}
    </ScrollRow>
  );
}

/** The map chips inside the graph: a project's name fits the view to that project's boxes. */
function FlowChips({ frames, hide, boxes }: { frames: readonly NightFrame[]; hide: (map: string) => void; boxes: readonly Pick<Spot, "id" | "map">[] }): React.JSX.Element {
  const rf = useReactFlow();
  const fit = (project: string): void => {
    const ids = boxes.filter((b) => b.map.split("/")[0] === project).map((b) => ({ id: b.id }));
    if (ids.length > 0) void rf.fitView({ nodes: ids, padding: 0.15, maxZoom: 1, duration: 300 });
  };
  return <Chips frames={frames} hide={hide} fit={fit} />;
}

/** A box or a card on the canvas: what the view is moved by. */
type Spot = Pick<NightBox, "id" | "map" | "project" | "x" | "y"> & { w: number; h: number };

/** The narrowest zoom a box still reads at: the graph opens no smaller. */
const READ_ZOOM = 0.75;

/** What the graph's own bar takes of it at the top. */
const BAR_ROOM = 56;
/** The graph's own size on the page. */
interface Room {
  w: number;
  h: number;
  /** The graph starts at 0, and its top may not stand under the graph's bar. */
  clear: boolean;
}
/**
 * Brings what runs now into view, big enough to read: every running box when they fit, else the project with the most,
 * else its first. Of two projects with as many, the one whose tickets have arrows. Counted from the boxes themselves: the graph may still hold the places of the build before.
 */
function showRunning(rf: Pick<ReactFlowInstance, "setCenter">, running: readonly Spot[], linked: ReadonlySet<string>, room: Room, duration = 0): void {
  const by = new Map<string, Spot[]>();
  for (const b of running) by.set(b.project, [...(by.get(b.project) ?? []), b]);
  const joined = (bs: readonly Spot[]): number => bs.filter((b) => linked.has(b.id)).length;
  const most = [...by.values()].reduce((a, b) => (b.length > a.length || (b.length === a.length && joined(b) > joined(a)) ? b : a), []);
  const around = (bs: readonly Spot[]) => {
    const [x, y] = [Math.min(...bs.map((b) => b.x)), Math.min(...bs.map((b) => b.y))];
    const [w, h] = [Math.max(...bs.map((b) => b.x + b.w)) - x, Math.max(...bs.map((b) => b.y + b.h)) - y];
    return { x: x + w / 2, y: y + h / 2, zoom: room.w > 0 && room.h > 0 ? Math.min(1, (0.8 * room.w) / w, (0.8 * room.h) / h) : 0.85 };
  };
  const views = [running, most, most.slice(0, 1)].map(around);
  const v = views.find((o) => o.zoom >= READ_ZOOM) ?? views[2];
  if (v === undefined) return;
  const zoom = Math.max(READ_ZOOM, v.zoom);
  const top = room.h / 2 - v.y * zoom;
  const under = room.clear && top > -HEAD * zoom && top < BAR_ROOM;
  void rf.setCenter(v.x, under ? (room.h / 2 - BAR_ROOM) / zoom : v.y, { zoom, duration });
}

const readingWords = (n: number): string => `Reading the links of ${String(n)} ${n === 1 ? "map" : "maps"}`;

const SHOWS: readonly [FlowShow, string, string][] = [
  ["work", "At work", "Maps with a ticket running, in its checks or in review"],
  ["left", "Unfinished", "Maps with a ticket that is not done yet"],
  ["all", "All", "Every map of this run, the finished ones too"],
];
/** Which of the run's maps the cards show, each choice with how many it has. */
function ShowMaps({ pick, className }: { pick: FlowPick; className?: string }): React.JSX.Element {
  return (
    <div role="group" aria-label="Maps to show" className={cn("inline-flex h-8 items-center rounded-full border bg-card p-0.5 text-xs shadow-sm", className)}>
      {SHOWS.map(([id, words, title]) => (
        <button
          key={id}
          type="button"
          aria-pressed={pick.show === id}
          title={title}
          disabled={pick.maps[id].size === 0}
          onClick={() => { setLink({ fs: id }); }}
          className={cn("inline-flex h-full items-center gap-1.5 rounded-full px-3 whitespace-nowrap focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50", pick.show === id ? "bg-foreground text-background" : "hover:bg-accent")}
        >
          {words}
          <span className="tabular-nums">{pick.maps[id].size}</span>
        </button>
      ))}
    </div>
  );
}

/** The graph's own bar: the way back up from one map, what runs now, and which maps show. */
function GraphBar({ up, shows, unread, running, linked, room, frames, hide, boxes, chips, folds }: { /** The open map's name, when a card opened it. */ up: string | null; /** Which cards show; null where the choice is not there. */ shows: FlowPick | null; /** Maps whose links are still on their way. */ unread: number; running: readonly Spot[]; linked: ReadonlySet<string>; room: () => Room; frames: readonly NightFrame[]; hide: (map: string) => void; boxes: readonly Spot[]; chips: React.JSX.Element; folds: React.JSX.Element | null }): React.JSX.Element {
  const rf = useReactFlow();
  const off = frames.filter((f) => f.hidden).length;
  const pill = "inline-flex h-8 items-center gap-1.5 rounded-full border bg-card px-3 text-xs shadow-sm hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none";
  return (
    <Panel position="top-left" className="!m-3 flex items-center gap-2">
      {up !== null && (
        <>
          {/* an open ticket holds its own map open: it closes with the map */}
          <button type="button" className={pill} onClick={() => { setLink({ fm: "", t: "" }); }}>
            <IconArrowLeft className="size-3.5" aria-hidden />
            All maps
          </button>
          <span data-testid="open-map" className="max-w-72 truncate rounded-full bg-card px-2 text-sm leading-8 font-semibold">{up}</span>
        </>
      )}
      {shows !== null && <ShowMaps pick={shows} />}
      {running.length > 0 && shows?.show !== "work" && (
        <button type="button" className={pill} onClick={() => { showRunning(rf, running, linked, room(), 300); }}>
          <IconFocusCentered className="size-3.5" aria-hidden />
          Show running
        </button>
      )}
      {up === null && shows === null && <Popover>
        <PopoverTrigger className={pill}>
          <IconFilter className="size-3.5" aria-hidden />
          Choose maps
          {off > 0 && <span className="text-warn">{`${String(off)} hidden`}</span>}
        </PopoverTrigger>
        <PopoverContent align="start" aria-label="Choose maps" className="flex max-h-[60dvh] w-[min(44rem,calc(100vw-2rem))] flex-col gap-3 overflow-y-auto">
          {chips}
          <FlowChips frames={frames} hide={hide} boxes={boxes} />
          {folds}
        </PopoverContent>
      </Popover>}
      {unread > 0 && (
        <span role="status" className="inline-flex h-8 items-center gap-1.5 rounded-full border bg-card px-3 text-xs text-muted-foreground shadow-sm">
          <IconLoader2 className="size-3.5 motion-safe:animate-spin" aria-hidden />
          {readingWords(unread)}
        </span>
      )}
    </Panel>
  );
}

/** One list grouped by map: the narrow form of the timeline, and all the Wi-Fi phone page shows. */
function List({ frames }: { frames: readonly NightFrame[] }): React.JSX.Element {
  return (
    <div data-testid="night-list" className="flex flex-col gap-4">
      {frames.filter((f) => !f.hidden).map((f) => (
        <section key={f.id} aria-label={f.title} className="flex flex-col gap-1.5">
          <h3 className="flex flex-wrap items-baseline gap-x-2 text-sm font-semibold">
            {f.map === "" ? (
              f.title
            ) : (
              <button type="button" className="text-left hover:underline" onClick={() => { setLink({ project: f.map.split("/")[0] ?? "", map: f.map }); }}>
                {f.title}
              </button>
            )}
            <span className="text-xs font-normal text-muted-foreground">{f.line}</span>
          </h3>
          <ol className="flex flex-col gap-1.5">
            {f.boxes.map((b) => (
              <li key={b.id} className="relative">
                <button
                  type="button"
                  onClick={() => { setLink({ t: b.id }); }}
                  className={cn("flex w-full flex-col gap-0.5 rounded-lg border-2 px-3 py-2 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", TONE[b.state])}
                >
                  <span className="font-medium">{b.title}</span>
                  <span className="flex items-center gap-1 text-xs">
                    <StateGlyph s={b.state} />
                    {b.foot}
                  </span>
                </button>
                {b.report !== null && (
                  <a href={b.report} className="absolute right-3 bottom-2 text-xs text-brand underline-offset-2 hover:underline">
                    Report
                  </a>
                )}
              </li>
            ))}
          </ol>
        </section>
      ))}
    </div>
  );
}

/** The first layer on a narrow screen: each map's card as wide as the page, in the graph's order, and under it the maps it waits for. */
function MapList({ g, colourOf }: { g: MapCardGraph; colourOf: (who: string | null) => string }): React.JSX.Element {
  return (
    <div data-testid="night-list" className="flex flex-col gap-5">
      {g.columns.map(({ project }) => (
        <section key={project} aria-label={project} className="flex flex-col gap-2">
          {g.columns.length > 1 && <h3 className="text-sm font-semibold text-muted-foreground">{project}</h3>}
          <ol className="flex flex-col gap-3">
            {g.cards.filter((c) => c.project === project).sort((a, b) => a.y - b.y || a.x - b.x).map((c) => (
              <li key={c.id} className="flex min-w-0 flex-col gap-1">
                <CardFace c={c} minute={g.minute} colourOf={colourOf} lit={null} className="gap-1" />
                {c.needs.length > 0 && <p data-testid="map-needs" className="px-3 text-sm text-muted-foreground">{`Needs ${c.needs.join(", ")}`}</p>}
              </li>
            ))}
          </ol>
        </section>
      ))}
    </div>
  );
}

/** The second layer on a narrow screen: a map's tickets by step, each with a bar as long as its work (`longest` fills the row, the same in every map) and its tags to other maps above and below. */
function StepList({ g, longest, colourOf, openTag }: { g: LayerGraph; longest: number; colourOf: (who: string | null) => string; openTag: (t: LayerTag) => void }): React.JSX.Element {
  const projectOf = (s: LayerStep): string => s.id.slice(0, s.id.lastIndexOf(":"));
  // a box hangs from the last line of its project at or above it
  const stepOf = (b: LayerBox): string | undefined => g.steps.findLast((s) => projectOf(s) === b.project && s.y <= b.y)?.id;
  // in a list there are no arrows to keep apart: a step reads in the order of its tickets' numbers
  const boxes = [...g.boxes].sort((a, b) => collator.compare(a.id, b.id));
  const tag = (ticket: string, side: LayerTag["side"]): React.JSX.Element | null => {
    const t = g.tags.find((o) => o.ticket === ticket && o.side === side);
    if (t === undefined) return null;
    return (
      <button
        type="button"
        data-testid="map-tag"
        title={t.hover}
        onClick={() => { openTag(t); }}
        className="inline-flex min-h-10 max-w-full items-center gap-1 rounded-md border border-dashed border-muted-foreground/60 bg-card px-3 text-xs text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      >
        <span className="truncate">{`${side === "from" ? "From" : "To"} ${t.name}`}</span>
        {t.more > 0 && <span className="shrink-0 font-semibold">{`+${String(t.more)}`}</span>}
      </button>
    );
  };
  return (
    <div data-testid="night-list" className="flex flex-col gap-5">
      {g.steps.map((s) => (
        <section key={s.id} aria-label={s.name} className="flex flex-col gap-2">
          <h3 className="border-t border-foreground/20 pt-1 text-xs font-semibold text-muted-foreground">{g.columns.length > 1 ? `${projectOf(s)} · ${s.name}` : s.name}</h3>
          <ol className="flex flex-col gap-3">
            {boxes.filter((b) => stepOf(b) === s.id).map((b) => {
              const { mins, lost, who, model } = b.work;
              const colour = colourOf(who);
              return (
                <li key={b.id} className="flex min-w-0 flex-col items-start gap-1">
                  {tag(b.id, "from")}
                  <button
                    type="button"
                    data-testid="step-ticket"
                    onClick={() => { setLink({ t: b.id }); }}
                    className={cn("flex w-full flex-col gap-1 rounded-lg border-2 px-3 py-2 text-left text-sm wrap-anywhere focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", b.state === "running" ? "border-brand bg-brand/5" : TONE[b.state])}
                  >
                    <span className="font-medium">{b.title}</span>
                    {b.mapTitle !== "" && <span className="text-xs">{b.mapTitle}</span>}
                    <span className="flex items-center gap-1 text-xs">
                      <StateGlyph s={b.state} />
                      {b.foot}
                      <WhereTag item={b.item} className="ml-auto" />
                    </span>
                    {(who !== null || b.block > 0) && <span data-testid="box-agent" className="text-xs">{whoWords(who, model)}</span>}
                    {mins !== null && <span data-testid="step-bar" aria-hidden className="h-2 min-w-0.5 rounded-[3px]" style={{ width: `${String((100 * mins) / longest)}%`, backgroundColor: colour }} />}
                    {lost && <span data-testid="step-bar" aria-hidden title="Work time not kept" className="hatched h-2 w-4" style={{ "--who": colour } as React.CSSProperties} />}
                  </button>
                  {tag(b.id, "to")}
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </div>
  );
}

const ARROW = { type: MarkerType.ArrowClosed, width: 16, height: 16 } as const;
const NO_BOXES: readonly NightBox[] = [];
/** The whole graph in view: the room at its sides. */
const CARDS_PAD = 16;
/** The room a project's frame leaves around its boxes. */
const FRAME_PAD = 12;

/**
 * The live run's graph, or the graph of the run it is given (History's). An ended run is `frozen`: it draws from what
 * it kept (its maps' order, its repos' limits, its end time and each ticket's arrows), never from today's queue.
 * Either narrows to the sidebar's pick.
 */
export function NightGraphDown({ items: given, title, frozen, empty, ...rest }: NightGraphProps): React.JSX.Element | null {
  const wheel = useWheelZoom();
  const { t: picked, fm, fs } = useLink();
  const { state, tickets, scope, ix } = useBoard();
  const wide = useWide();
  const live = liveItems(state.queue, state);
  const items = given ?? live;
  const order = frozen === undefined ? state.queue.maps : frozen.maps;
  const maps = useMemo(() => [...new Set([...(order ?? []), ...items.filter((i) => i.kind === "ticket").map((i) => i.key.replace(/#\d+$/, ""))])], [order, items]);
  const steps = useGraphLayout() !== "timeline";
  // a frozen run reads today's map routes for the minutes on its tickets' notes, which only the steps draw, and for the
  // tickets that kept no arrows (runs from before ticket 169)
  const needRoutes = steps || frozen === undefined || items.some((i) => i.kind === "ticket" && i.after === undefined);
  const routes = useMapRoutes(needRoutes ? maps : []);
  const data = routes.map((r) => r.data);
  const read = routes.filter((r) => !r.isPending).length;
  const moved = useRef(false);
  // a live ticket whose map is not read yet tells the links it kept when it started, as every ticket of an ended run does
  const info = useMemo(() => {
    const known = new Set(data.flatMap((m) => (m === undefined ? [] : [m.map])));
    return frozenInfo(frozen === undefined ? items.filter((i) => i.kind === "ticket" && !known.has(i.key.replace(/#\d+$/, ""))) : items, infoOf(data, tickets ?? []));
  }, [frozen, items, data, tickets]);
  const kept = useMemo(() => keptOf(data), [data]);
  const repos = frozen === undefined ? state.queue.repos : frozen.repos;
  const atOnce = useMemo(() => atOnceOf(repos), [repos]);
  // the clock of the steps to come moves once a minute; an ended run's stands at its end
  const ticking = Math.floor(useNow() / 60) * 60;
  const minute = frozen?.ended ?? ticking;
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set());
  // queued tickets fold into one box per map; a map opened here stays open while the page is
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const toggle = (map: string): void => {
    setOpen((o) => {
      const n = new Set(o);
      if (!n.delete(map)) n.add(map);
      return n;
    });
  };
  const frame = useRef<HTMLDivElement>(null);
  const hide = (map: string): void => {
    setHidden((h) => {
      const n = new Set(h);
      if (!n.delete(map)) n.add(map);
      return n;
    });
  };
  // the columns (bands) keep their order and size, so an update moves nothing that stays
  const [memo] = useState(() => new Map<boolean, NightMemo>());
  // the steps open on the maps' cards. The open ticket's map wins over the one in the link; a map this run does not hold opens nothing
  const here = steps && scope.map === "" ? items.filter((i) => itemInScope(scope, i)) : [];
  const own = here.find((i) => i.key === picked);
  const pickedMap = own === undefined ? "" : groupOf(own);
  const opened = pickedMap !== "" ? pickedMap : here.some((i) => groupOf(i) === fm) ? fm : "";
  // the two layers as lists on a narrow screen; the Wi-Fi phone page stays as it was
  const layered = steps && !IN_PHONE;
  // the ticket's map stays open once the ticket closes, and in a copied link
  useEffect(() => {
    if ((wide || layered) && pickedMap !== "" && pickedMap !== fm) setLink({ fm: pickedMap }, true);
  }, [wide, layered, pickedMap, fm]);
  // another layer of the lists starts at its top, not where the last one was scrolled to
  const lists = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (lists.current !== null && lists.current.getBoundingClientRect().top < 0) lists.current.scrollIntoView();
  }, [opened]);
  // a map picked in the sidebar is one map already: its steps, as before
  const cards = steps && scope.map === "" && opened === "";
  // the live run's cards only: an ended run shows whole
  const shows = useMemo(() => (cards && given === undefined ? flowPick(items.filter((i) => itemInScope(scope, i)), fs) : null), [cards, given, items, scope, fs]);
  const drawn = useMemo(() => {
    const on = shows === null || shows.show === "all" ? null : shows.maps[shows.show];
    const input = { items: on === null ? items : items.filter((i) => on.has(groupOf(i))), maps: order ?? [], info, scope, hidden, atOnce, now: minute, kept };
    if (cards) return { is: "cards" as const, g: mapCardGraph({ ...input, prev: memo.get(true), ...(shows?.show === "work" && { across: 2 }) }) };
    if (steps) return { is: "steps" as const, g: layerGraph({ ...input, prev: memo.get(true), ...(opened !== "" && { only: opened }) }) };
    return { is: "timeline" as const, g: nightGraph({ ...input, fold: true, open, prev: memo.get(false) }) };
  }, [cards, steps, opened, shows, items, order, info, scope, hidden, open, atOnce, minute, memo, kept]);
  const g = drawn.g;
  const boxes: readonly NightBox[] = drawn.is === "cards" ? NO_BOXES : drawn.g.boxes;
  useEffect(() => {
    memo.set(steps, g.memo);
  }, [steps, g, memo]);
  // who worked on what is drawn, in the order of their colours; the picked one's tickets are lit, within the panel's own pick
  const [who, setWho] = useState<string | null | undefined>(undefined);
  const works: readonly { key: string; work: Work }[] = drawn.is === "timeline" ? [] : drawn.is === "cards" ? drawn.g.cards.flatMap((c) => c.bars.flat()) : drawn.g.boxes.map((b) => ({ key: b.id, work: b.work }));
  const ran = works.filter((w) => w.work.who !== null || w.work.mins !== null || w.work.lost);
  const installed = Object.keys(state.installed);
  const gone = [...new Set(items.flatMap((i) => workerOf(i, minute)?.name ?? []))].sort();
  const colourOf = (w: string | null): string => whoColour(w, installed, gone);
  const ranks = [...installed, ...gone];
  const people = [...new Set(ran.map((w) => w.work.who))].map((w) => ({ who: w, n: ran.filter((o) => o.work.who === w).length, at: w === null ? Infinity : ranks.indexOf(w) })).sort((a, b) => a.at - b.at);
  const chosen = people.some((o) => o.who === who) ? who : undefined;
  const panelLit = rest.lit ?? null;
  const lit = chosen === undefined ? panelLit : new Set(ran.filter((w) => w.work.who === chosen && (panelLit === null || panelLit.has(w.key))).map((w) => w.key));
  // a box flashes when its state changes after the graph has shown
  const [settled, setSettled] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => { setSettled(true); }, 600);
    return () => { clearTimeout(t); };
  }, []);
  const [last] = useState(() => new Map<string, string>());
  const changed = new Set<string>();
  if (settled) for (const b of boxes) if (last.has(b.id) && last.get(b.id) !== b.item.state) changed.add(b.id);
  useEffect(() => {
    for (const b of boxes) last.set(b.id, b.item.state);
  }, [boxes, last]);

  // the arrows of the ticket pointed at, else of the open one: the whole chain before it and after it; of a card, its own arrows
  const [over, setOver] = useState("");
  const chain = useMemo(() => {
    if (drawn.is === "timeline") return null;
    if (drawn.is === "cards") return nearCards(drawn.g.edges, over);
    const id = drawn.g.boxes.some((b) => b.id === over) ? over : picked;
    // the path runs through other maps too, so it counts every link of the run, not only the arrows drawn
    const links = drawn.g.links;
    return links.some((l) => l.includes(id)) ? chainOf(links, id) : null;
  }, [drawn, over, picked]);

  // every project of the run, whatever the page is narrowed to, so another one is a click away
  const projects = tally(items.map((i) => itemProject(i, ix.byKey.get(i.key))));
  // a wide screen's sidebar is always open and picks the project: the chips are for a screen without it
  const chips = <div className="contents lg:hidden"><ProjectChips counts={projects} label="Projects in the run" /></div>;
  if (g.frames.length === 0) return scope.project !== "" && projects.length > 0 ? <div className="flex flex-col gap-3">{chips}{empty}</div> : (empty ?? null);
  const fixed = { draggable: false, connectable: false, selectable: false, focusable: false } as const;
  const boxNode = (b: NightBox, w: number, h: number): Node<RunData> => ({
    id: b.id, type: "box", position: { x: b.x, y: b.y }, width: w, height: h, draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" }, className: pickedClass(picked === b.id),
    data: { dim: lit !== null && !lit.has(b.id), worker: workerOf(b.item, minute), n: nodeOf(b, w, h), map: b.map, ...(b.place === null && { foot: b.foot }), key: b.id, report: b.report, flash: changed.has(b.id), hue: b.hue, dashed: b.phase === "next", bands: b.bands, tip: stageTip(b.item, minute), ...(frozen === undefined && { item: b.item }) },
  });
  const doneNode = (d: NightDone): Node => ({ id: DONE_ID, type: "done", position: { x: d.x, y: d.y }, width: NODE_W, height: NODE_H, data: { d }, ...fixed });
  const headNode = (project: string, ids: string[], x: number, width: number, height: number): Node => ({
    id: `head:${project}`, type: "head", position: { x, y: 0 }, width, height, data: { text: project, ids }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed,
  });
  const stepBox = (b: LayerBox): Node<RunData> => {
    const n = boxNode(b, NODE_W, LAYER_H);
    const colour = colourOf(b.work.who);
    return {
      ...n, height: b.h, handles: handlesOf(b.h),
      data: { ...n.data, foot: b.foot, dashed: b.work.mins === null && !b.work.lost && b.phase !== "now", tint: colour, slab: LAYER_H, about: <About b={b} colour={colour} />, ...(b.block > 0 && { block: <Block b={b} colour={colour} /> }) },
    };
  };
  // the linked ticket's map opens with it picked (on a narrow screen with nothing picked: a pick there is a sheet over the
  // map); one of another project than the sidebar's pick takes the pick along
  const openTag = (t: LayerTag): void => {
    setLink({ fm: t.map, t: wide ? t.target : "", ...(scope.project !== "" && scope.project !== t.project && { project: t.project }) });
  };
  const tagNode = (t: LayerTag): Node => ({
    id: t.id, type: "tag", position: { x: t.x, y: t.y }, width: t.w, height: t.h, data: { t, dim: chain !== null && !chain.has(t.ticket), open: openTag }, ...fixed, style: { pointerEvents: "none" },
  });
  const minuteH = drawn.is === "cards" ? drawn.g.minute : HOUR_H / 60;
  const cardNode = (c: MapCard): Node<CardData> => ({
    id: c.id, type: "card", position: { x: c.x, y: c.y }, width: CARD_W, height: CARD_H, handles: CARD_HANDLES, draggable: false, connectable: false, selectable: false, focusable: false, style: { pointerEvents: "all" },
    data: { c, minute: minuteH, colourOf, lit, hue: c.hue, dim: chain !== null ? !chain.has(c.id) : over !== c.id && lit !== null && !c.bars.flat().some((b) => lit.has(b.key)) },
  });
  const nodes: Node[] = drawn.is === "cards" ? [
    ...drawn.g.columns.map((c): Node => headNode(c.project, c.ids, c.x, c.w, c.h)),
    ...drawn.g.notes.map((n): Node => ({ id: n.id, type: "apart", position: { x: n.x, y: n.y }, width: n.w, height: n.h, data: { text: n.text }, ...fixed })),
    ...drawn.g.cards.map(cardNode),
  ] : drawn.is === "steps" ? [
    ...drawn.g.columns.map((c): Node => headNode(c.project, c.ids, c.x, c.w, c.h)),
    ...drawn.g.steps.map((s): Node => ({ id: `step:${s.id}`, type: "step", position: { x: s.x, y: s.y }, width: s.w, height: s.h, data: { s }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed })),
    ...drawn.g.boxes.map(stepBox),
    ...drawn.g.tags.map(tagNode),
  ] : [
    ...drawn.g.columns.map((c): Node => {
      const its = drawn.g.boxes.filter((b) => b.project === c.project);
      const folds = drawn.g.folds.filter((f) => f.project === c.project);
      const bottom = Math.max(HEAD, ...its.map((b) => b.y + b.h), ...folds.map((f) => f.y + NODE_H)) + FRAME_PAD;
      return {
        id: `head:${c.project}`, type: "head", position: { x: c.x - FRAME_PAD, y: 0 }, width: c.w + 2 * FRAME_PAD, height: bottom,
        data: { text: c.project, ids: [...its.map((b) => b.id), ...folds.map((f) => f.id)] }, zIndex: -1, style: { pointerEvents: "none" }, ...fixed,
      };
    }),
    ...drawn.g.rows.map((r): Node => ({ id: `clock:${String(r.row)}`, type: "clock", position: { x: 0, y: r.y }, width: CLOCK_W - 12, height: NODE_H, data: { text: r.clock, now: r.phase === "now" }, ...fixed })),
    ...(drawn.g.nowY !== null ? [{ id: "now", type: "now", position: { x: 0, y: drawn.g.nowY - 6 }, width: Math.max(CLOCK_W + NODE_W, spanOf(drawn.g)), height: 12, data: {}, zIndex: -1, ...fixed } satisfies Node] : []),
    ...drawn.g.boxes.map((b) => boxNode(b, NODE_W, b.h)),
    ...drawn.g.folds.map((f): Node<FoldData> => ({ id: f.id, type: "fold", position: { x: f.x, y: f.y }, width: NODE_W, height: NODE_H, draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" }, data: { f, open: toggle, hue: f.hue } })),
    ...(drawn.g.done !== null ? [doneNode(drawn.g.done)] : []),
  ];
  // what still holds a ticket back stands out from what is done; the pointed-at ticket's own chain from both
  const stepEdge = (e: LayerEdge | MapEdge): Edge => {
    const mine = chain !== null && (drawn.is === "cards" ? e.from === over || e.to === over : chain.has(e.from) && chain.has(e.to));
    const away = chain !== null ? !mine : drawn.is === "steps" && lit !== null && !(lit.has(e.from) && lit.has(e.to));
    const stroke = mine ? "var(--brand)" : e.holds ? "var(--foreground)" : "var(--muted-foreground)";
    return {
      id: e.id, source: e.from, target: e.to, focusable: false, markerEnd: { ...ARROW, color: stroke }, ...("both" in e && e.both && { markerStart: { ...ARROW, color: stroke, orient: "auto-start-reverse" } }), zIndex: mine ? 1 : 0,
      ...(mine && { className: "in-chain" }),
      ...(e.points === null ? { type: "smoothstep" } : { type: "way", data: { points: e.points } }),
      style: { stroke, strokeWidth: mine ? 2.5 : 1.5, opacity: away ? 0.15 : mine || e.holds ? 1 : 0.6, ...(e.across && { strokeDasharray: "5 4" }) },
    };
  };
  const edges: Edge[] = drawn.is !== "timeline" ? drawn.g.edges.map(stepEdge) : drawn.g.edges.map((e) => ({
    id: e.id, source: e.from, target: e.to, focusable: false, markerEnd: ARROW,
    style: e.to === DONE_ID
      ? { stroke: "var(--border)", strokeWidth: 1.5 }
      : { stroke: "var(--muted-foreground)", strokeWidth: 1.5, ...(e.across ? { strokeDasharray: "5 4" } : {}), ...(lit !== null && !(lit.has(e.from) && lit.has(e.to)) ? { opacity: 0.2 } : {}) },
  }));
  const spots: readonly Spot[] = drawn.is === "cards" ? drawn.g.cards.map((c) => ({ ...c, w: CARD_W, h: CARD_H })) : boxes.map((b) => ({ ...b, w: NODE_W }));
  const busy = new Set(drawn.is === "cards" ? drawn.g.cards.filter((c) => c.active > 0).map((c) => c.id) : boxes.filter((b) => b.item.state === "running").map((b) => b.id));
  const running = spots.filter((b) => busy.has(b.id));
  const linked = new Set(g.edges.flatMap((e) => [e.from, e.to]));
  const room = (): Room => ({ w: frame.current?.clientWidth ?? 0, h: frame.current?.clientHeight ?? 0, clear: steps });
  // opens on what runs now, at a size that reads; with nothing running, on the now line, every column across the page
  // where that still reads. A past run opens whole columns wide
  const centre = (rf: ReactFlowInstance): void => {
    // a link to a ticket: that ticket
    const at1 = steps ? spots.filter((b) => b.id === picked) : [];
    if (at1.length > 0) {
      showRunning(rf, at1, linked, room());
      return;
    }
    // the whole graph below its bar
    const columns = drawn.is === "timeline" ? [] : drawn.g.columns;
    const w = Math.max(0, ...columns.map((c) => c.x + c.w));
    const h = Math.max(0, ...columns.map((c) => c.h));
    const zoom = Math.min(1, room().w / (w + 2 * CARDS_PAD), (room().h - BAR_ROOM) / (h + CARDS_PAD));
    const whole = (): void => { void rf.setViewport({ x: (room().w - w * zoom) / 2, y: BAR_ROOM, zoom: Math.max(0.1, zoom) }); };
    if (drawn.is === "cards") {
      // the whole run where its names still read, else the maps at work, else the top left
      if (zoom >= READ_ZOOM) whole();
      else if (running.length > 0) showRunning(rf, running, linked, room());
      else void rf.setViewport({ x: CARDS_PAD, y: BAR_ROOM, zoom: READ_ZOOM });
      return;
    }
    if (frozen === undefined && running.length > 0) {
      showRunning(rf, running, linked, room());
      return;
    }
    if (drawn.is === "steps") {
      // nothing runs: what starts next; an ended run whole
      const first = new Set(drawn.g.boxes.filter((b) => b.place === 1).map((b) => b.id));
      const next = spots.filter((b) => first.has(b.id));
      if (frozen === undefined && next.length > 0) showRunning(rf, next, linked, room());
      else whole();
      return;
    }
    const at = focusOf(drawn.g);
    if (at === null) {
      void rf.fitView();
      return;
    }
    const span = spanOf(drawn.g);
    const across = room().w > 0 && span > 0 ? Math.min(1, Math.max(frozen === undefined ? 0.6 : 0.35, (room().w - 32) / span)) : 0.85;
    void rf.setCenter(span > 0 ? span / 2 : at.x, at.y, { zoom: across });
  };
  const up = opened === "" ? null : (g.frames.find((f) => f.map === opened)?.title.replace(/^Map: /, "") ?? "Jobs");
  const unread = steps ? routes.length - read : 0;
  return (
    <section aria-label="The run" className="flex flex-col gap-2">
      <h2 className={frozen === undefined ? "sr-only" : "flex items-center gap-2 text-sm font-semibold"}>
        <IconTopologyStar3 className="size-4 text-muted-foreground" aria-hidden />
        {title ?? "The run"}
        {/* the live run's counts are in its head, above; a past run has no head here */}
        {frozen !== undefined && <span className="text-xs font-normal text-muted-foreground" data-testid="run-counts">{g.line}</span>}
      </h2>
      {wide ? (
        <div data-testid="night-graph" className={cn("flex min-h-96 w-full flex-col overflow-hidden rounded-xl border bg-card", frozen === undefined ? "h-[calc(100dvh-20.5rem)] xl:h-[calc(100dvh-17.25rem)]" : "h-[calc(100dvh-17rem)]")}>
          <div ref={frame} className="min-h-0 flex-1">
          <ReactFlow
            {...wheel}
            key={steps ? `steps:${opened}:${shows?.show ?? ""}` : "timeline"}
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            onMoveStart={(ev) => { if (ev !== null) moved.current = true; }}
            onNodeMouseEnter={(_, n) => { setOver(n.id); }}
            onNodeMouseLeave={() => { setOver(""); }}
            onInit={(rf) => {
              // another layer is another drawing: nothing is pointed at in it yet, and its view is its own
              moved.current = false;
              setOver("");
              centre(rf);
            }}
            minZoom={0.1}
            maxZoom={1.5}
            nodesDraggable={false}
            nodesConnectable={false}
            nodesFocusable={false}
            edgesFocusable={false}
            elementsSelectable={false}
            colorMode={document.documentElement.classList.contains("dark") ? "dark" : "light"}
          >
            <Background gap={24} />
            <GraphBar
              up={up} shows={shows}
              unread={unread} linked={linked}
              running={frozen === undefined ? running : []} room={room} frames={g.frames} hide={hide} boxes={spots} chips={chips}
              folds={drawn.is === "timeline" && drawn.g.foldable.length > 0 ? <FoldChips maps={drawn.g.foldable} toggle={toggle} /> : null}
            />
            {drawn.is === "steps" && <StepNames steps={drawn.g.steps} />}
            {steps && <Recentre read={read} moved={moved} centre={centre} />}
            <Follow id={picked} />
            {people.length > 0 && <Hour h={60 * minuteH} />}
            <Controls showInteractive={false} />
            {/* the few maps at work are all in view: an overview of them says nothing new */}
            {shows?.show !== "work" && (
              <MiniMap
                pannable
                zoomable
                ariaLabel="Overview of the run"
                className="!bg-card"
                style={{ width: 150, height: 100 }}
                maskColor="color-mix(in oklab, var(--background) 70%, transparent)"
                nodeColor={(n) => (n.type === "box" || n.type === "fold" || n.type === "card" ? ((n.data as { tint?: string }).tint ?? (n.data as { hue?: string }).hue ?? "var(--muted-foreground)") : n.type === "head" ? "var(--muted)" : "transparent")}
                nodeStrokeWidth={0}
              />
            )}
          </ReactFlow>
          </div>
          {people.length > 0 && <Legend people={people} colourOf={colourOf} picked={chosen} pick={setWho} />}
        </div>
      ) : layered ? (
        // everything tapped is at least 40 px high, and the project chips' counts are not faded below what reads
        <div ref={lists} className="flex scroll-mt-20 flex-col gap-3 [&_button]:min-h-10 [&_button>.opacity-70]:opacity-100">
          {up === null ? <>{chips}{shows !== null && <ShowMaps pick={shows} className="h-auto self-start rounded-full" />}</> : (
            <div className="flex items-center gap-2">
              <button type="button" className="inline-flex shrink-0 items-center gap-1.5 rounded-full border bg-card px-4 text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" onClick={() => { setLink({ fm: "", t: "" }); }}>
                <IconArrowLeft className="size-4" aria-hidden />
                All maps
              </button>
              <span data-testid="open-map" className="min-w-0 text-sm font-semibold wrap-anywhere">{up}</span>
            </div>
          )}
          {unread > 0 && <p role="status" className="text-xs text-muted-foreground">{readingWords(unread)}</p>}
          {drawn.is === "cards" && <MapList g={drawn.g} colourOf={colourOf} />}
          {drawn.is === "steps" && <StepList g={drawn.g} longest={Math.max(1, ...items.map((i) => workOf(i, kept, minute).mins ?? 0))} colourOf={colourOf} openTag={openTag} />}
        </div>
      ) : (
        <>
          {chips}
          <Chips frames={g.frames} hide={hide} />
          <List frames={g.frames} />
        </>
      )}
    </section>
  );
}
