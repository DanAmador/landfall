/**
 * Home's Overview tab, what a bare link opens: the whole run on one screen. A strip of stages with how many tickets
 * stand at each (a click lights that stage's tickets), then a track per map with a stop per ticket. Every stop opens its
 * ticket; the arrow beside a map lists its tickets by name. It reads the queue the page already polls.
 */
import { IconArrowRight, IconCheck, IconChevronRight, IconEye, IconFlag, IconHourglass, IconListCheck, IconLock, IconMessageQuestion, IconPlayerStop, IconRobot, IconStack2, IconX } from "@tabler/icons-react";
import { useMemo, useState } from "react";
import type * as React from "react";
import { dur, itemInScope, itemTitle, projOf } from "@/lib/board.ts";
import { setLink, useLink, writeLink } from "@/lib/link.ts";
import { runItems } from "@/lib/night.ts";
import { nameOf } from "@/lib/nightGraphLayers.ts";
import { overviewOf, STAGE_WORDS, STAGES, type Stage, type Stop, type Track } from "@/lib/overview.ts";
import type { StatusKind } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";
import { WhereTag } from "./Places.tsx";

type Icon = typeof IconCheck;

const STAGE_ICON: Readonly<Record<Stage, Icon>> = { queued: IconStack2, working: IconRobot, checks: IconListCheck, waiting: IconHourglass, done: IconFlag, stopped: IconPlayerStop };
const STAGE_TONE: Readonly<Record<Stage, string>> = {
  queued: "border-muted-foreground/60 text-muted-foreground",
  working: "border-brand bg-brand text-background",
  checks: "border-brand text-brand",
  waiting: "border-warn text-warn",
  done: "border-ok text-ok",
  stopped: "border-destructive text-destructive",
};
/** A stop's picture; a queued one is a small dashed ring with none. */
const STOP: Readonly<Record<Exclude<StatusKind, "next">, { icon: Icon; look: string }>> = {
  done: { icon: IconCheck, look: "border-ok bg-ok/15 text-ok" },
  landed: { icon: IconEye, look: "border-warn bg-warn-soft text-warn" },
  short: { icon: IconX, look: "border-destructive bg-destructive-soft text-destructive" },
  stopped: { icon: IconPlayerStop, look: "border-destructive/60 text-destructive" },
  running: { icon: IconRobot, look: "border-brand bg-brand text-background ring-4 ring-brand/25" },
  asks: { icon: IconMessageQuestion, look: "border-warn bg-warn-soft text-warn ring-4 ring-warn/25" },
  checking: { icon: IconListCheck, look: "border-brand text-brand" },
  waiting: { icon: IconHourglass, look: "border-warn text-warn" },
};
const RING = "focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none";

export function Overview(): React.JSX.Element {
  const { state, scope, ix } = useBoard();
  const [lit, setLit] = useState<Stage | null>(null);
  const o = useMemo(() => {
    // with no run live, what waits for Start is still worth seeing
    const items = state.queue.night === null ? state.queue.items.filter((i) => i.state === "queued" && itemInScope(scope, i)) : runItems(state, scope);
    return overviewOf(items, (i) => itemTitle(i, ix.byKey.get(i.key)));
  }, [state, scope, ix]);
  if (o.tracks.length === 0) {
    return <p className="rounded-xl border border-dashed px-4 py-10 text-center text-sm text-muted-foreground">Nothing has run or is queued here yet. Queue a ticket in the Queue tab and it shows up here.</p>;
  }
  return (
    <section aria-label="Overview" data-testid="overview" className="overflow-hidden rounded-xl border bg-card">
      <div role="group" aria-label="Tickets by stage" className="grid grid-cols-3 gap-y-4 border-b px-3 py-5 sm:grid-cols-6 sm:px-6">
        {STAGES.map((s, n) => <StageButton key={s} stage={s} n={o.counts[s]} arrow={n > 0 && s !== "stopped"} lit={lit === s} onLit={() => { setLit(lit === s ? null : s); }} />)}
      </div>
      <ul aria-label="Maps in the run" className="divide-y">
        {o.tracks.map((t) => <TrackRow key={t.map} t={t} lit={lit} now={state.now} project={scope.project === ""} />)}
      </ul>
    </section>
  );
}

function StageButton({ stage, n, arrow, lit, onLit }: { stage: Stage; n: number; arrow: boolean; lit: boolean; onLit: () => void }): React.JSX.Element {
  const Ic = STAGE_ICON[stage];
  return (
    <div className="relative flex justify-center">
      {arrow && <IconArrowRight className="absolute top-4 left-0 hidden size-5 -translate-x-1/2 text-muted-foreground/60 sm:block" aria-hidden />}
      <button
        type="button"
        data-testid={`stage-${stage}`}
        aria-pressed={lit}
        disabled={n === 0 && !lit}
        title={n === 0 ? undefined : lit ? "Show every ticket again" : `Light the ${STAGE_WORDS[stage].toLowerCase()} tickets`}
        onClick={onLit}
        className={cn("flex min-w-20 flex-col items-center gap-1 rounded-lg px-2 py-1 enabled:hover:bg-accent", RING, lit && "bg-accent")}
      >
        <span className={cn("flex size-12 items-center justify-center rounded-full border-2", n === 0 ? "border-border text-muted-foreground" : STAGE_TONE[stage])}>
          <Ic className="size-6" aria-hidden />
        </span>
        <span className="text-xl leading-6 font-semibold tabular-nums">{n}</span>
        <span className="text-xs text-muted-foreground">{STAGE_WORDS[stage]}</span>
      </button>
    </div>
  );
}

/** A link to a ticket: a plain click opens its panel over the page, any other click is the browser's own. */
function TicketLink({ to, children, ...rest }: { to: string } & Omit<React.ComponentProps<"a">, "href" | "onClick">): React.JSX.Element {
  const link = useLink();
  return (
    <a
      {...rest}
      href={writeLink({ ...link, t: to })}
      data-key={to}
      onClick={(ev) => {
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
        ev.preventDefault();
        setLink({ t: to });
      }}
    >
      {children}
    </a>
  );
}

function StopMark({ kind }: { kind: StatusKind }): React.JSX.Element {
  if (kind === "next") return <span className="size-3.5 rounded-full border-[1.5px] border-dashed border-muted-foreground" aria-hidden />;
  const { icon: Ic, look } = STOP[kind];
  return <span className={cn("flex size-7 items-center justify-center rounded-full border-[1.5px]", look)} aria-hidden><Ic className="size-4" /></span>;
}

function TrackRow({ t, lit, now, project }: { t: Track; lit: Stage | null; now: number; project: boolean }): React.JSX.Element {
  const [open, setOpen] = useState(false);
  const name = nameOf(t.map);
  const faded = (s: Stop): boolean => lit !== null && s.stage !== lit;
  return (
    <li data-testid="overview-map" data-map={t.map} className="flex flex-col gap-1 px-3 py-2 sm:px-6">
      <div className="flex flex-col gap-x-4 sm:flex-row sm:items-center">
        <button type="button" aria-expanded={open} title={open ? "Hide its tickets" : "List its tickets by name"} onClick={() => { setOpen(!open); }} className={cn("flex min-h-10 shrink-0 items-center gap-2 rounded-md text-left hover:bg-accent sm:w-56", RING)}>
          <IconChevronRight className={cn("size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} aria-hidden />
          <span className="flex min-w-0 flex-col">
            <span className={cn("truncate text-sm", t.working.length > 0 ? "font-semibold" : "font-medium")}>{name}</span>
            {project && <span className="truncate text-xs text-muted-foreground">{projOf(t.map)}</span>}
          </span>
        </button>
        <ol aria-label={`Tickets of ${name}`} className="flex min-w-0 flex-1 flex-wrap items-center">
          {t.stops.map((s, n) => (
            <li key={s.key} className={cn("flex items-center", n > 0 && "before:h-0.5 before:w-1.5 before:bg-border")}>
              <TicketLink to={s.key} aria-label={`${s.title}: ${s.words}`} title={`${s.title}: ${s.words}`} data-kind={s.kind} className={cn("flex items-center justify-center rounded-full transition-opacity hover:bg-accent max-sm:size-10", s.kind === "next" ? "size-7" : "size-9", RING, faded(s) && "opacity-20")}>
                <StopMark kind={s.kind} />
              </TicketLink>
            </li>
          ))}
        </ol>
        {t.heldBy !== "" && (
          <span data-testid="held-by" className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
            <IconLock className="size-3.5" aria-hidden />
            {`Waits for ${nameOf(t.heldBy)}`}
          </span>
        )}
      </div>
      {!open && t.working.map((s) => (
        <div key={s.key} className="flex items-baseline gap-3 pl-6 text-sm">
          <TicketLink to={s.key} className={cn("min-w-0 truncate rounded text-foreground hover:underline max-sm:py-3", RING, faded(s) && "opacity-20")}>{s.title}</TicketLink>
          <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{s.since === null ? s.words : dur(now - s.since)}</span>
          <WhereTag item={s.item} className="self-center" />
        </div>
      ))}
      {open && (
        <ul aria-label={`${name} by name`} className="flex flex-col pb-1 pl-6">
          {t.stops.map((s) => (
            <li key={s.key}>
              <TicketLink to={s.key} className={cn("flex min-h-10 items-center gap-3 rounded-md px-2 text-sm hover:bg-accent sm:min-h-9", RING, faded(s) && "opacity-20")}>
                <span className="flex size-7 shrink-0 items-center justify-center"><StopMark kind={s.kind} /></span>
                <span className="min-w-0 truncate">{s.title}</span>
                <span className="ml-auto flex shrink-0 items-center gap-2 text-xs text-muted-foreground"><WhereTag item={s.item} />{s.words}</span>
              </TicketLink>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
