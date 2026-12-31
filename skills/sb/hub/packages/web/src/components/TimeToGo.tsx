/**
 * The time the live run has left, a button beside Pause on every tab. It opens over the page, so nothing under it moves:
 * the time each map has left, then each task's. Not there with no run live, while the run stops, before the ticket list
 * is read (it says what waits for what, so every end would be wrong) or with nothing left to build or held.
 */
import { IconChevronDown, IconClock } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { hm, itemMapKey, itemTitle, mapTitle, timeLeft } from "@/lib/board.ts";
import { useNights } from "@/lib/hub.ts";
import { liveRecord } from "@/lib/night.ts";
import { mapEnds, runPlan } from "@/lib/plan.ts";
import { useBoard } from "./context.tsx";
import { endWords, longestOf, takesWords, TimeLeft } from "./TimeLeft.tsx";

export function TimeToGo(): React.JSX.Element | null {
  const { state, ix, tickets } = useBoard();
  const nights = useNights();
  const [open, setOpen] = useState(false);
  const night = state.queue.night;
  if (night == null || tickets === null || liveRecord(nights.data?.nights ?? [], night)?.state === "stopping") return null;
  const plan = runPlan(state, ix);
  if (plan.rows.length === 0 && plan.held.length === 0) return null;
  // no end when all that is left runs longer than any task before it
  const known = plan.rows.some((r) => !r.over);
  const left = timeLeft(plan.end - state.now);
  // a task that keeps starting over has no end, so what is left is the least it can be
  const stuck = plan.rows.filter((r) => r.stuck);
  const words = !known ? "No end time yet" : stuck.length > 0 ? `At least ${left} left` : `About ${left} left, until ${hm(plan.end)}`;
  const longest = longestOf(plan, state.now);
  const nameOf = (map: string): string => {
    const t = tickets.find((x) => x.map === map);
    return map === "" ? "Jobs" : t === undefined ? map : mapTitle(t);
  };
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" data-testid="time-left" aria-label={words} title={words} className="px-2 tabular-nums sm:px-3">
          <IconClock className="text-muted-foreground max-sm:hidden" aria-hidden />
          {/* the whole sentence where the bar has room for it */}
          <span className="hidden xl:inline">{words}</span>
          <span className="xl:hidden">{known ? (stuck.length > 0 ? `${left}+` : left) : "No end yet"}</span>
          <IconChevronDown className="text-muted-foreground max-sm:hidden" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        collisionPadding={8}
        aria-label="Time left"
        data-testid="time-panel"
        className="flex max-h-[min(var(--radix-popover-content-available-height),48rem)] w-[min(44rem,calc(100vw-1rem))] flex-col gap-4 overflow-y-auto p-4"
      >
        <p className="text-sm font-semibold tabular-nums xl:hidden">{words}</p>
        {!known && plan.rows.length > 0 && <p className="text-sm text-muted-foreground">{stuck.length > 0 ? "What is left keeps starting over." : "What is left runs longer than any task like it before."}</p>}
        {known && (
          <ul aria-label="Time left per map" className="flex flex-col gap-1 text-sm">
            {mapEnds(plan).map((m) => (
              <li key={m.map} data-testid="map-time" className="flex items-baseline justify-between gap-3">
                <span className="min-w-0 truncate font-medium" title={nameOf(m.map)}>{nameOf(m.map)}</span>
                <span className="shrink-0 tabular-nums">{`${stuck.some((r) => itemMapKey(r.item) === m.map) ? "at least " : "~"}${timeLeft(m.end - state.now)} left`}</span>
              </li>
            ))}
          </ul>
        )}
        {longest !== null && <p data-testid="time-longest" className="text-sm">{`Longest: ${itemTitle(longest.item, ix.byKey.get(longest.item.key))}, ${takesWords(longest, state.now)}`}</p>}
        <p className="text-sm text-muted-foreground empty:hidden">{known ? endWords(plan) : ""}</p>
        <TimeLeft plan={plan} onPick={() => { setOpen(false); }} />
      </PopoverContent>
    </Popover>
  );
}
