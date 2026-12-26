/**
 * The time the run has left, one toolbar button (or what runs, when no end can be told), and its fold-out: every task
 * still to build, how long each should take and which ones decide the end. The accounts are the Models button's.
 */
import { IconActivity, IconClock } from "@tabler/icons-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { hm, itemTitle, tickErrorLine, timeLeft } from "@/lib/board.ts";
import { useNights } from "@/lib/hub.ts";
import { liveRecord } from "@/lib/night.ts";
import { countWords, nowNext } from "@/lib/now.ts";
import { runPlan } from "@/lib/plan.ts";
import { useBoard } from "./context.tsx";
import { endWords, longestOf, takesWords, TimeLeft } from "./TimeLeft.tsx";

export function Status(): React.JSX.Element {
  const { state, ix, tickets } = useBoard();
  const nights = useNights();
  const stopping = liveRecord(nights.data?.nights ?? [], state.queue.night)?.state === "stopping";
  const plan = runPlan(state, ix);
  // what waits for what comes with the ticket list: before it is read, every end would be wrong
  const known = state.queue.night !== null && tickets !== null && !stopping && plan.rows.some((r) => !r.running);
  const left = known ? timeLeft(plan.end - state.now) : null;
  const counts = countWords(nowNext(state.queue.items));
  const failing = tickErrorLine(state.queue.tick_error);
  const longest = tickets === null ? null : longestOf(plan, state.now);
  const label = left === null ? counts : `~${left} left`;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" data-testid="status-button" aria-label={`Time left: ${label}`} title="The tasks left, and how long each takes">
          {left === null ? <IconActivity aria-hidden /> : <IconClock aria-hidden />}
          <span className="hidden tabular-nums md:inline">{label}</span>
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" data-testid="status" aria-label="Time left" className="flex max-h-[min(80dvh,48rem)] w-[min(44rem,calc(100vw-1rem))] flex-col gap-4 overflow-y-auto p-4">
        <header className="flex flex-col gap-0.5">
          <h2 className="text-base font-semibold">{left === null ? (state.queue.night === null ? "No run is live" : "The run") : `About ${left} left, until ${hm(plan.end)}`}</h2>
          {longest !== null && (
            <p data-testid="time-longest" className="text-sm">
              {`Longest: ${itemTitle(longest.item, ix.byKey.get(longest.item.key))}, ${takesWords(longest, state.now)}`}
            </p>
          )}
          <p className="text-sm text-muted-foreground">{left === null ? counts : endWords(plan)}</p>
        </header>
        {failing !== null && (
          <div data-testid="tick-error-fold" className="rounded-lg bg-destructive-soft px-3 py-2 text-sm text-destructive">
            <p className="font-medium">{failing.title}</p>
            <p>{failing.detail}</p>
          </div>
        )}
        {tickets === null ? <p className="text-sm text-muted-foreground">Reading the tickets.</p> : <TimeLeft plan={plan} />}
      </PopoverContent>
    </Popover>
  );
}
