/**
 * What happens on which computer. `Places`, over the Overview and the Flow: a card per computer with the tickets it works
 * on now, what is done to each, and how its Unity stands. `WhereTag`: the computer one ticket is on, for the rows, the
 * graph's boxes and the ticket's panel. Neither shows while the hub knows this computer only.
 */
import { IconDeviceDesktop, IconDeviceLaptop } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { dur, itemTitle } from "@/lib/board.ts";
import { setLink } from "@/lib/link.ts";
import { lastLook, unityWords, whereOf, whereWords, type Place, type Where } from "@/lib/where.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";

export function WhereIcon({ at, className }: { at: Where; className?: string }): React.JSX.Element {
  const Ic = at === null ? IconDeviceDesktop : IconDeviceLaptop;
  return <Ic className={cn("size-3.5 shrink-0", at === null ? "text-muted-foreground" : "text-brand", className)} aria-hidden />;
}

export function WhereTag({ item, className }: { item: QueueItem; className?: string }): React.JSX.Element | null {
  const { state, places } = useBoard();
  const at = whereOf(state, item);
  if (at === undefined || places.length === 0) return null;
  return (
    <span data-testid="where" data-where={at ?? ""} title={`On ${at ?? "this Mac"} now`} className={cn("inline-flex max-w-full shrink-0 items-center gap-1 text-xs", at === null ? "text-muted-foreground" : "font-medium text-foreground", className)}>
      <WhereIcon at={at} />
      <span className="sr-only">On </span>
      <span className="truncate">{whereWords(at)}</span>
    </span>
  );
}

export function Places(): React.JSX.Element | null {
  const { places } = useBoard();
  if (places.length === 0) return null;
  return (
    <section aria-label="What runs where" data-testid="places" className="grid gap-px overflow-hidden rounded-xl border bg-border sm:grid-cols-2">
      {places.map((p) => <PlaceCard key={p.name ?? ""} p={p} />)}
    </section>
  );
}

function PlaceCard({ p }: { p: Place }): React.JSX.Element {
  const { state, ix, devices } = useBoard();
  const unity = unityWords(p);
  const look = p.away === "Not reachable" ? lastLook(devices, p.name) : "";
  return (
    <div data-testid="place" data-place={p.name ?? ""} className="flex min-w-0 flex-col gap-1 bg-card px-3 py-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-x-2">
        <WhereIcon at={p.name} className="size-4" />
        <h3 className="min-w-0 truncate font-semibold">{whereWords(p.name)}</h3>
        {p.away !== null && <span data-testid="place-away" className="text-xs font-medium text-warn">{[p.away, look].filter(Boolean).join(", ")}</span>}
        {unity !== "" && <span data-testid="place-unity" className="ml-auto text-xs text-muted-foreground">{unity}</span>}
      </div>
      {p.jobs.length === 0 && p.away === null && <p className="text-xs text-muted-foreground">No ticket here now</p>}
      {p.jobs.length > 0 && (
        <ul aria-label={`On ${whereWords(p.name)} now`}>
          {p.jobs.map((j) => (
            <li key={j.item.key}>
              <button
                type="button"
                data-key={j.item.key}
                onClick={() => { setLink({ t: j.item.key }); }}
                title={itemTitle(j.item, ix.byKey.get(j.item.key))}
                className="group flex w-full min-w-0 flex-col rounded-md py-0.5 text-left focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-sm:min-h-10"
              >
                <span className="w-full truncate group-hover:underline">{itemTitle(j.item, ix.byKey.get(j.item.key))}</span>
                <span className="text-xs text-muted-foreground tabular-nums">{[j.doing, j.since === null ? "" : dur(state.now - j.since)].filter(Boolean).join(" · ")}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** How many of a map's tickets each computer works on, for its card on the graph. */
export function WhereCounts({ keys }: { keys: readonly string[] }): React.JSX.Element | null {
  const { places } = useBoard();
  const mine = new Set(keys);
  const on = places.map((p) => ({ name: p.name, n: p.jobs.filter((j) => mine.has(j.item.key)).length })).filter((p) => p.n > 0);
  if (on.length === 0) return null;
  return (
    <span data-testid="card-where" className="ml-auto flex shrink-0 items-center gap-1.5 text-xs tabular-nums" title={on.map((p) => `${String(p.n)} on ${p.name ?? "this Mac"}`).join(", ")}>
      {on.map((p) => (
        <span key={p.name ?? ""} className="inline-flex items-center gap-0.5">
          <WhereIcon at={p.name} className="size-4" />
          <span className="sr-only">{`On ${whereWords(p.name)}: `}</span>
          {p.n}
        </span>
      ))}
    </span>
  );
}
