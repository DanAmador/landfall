/**
 * The tasks the run still has to build, on one clock from now to its end: how long each should take, when it starts
 * and what it waits for. The tasks that decide the end are in the accent colour.
 */
import { IconAlertTriangle } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { hm, itemTitle, plural, timeLeft } from "@/lib/board.ts";
import { setLink } from "@/lib/link.ts";
import { long } from "@/lib/now.ts";
import type { Plan, PlanRow } from "@/lib/plan.ts";
import { forReview, itemStatus } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";

/** A task, its place on the clock, its time; on a phone the clock goes under both. */
const GRID = "grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 sm:grid-cols-[minmax(0,1fr)_minmax(0,14rem)_6.5rem]";

/** Which tasks decide the end, in one sentence. */
export function endWords(plan: Plan): string {
  const n = plan.rows.filter((r) => r.decides).length;
  if (n === 0) return "";
  if (n === plan.rows.length) return n === 1 ? "One task is left." : "Every task here decides when it ends.";
  return n === 1 ? "The coloured task decides when it ends." : `The ${String(n)} coloured tasks decide when it ends: they run one after another.`;
}

/** The task with the most time still to go; null with fewer than two, where it says nothing. */
export const longestOf = (plan: Plan, now: number): PlanRow | null => {
  const left = (r: PlanRow): number => r.end - Math.max(r.start, now);
  return plan.rows.length < 2 ? null : plan.rows.reduce((a, r) => (left(r) > left(a) ? r : a));
};

/** How long a task has or takes: "~25 min left", "~45 min"; "running long" once it is over what the others took, "stuck" while it keeps starting over. */
export const takesWords = (r: PlanRow, now: number): string =>
  r.stuck ? "stuck" : r.over ? "running long" : r.running && r.end - now < 60 ? "almost done" : r.running ? `~${timeLeft(r.end - now)} left` : `~${timeLeft(r.takes)}`;

/** `onPick` runs when a task is opened: the list closes and leaves the page to its panel. */
export function TimeLeft({ plan, onPick }: { plan: Plan; onPick: () => void }): React.JSX.Element {
  const { state, ix } = useBoard();
  const { now } = state;
  const titles = new Map(state.queue.items.map((i) => [i.key, itemTitle(i, ix.byKey.get(i.key))]));
  const titleOf = (key: string): string => titles.get(key) ?? ix.byKey.get(key)?.title ?? key.replace(/#(\d+)$/, " ticket $1");
  const span = Math.max(1, plan.end - now);
  const reviews = state.queue.items.filter((i) => (i.state === "landed" && !forReview(i)) || i.state === "review").length;
  const guesses = plan.rows.filter((r) => r.basis === "guess").length;
  const when = (r: PlanRow): string => {
    if (r.stuck) return `keeps starting over · ${long(now - r.start)} so far`;
    if (r.running) return `${itemStatus(r.item).words} · ${long(now - r.start)} so far`;
    const at = r.start - now < 60 ? "starts next" : `starts ~${hm(r.start)}`;
    return r.after === null ? at : `${at}, after ${titleOf(r.after)}`;
  };
  if (plan.rows.length === 0 && plan.held.length === 0) {
    return <p className="text-sm text-muted-foreground">{reviews > 0 ? `Nothing left to build. ${plural(reviews, "task")} in review.` : "Nothing is running or queued."}</p>;
  }
  return (
    <div className="flex flex-col gap-4">
      {plan.rows.length > 0 && (
        <section aria-label="Tasks left" className="flex flex-col gap-1">
          <div aria-hidden data-testid="time-axis" className={cn(GRID, "hidden border-b pb-1 text-xs text-muted-foreground tabular-nums sm:grid")}>
            <span />
            <span className="flex justify-between">
              <span>now</span>
              <span>{hm(plan.end)}</span>
            </span>
            <span />
          </div>
          <ol data-testid="time-rows" className="flex flex-col divide-y">
            {plan.rows.map((r) => (
              <Row key={r.item.key} row={r} title={titleOf(r.item.key)} when={when(r)} left={(Math.max(r.start, now) - now) / span} width={(r.end - Math.max(r.start, now)) / span} now={now} onPick={onPick} />
            ))}
          </ol>
        </section>
      )}
      {plan.held.length > 0 && (
        <section aria-label="Cannot start yet" data-testid="time-held" className="flex flex-col gap-1 rounded-lg bg-warn-soft px-3 py-2">
          <h3 className="flex items-center gap-1.5 text-sm font-medium">
            <IconAlertTriangle className="size-4 shrink-0 text-warn" aria-hidden />
            {`${plural(plan.held.length, "task")} cannot start yet`}
          </h3>
          <ul className="flex flex-col gap-1.5">
            {plan.held.map((h) => (
              <li key={h.item.key} className="flex flex-col text-sm">
                <Title item={h.item} title={titleOf(h.item.key)} onPick={onPick} />
                <span className="text-xs text-muted-foreground">{`waits for ${titleOf(h.by)}, which nothing queued will finish`}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <p data-testid="time-basis" className="text-xs text-muted-foreground">
        {reviews > 0 && `${plural(reviews, "more task")} built and in review, not counted here. `}
        {guesses < plan.rows.length && "Times are the middle of what similar finished tasks took, so half run longer. "}
        {guesses > 0 && `${guesses === plan.rows.length ? "Each time" : plural(guesses, "time")} ${guesses === 1 || guesses === plan.rows.length ? "is" : "are"} a guess of 90 min: nothing similar has finished yet.`}
      </p>
    </div>
  );
}

function Title({ item, title, onPick }: { item: QueueItem; title: string; onPick: () => void }): React.JSX.Element {
  return (
    <button
      type="button"
      title={title}
      onClick={() => {
        onPick();
        setLink({ t: item.key });
      }}
      className="line-clamp-2 rounded-sm text-left text-sm font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
    >
      {title}
    </button>
  );
}

function Row({ row, title, when, left, width, now, onPick }: { row: PlanRow; title: string; when: string; left: number; width: number; now: number; onPick: () => void }): React.JSX.Element {
  return (
    <li data-testid="time-row" data-key={row.item.key} data-decides={row.decides} className={cn(GRID, "grid py-2")}>
      <span className="flex min-w-0 flex-col items-start">
        <Title item={row.item} title={title} onPick={onPick} />
        <span className="max-w-full truncate text-xs text-muted-foreground" title={when}>
          {when}
        </span>
      </span>
      <span className="relative h-2.5 rounded-full bg-muted max-sm:order-last max-sm:col-span-2" aria-hidden>
        <span
          data-testid="time-bar"
          className={cn("absolute inset-y-0 min-w-1 rounded-full", row.decides ? "bg-brand" : "bg-muted-foreground/60")}
          style={{ left: `${String(Math.min(99, left * 100))}%`, width: `${String(Math.min(100 - left * 100, width * 100))}%` }}
        />
      </span>
      <span className={cn("text-right text-sm tabular-nums", row.over && "text-warn")}>
        {takesWords(row, now)}
        {row.decides && <span className="sr-only">, decides when the run ends</span>}
      </span>
    </li>
  );
}
