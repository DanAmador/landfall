/**
 * Route to here: a goal ticket and only what it still needs, across maps, top to bottom, a coloured frame per map, and
 * one button that queues it all. A box opens the ticket panel.
 */
import { IconArrowLeft, IconTargetArrow } from "@tabler/icons-react";
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { plural } from "@/lib/board.ts";
import { useGoalRoute } from "@/lib/hub.ts";
import { setLink, useLink } from "@/lib/link.ts";
import { layoutRoute, queueButtonWords, queuedRouteWords, type RouteBox, type RouteFrame } from "@/lib/route.ts";
import { useWheelZoom } from "@/lib/wheel.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";
import { pickedClass } from "./graphPick.tsx";
import { StateGlyph, TONE } from "./MapView.tsx";

function Step({ data }: NodeProps<Node<{ b: RouteBox }>>): React.JSX.Element {
  const { b } = data;
  const n = b.node;
  const missing = n.status === "missing";
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <button
        type="button"
        disabled={missing}
        onClick={() => { setLink({ t: n.key }); }}
        data-testid="route-box"
        data-goal={b.goal || undefined}
        className={cn(
          "relative flex size-full flex-col justify-between rounded-lg border-2 px-2.5 py-1.5 text-left text-xs shadow-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none",
          missing ? "border-dashed border-border bg-background text-muted-foreground" : TONE[b.state],
          b.goal && "outline-3 outline-offset-2 outline-foreground",
        )}
      >
        <span className="line-clamp-2 leading-snug font-medium">{n.title}</span>
        <span className="flex items-center gap-1 text-[10px] leading-3">
          <StateGlyph s={b.state} />
          <span className={cn("truncate", b.state === "running" && "font-semibold")}>{n.num === null ? b.words : `${String(n.num)} · ${b.words}`}</span>
        </span>
        {b.goal && (
          <span className="absolute -top-3 right-2 inline-flex items-center gap-0.5 rounded-full bg-foreground px-1.5 py-0.5 text-[10px] leading-3 font-semibold text-background">
            <IconTargetArrow className="size-3" aria-hidden />
            Goal
          </span>
        )}
      </button>
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="!pointer-events-none !opacity-0" />
    </>
  );
}

function Frame({ data }: NodeProps<Node<{ f: RouteFrame }>>): React.JSX.Element {
  const { f } = data;
  return (
    <div data-testid="route-frame" data-map={f.map} className="size-full rounded-xl border-2" style={{ borderColor: f.hue, backgroundColor: `${f.hue}14` }}>
      {/* on its own ground: an arrow runs under the name, not through it */}
      <div className="mt-1 ml-2 flex w-fit max-w-[calc(100%-1rem)] items-center gap-1.5 rounded bg-card px-1.5 text-xs leading-5 font-semibold" title={f.map}>
        <span className="size-2.5 shrink-0 rounded-full" style={{ backgroundColor: f.hue }} aria-hidden />
        <span className="truncate">{f.title}</span>
      </div>
    </div>
  );
}

const nodeTypes = { step: Step, frame: Frame };

export function RouteView({ goal }: { goal: string }): React.JSX.Element {
  const q = useGoalRoute(goal);
  const { ix, state, down, busy, queueWrite } = useBoard();
  const link = useLink();
  const wheel = useWheelZoom();
  const route = q.data;
  const back = (
    <Button variant="ghost" size="sm" className="w-fit px-0 text-brand" onClick={() => { setLink({ goal: "" }); }}>
      <IconArrowLeft aria-hidden />
      Back
    </Button>
  );
  // a goal that was resolved meanwhile answers 404: the route drawn before is no longer it
  if (route === undefined || q.error?.message.endsWith("is not an open ticket") === true) {
    return (
      <div className="flex flex-col gap-2">
        {back}
        {q.isError ? (
          <p role="alert" className="text-sm text-muted-foreground">The route could not be read: {q.error.message}</p>
        ) : (
          <Skeleton className="h-64 w-full" aria-label="Loading the route" />
        )}
      </div>
    );
  }
  const layout = layoutRoute(route, ix.byKey, state.queue.maps ?? []);
  const titles = new Map(layout.boxes.map((b) => [b.id, b.node.title]));
  const title = titles.get(route.goal) ?? route.goal;
  const nodes: Node[] = [
    ...layout.frames.map((f): Node => ({
      id: `frame:${f.map}`, type: "frame", position: { x: f.x, y: f.y }, width: f.w, height: f.h, measured: { width: f.w, height: f.h }, data: { f }, draggable: false, connectable: false, focusable: false, selectable: false, style: { pointerEvents: "none" },
    })),
    ...layout.boxes.map((b): Node => ({
      id: b.id, type: "step", position: { x: b.x, y: b.y }, width: b.w, height: b.h, measured: { width: b.w, height: b.h }, data: { b }, className: pickedClass(link.t === b.id), draggable: false, connectable: false, focusable: false, style: { pointerEvents: "all" },
    })),
  ];
  const edges: Edge[] = layout.edges.map((e) => ({
    id: e.id, source: e.from, target: e.to, focusable: false, markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 }, style: { stroke: "var(--muted-foreground)", strokeWidth: 1.5 },
  }));
  const words = `${plural(layout.boxes.length, "ticket")} in ${plural(layout.frames.length, "map")}${route.cleared > 0 ? `; ${String(route.cleared)} already cleared` : ""}. The goal is at the bottom.`;
  return (
    <section aria-label={`Route to ${title}`} className="flex flex-col gap-2">
      {back}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="min-w-0 grow basis-60">
          <h2 className="text-sm font-semibold">Route to {title}</h2>
          <p className="text-xs text-muted-foreground">{words}</p>
        </div>
        {route.would_add > 0 && (
          <Button
            size="sm"
            disabled={down || busy}
            onClick={() => {
              void queueWrite("POST /api/queue/route", { key: route.goal }, (a) => queuedRouteWords(a, (k) => titles.get(k) ?? k));
            }}
          >
            {queueButtonWords(route.would_add)}
          </Button>
        )}
      </div>
      <div data-testid="route-graph" className="relative h-[calc(100dvh-21rem)] min-h-80 sm:h-[calc(100dvh-13rem)] w-full rounded-lg border bg-card">
        <ReactFlow
          {...wheel}
          key={route.goal}
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          fitView
          fitViewOptions={{ padding: 0.06, maxZoom: 1 }}
          minZoom={0.1}
          maxZoom={1.5}
          nodesDraggable={false}
          nodesConnectable={false}
          nodesFocusable={false}
          edgesFocusable={false}
          colorMode={document.documentElement.classList.contains("dark") ? "dark" : "light"}
        >
          <Background gap={24} />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
    </section>
  );
}
