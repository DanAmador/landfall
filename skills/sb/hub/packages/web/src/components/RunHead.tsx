/**
 * The head of the live run, above its graph: its name (click to rename), when it started and who started it, one
 * line of counts, the time it has left (a click opens the time per map and per task), Fresh run (ends this run now and opens a new one with what it has
 * not finished, so a long run's graph starts small again) and Stop run; each asks once. While the run stops it says so and names what still runs. With no
 * run live it says so, counts what waits for Start, offers Start (queueing never starts a run), and shows the last
 * run as one line with a link to it. A queue loop that keeps failing is a red line above either, and under it the one
 * line that says what holds the queue back.
 */
import { IconAlertTriangle, IconCheck, IconChevronRight, IconClock, IconPencil, IconPlayerPlay, IconPlayerStop, IconRefresh, IconX } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import type { Night } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { agentOf, hm, itemTitle, mapTitle, tickErrorLine, timeLeft } from "@/lib/board.ts";
import { useNights } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { nightWords } from "@/lib/history.ts";
import { nowNext } from "@/lib/now.ts";
import { freshAsk, liveItems, liveRecord, stateWords, stopAsk, stoppingWords } from "@/lib/night.ts";
import { mapEnds, runPlan } from "@/lib/plan.ts";
import { ENDED_KINDS, LIVE_KINDS, statusLine, tallyStatus } from "@/lib/status.ts";
import { HoldsLine } from "./AgentsView.tsx";
import { useBoard } from "./context.tsx";
import { endWords, longestOf, takesWords, TimeLeft } from "./TimeLeft.tsx";

const when = (sec: number): string => {
  const d = new Date(sec * 1000);
  const day = d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
  return `${day}, ${hm(sec)}`;
};

export function RunHead(): React.JSX.Element {
  return (
    <>
      <LoopError />
      <HoldsLine />
      <Head />
    </>
  );
}

/** The queue loop's error: nothing starts, ends or lands while it is there, run or no run. */
function LoopError(): React.JSX.Element | null {
  const failing = tickErrorLine(useBoard().state.queue.tick_error);
  return failing === null ? null : (
    <div role="alert" data-testid="tick-error" className="flex gap-2 rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive">
      <IconAlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0 break-words">
        <p className="font-medium">{failing.title}</p>
        <p>{failing.detail}</p>
      </div>
    </div>
  );
}

function Head(): React.JSX.Element | null {
  const { state } = useBoard();
  const nights = useNights();
  const id = state.queue.night;
  // a hub that knows no runs has no head
  if (id === undefined) return null;
  const list = nights.data?.nights ?? [];
  if (id === null) return <NoRun last={list.find((n) => n.state === "ended") ?? null} />;
  return <Live rec={liveRecord(list, id)} />;
}

function NoRun({ last }: { last: Night | null }): React.JSX.Element {
  const { state, ix, writes, down, busy } = useBoard();
  const waiting = state.queue.items.filter((i) => i.state === "queued" && !i.night && !(i.kind === "job" && (i.close_off === true || i.hub === true))).length;
  // what runs or waits outside any run, a hub job say, which the count above leaves out: it still runs. The waiting
  // morning close-off is not named: it is nearly always queued, and the Queue tab gives it its own line
  const n = nowNext(state.queue.items);
  const outside = [...n.running, ...n.checks, ...n.queued.filter((i) => i.kind === "job" && (i.close_off === true || i.hub === true))];
  return (
    <section aria-label="The live run" data-testid="run-head" data-live="false" className="flex flex-col gap-1 rounded-xl border bg-card px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h2 className="min-w-0 flex-[1_1_12rem] text-sm font-semibold">No run is live</h2>
        <Button
          size="sm"
          data-testid="run-start"
          disabled={down || busy}
          onClick={() => { void writes.night("POST /api/night/start", {}, "Run started."); }}
        >
          <IconPlayerPlay aria-hidden />
          Start run
        </Button>
      </div>
      <p className="text-sm text-muted-foreground" data-testid="waits-start">
        {waiting === 0 ? "Queue a map or a ticket, then press Start." : `${String(waiting)} queued, waiting for Start. Nothing runs until you press it.`}
      </p>
      {outside.length > 0 && (
        <p data-testid="outside-run" className="text-sm">
          {`Also in the queue: ${outside.map((i) => itemTitle(i, ix.byKey.get(i.key))).join(", ")}.`}
        </p>
      )}
      {last !== null && (
        <p data-testid="last-run" className="flex flex-wrap items-baseline gap-x-2 text-sm">
          <span className="text-muted-foreground">Last run:</span>
          <button
            type="button"
            className="font-medium text-brand underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            onClick={() => { setLink({ view: "history", night: last.id }); }}
          >
            {last.name}
          </button>
          <span className="text-muted-foreground">{`${stateWords(last)} · ${nightWords(last.counts)}`}</span>
        </p>
      )}
    </section>
  );
}

function Live({ rec }: { rec: Night | null }): React.JSX.Element {
  const { state, ix, writes, down, busy, tickets } = useBoard();
  // the counts take the chats' tickets too; Stop asks only about what the hub itself runs
  const items = liveItems(state.queue, state);
  const hubItems = liveItems(state.queue);
  const counts = tallyStatus(items);
  const going = statusLine(counts, LIVE_KINDS);
  const ended = statusLine(counts, ENDED_KINDS);
  const [asking, setAsking] = useState(false);
  const [freshing, setFreshing] = useState(false);
  const [naming, setNaming] = useState<string | null>(null);
  const stopping = rec?.state === "stopping";
  const can = !down && !busy;
  const ask = stopAsk(hubItems);
  const fresh = freshAsk(hubItems);
  const by = rec?.by == null ? null : (agentOf(state, rec.by)?.title ?? rec.by);
  const titleOf = (i: (typeof items)[number]): string => itemTitle(i, ix.byKey.get(i.key) ?? (tickets ?? []).find((t) => `${t.map}#${String(t.num)}` === i.key));
  const rename = async (): Promise<void> => {
    const name = (naming ?? "").trim();
    setNaming(null);
    if (name === "" || name === rec?.name) return;
    await writes.night("POST /api/night/rename", { name }, "Renamed the run.");
  };
  return (
    <section aria-label="The live run" data-testid="run-head" data-live="true" data-stopping={stopping ? "true" : "false"} className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        {naming === null ? (
          <h2 className="min-w-0 basis-full text-base font-semibold sm:flex-[1_1_12rem]">
            <button
              type="button"
              title="Rename the run"
              aria-label={`Rename the run ${rec?.name ?? "This run"}`}
              disabled={rec === null || !can}
              className="group inline-flex max-w-full items-center gap-1.5 rounded-md text-left hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              onClick={() => { setNaming(rec?.name ?? ""); }}
            >
              <span className="truncate" data-testid="run-name">{rec?.name ?? "This run"}</span>
              <IconPencil className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
            </button>
          </h2>
        ) : (
          <form
            className="flex min-w-0 flex-[1_1_12rem] items-center gap-1"
            onSubmit={(e) => {
              e.preventDefault();
              void rename();
            }}
          >
            <Input aria-label="Run name" autoFocus value={naming} onChange={(e) => { setNaming(e.target.value); }} className="h-8 min-w-0 flex-1" />
            <Button type="submit" size="icon-sm" variant="ghost" aria-label="Save the name"><IconCheck aria-hidden /></Button>
            <Button type="button" size="icon-sm" variant="ghost" aria-label="Cancel renaming" onClick={() => { setNaming(null); }}><IconX aria-hidden /></Button>
          </form>
        )}
        {stopping ? (
          <Badge tone="warn">stopping</Badge>
        ) : (
          !asking && !freshing && (
            <>
              <Button variant="outline" size="sm" disabled={!can || rec === null} onClick={() => { setFreshing(true); }}>
                <IconRefresh aria-hidden />
                Fresh run
              </Button>
              <Button variant="outline" size="sm" disabled={!can || rec === null} onClick={() => { setAsking(true); }}>
                <IconPlayerStop aria-hidden />
                Stop run
              </Button>
            </>
          )
        )}
      </div>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
        {/* what happens now first; what ended, which only grows, stands back */}
        <p className="text-sm" data-testid="head-counts">
          <span className="font-medium">{going || (ended === "" ? "nothing queued yet" : "nothing at work or queued")}</span>
          {ended !== "" && <span className="text-muted-foreground">{` · ${ended}`}</span>}
        </p>
        {state.queue.paused && !stopping && <Badge tone="warn" data-testid="head-paused">paused: nothing new starts</Badge>}
        {rec !== null && (
          <p className="text-xs text-muted-foreground" data-testid="run-started">
            {`Started ${when(rec.started)}`}
            {by !== null && ` by ${by}`}
          </p>
        )}
      </div>
      {!stopping && <TimeToGo />}
      {stopping && <p role="status" data-testid="stopping" className="text-sm text-warn">{stoppingWords(hubItems, titleOf)}</p>}
      {freshing && !stopping && (
        <div role="group" aria-label="Start a fresh run?" className="flex flex-col gap-2 rounded-lg border bg-muted px-3 py-2 text-sm">
          <p data-testid="fresh-ask">{fresh.text}</p>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              disabled={!can}
              onClick={() => {
                setFreshing(false);
                void writes.night("POST /api/night/fresh", {}, `Fresh run started: ${String(fresh.carried)} carried over.`);
              }}
            >
              <IconRefresh aria-hidden />
              Start fresh run
            </Button>
            <Button size="sm" variant="ghost" onClick={() => { setFreshing(false); }}>Keep this run</Button>
          </div>
        </div>
      )}
      {asking && !stopping && (
        <div role="group" aria-label="Stop the run?" className="flex flex-col gap-2 rounded-lg border border-warn/40 bg-warn-soft px-3 py-2 text-sm">
          <p>{ask.text}</p>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="destructive"
              disabled={!can}
              onClick={() => {
                setAsking(false);
                void writes.night("POST /api/night/stop", { mode: "after" }, "Stopping: what runs now will finish.");
              }}
            >
              <IconPlayerStop aria-hidden />
              Stop after what runs
            </Button>
            <Button size="sm" variant="ghost" onClick={() => { setAsking(false); }}>Keep it running</Button>
          </div>
        </div>
      )}
    </section>
  );
}

/**
 * The time the run has left, one line; open, the time each map has left, then each task's. Nothing before the ticket list
 * is read (it says what waits for what, so every end would be wrong) or with nothing left to build or held.
 */
function TimeToGo(): React.JSX.Element | null {
  const { state, ix, tickets } = useBoard();
  if (tickets === null) return null;
  const plan = runPlan(state, ix);
  if (plan.rows.length === 0 && plan.held.length === 0) return null;
  // no end when all that is left runs longer than any task before it
  const known = plan.rows.some((r) => !r.over);
  const longest = longestOf(plan, state.now);
  const nameOf = (map: string): string => {
    const t = tickets.find((x) => x.map === map);
    return map === "" ? "Jobs" : t === undefined ? map : mapTitle(t);
  };
  return (
    <details data-testid="time-left" className="group/time">
      <summary className="inline-flex max-w-full cursor-pointer list-none items-center gap-1.5 rounded-md text-sm hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none [&::-webkit-details-marker]:hidden">
        <IconClock className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="font-medium tabular-nums">{known ? `About ${timeLeft(plan.end - state.now)} left, until ${hm(plan.end)}` : "No end time yet"}</span>
        <IconChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-open/time:rotate-90" aria-hidden />
      </summary>
      <div className="mt-2 flex max-w-4xl flex-col gap-4 rounded-xl border bg-card p-4">
        {!known && plan.rows.length > 0 && <p className="text-sm text-muted-foreground">What is left runs longer than any task like it before.</p>}
        {known && (
          <ul aria-label="Time left per map" className="flex flex-col gap-1 text-sm">
            {mapEnds(plan).map((m) => (
              <li key={m.map} data-testid="map-time" className="flex items-baseline justify-between gap-3">
                <span className="min-w-0 truncate font-medium" title={nameOf(m.map)}>{nameOf(m.map)}</span>
                <span className="shrink-0 tabular-nums">{`~${timeLeft(m.end - state.now)} left`}</span>
              </li>
            ))}
          </ul>
        )}
        {longest !== null && <p data-testid="time-longest" className="text-sm">{`Longest: ${itemTitle(longest.item, ix.byKey.get(longest.item.key))}, ${takesWords(longest, state.now)}`}</p>}
        <p className="text-sm text-muted-foreground empty:hidden">{known ? endWords(plan) : ""}</p>
        <TimeLeft plan={plan} />
      </div>
    </details>
  );
}
