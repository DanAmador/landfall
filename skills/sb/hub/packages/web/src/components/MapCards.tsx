/** The nodes of the run's graph from above (lib/mapCards.ts): a card per map, which a click opens, and the line over the maps that stand apart. */
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type * as React from "react";
import { setLink } from "@/lib/link.ts";
import { BAR_H, CARD_H, CARD_W, type MapBar, type MapCard } from "@/lib/mapCards.ts";
import { cn } from "@/lib/utils";
import { WhereCounts } from "./Places.tsx";

/** A ticket's bar: as tall as its minutes at the cards' one scale, in its account's colour; a low dashed one has not run. */
function Bar({ b, minute, colour, off }: { b: MapBar; minute: number; colour: string; off: boolean }): React.JSX.Element {
  const { mins, lost } = b.work;
  return (
    <span
      data-testid="card-bar"
      className={cn("min-w-0 flex-1 rounded-t-[2px]", mins === null && (lost ? "hatched" : "border border-dashed border-muted-foreground/70"), off ? "opacity-20" : b.state === "done" && "opacity-60")}
      style={mins === null ? { height: lost ? 4 : 7, "--who": colour } as React.CSSProperties : { height: Math.max(2, mins * minute), backgroundColor: colour }}
    />
  );
}

export interface CardData extends Record<string, unknown> {
  c: MapCard;
  /** How tall a minute is in the bars, the same on every card. */
  minute: number;
  colourOf: (who: string | null) => string;
  /** One agent's tickets: every other bar steps back. */
  lit: ReadonlySet<string> | null;
  dim: boolean;
  hue: string;
}
/** A map of the run: its name, its title on one line, how far it is, and a bar per ticket, as tall as its work, with a gap between two steps. A click opens it. */
export function CardFace({ c, minute, colourOf, lit, className }: Pick<CardData, "c" | "minute" | "colourOf" | "lit"> & { className?: string | false }): React.JSX.Element {
  const many = c.bars.flat().length > 40;
  return (
    <button
      type="button"
      data-testid="map-card"
      data-map={c.id}
      onClick={() => { setLink({ fm: c.id }); }}
      className={cn(
        "flex size-full flex-col rounded-xl border bg-card px-3 py-2.5 text-left shadow-sm transition-opacity hover:border-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none motion-reduce:transition-none",
        className,
      )}
    >
      <span className="flex w-full items-center gap-1.5">
        <span className="size-2.5 shrink-0 rounded-full" style={{ backgroundColor: c.hue }} aria-hidden />
        <span className="truncate text-base leading-5 font-semibold">{c.name}</span>
        <WhereCounts keys={c.bars.flat().map((b) => b.key)} />
      </span>
      <span className="w-full truncate text-sm leading-5 text-muted-foreground" title={c.title}>{c.title}</span>
      <span className="flex gap-2 text-sm leading-5 whitespace-nowrap tabular-nums">
        <span className="font-semibold">{`${String(c.done)} of ${String(c.total)} done`}</span>
        {c.active > 0 && <span className="font-semibold text-brand">{`${String(c.active)} active`}</span>}
      </span>
      <span className={cn("mt-auto flex w-full items-end", many ? "gap-1" : "gap-1.5")} style={{ height: BAR_H }} aria-hidden>
        {c.bars.map((step, n) => (
          <span key={n} className={cn("flex min-w-0 items-end", many ? "gap-px" : "gap-0.5")} style={{ flex: `${String(step.length)} 1 0`, maxWidth: step.length * 14 }}>
            {step.map((b) => <Bar key={b.key} b={b} minute={minute} colour={colourOf(b.work.who)} off={lit !== null && !lit.has(b.key)} />)}
          </span>
        ))}
      </span>
    </button>
  );
}
/** The card on the graph, with its arrows' ends. */
export function Card({ data }: NodeProps<Node<CardData>>): React.JSX.Element {
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="!pointer-events-none !opacity-0" />
      <CardFace c={data.c} minute={data.minute} colourOf={data.colourOf} lit={data.lit} className={data.dim && "opacity-25"} />
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="!pointer-events-none !opacity-0" />
    </>
  );
}

/** Where a card takes and gives its arrows, said outright: they draw at once, before any card is measured. */
export const CARD_HANDLES = [
  { type: "target" as const, position: Position.Top, x: CARD_W / 2, y: 0, width: 1, height: 1 },
  { type: "source" as const, position: Position.Bottom, x: CARD_W / 2, y: CARD_H, width: 1, height: 1 },
];

/** The line above the maps no arrow touches. */
export function Apart({ data }: NodeProps<Node<{ text: string }>>): React.JSX.Element {
  return <div className="flex size-full items-start text-sm font-medium text-muted-foreground">{data.text}</div>;
}
