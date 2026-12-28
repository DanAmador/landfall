/**
 * How well the last three days of limits were used (ticket 205's figures): two dials, then every five-hour limit of each
 * account on one clock. Pointing at one, or tapping it, says what happened in it.
 */
import type { UsageWindow } from "@sb-hub/contract";
import * as React from "react";
import { Explain } from "@/components/ui/explain";
import { usageOf3Days, type Slot, type Usage } from "@/lib/usage.ts";
import { WINDOW } from "@/lib/pace.ts";
import { cn } from "@/lib/utils";
import { SectionTitle } from "./bits.tsx";
import { useBoard } from "./context.tsx";

const percent = (share: number): string => `${String(Math.round(share * 100))}%`;
const hours = (h: number): string => String(Math.round(h * 10) / 10);
const when = (at: number): string => new Date(at * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });

/** One window in words: its accessible name, and the line under the chart. */
export function windowWords(w: UsageWindow): string {
  const ran = w.queued_h > 0 ? `an agent worked ${hours(w.busy_h)} of the ${hours(w.queued_h)} hours with work to do` : "there was no work to do";
  return `${w.current ? "Now, since" : "From"} ${when(w.end - WINDOW)}: ${percent(w.used)} of the limit used; ${ran}.`;
}

export function UsageHistory(): React.JSX.Element | null {
  const { state } = useBoard();
  const use = state.windows === undefined ? null : usageOf3Days(state.windows, state.now, Object.keys(state.installed));
  if (use === null) return null;
  const title = use.count === 1 ? "Last day" : `Last ${String(use.count)} days`;
  return (
    <section aria-label={title} data-testid="usage-history" className="flex flex-col gap-3">
      <SectionTitle>{title}</SectionTitle>
      <div className="grid gap-x-8 gap-y-4 sm:grid-cols-[12rem_minmax(0,1fr)] sm:items-center">
        <div className="flex flex-col gap-3 max-sm:flex-row max-sm:flex-wrap">
          <Dial share={use.busy} name="Busy" words="of the time an agent worked">
            <p className="font-medium">How often an agent worked while there was work to do.</p>
            <p>{use.busy === null ? "There was no work to do." : `Each account is counted on its own: ${hours(use.busyHours)} of ${hours(use.workHours)} hours.`}</p>
            <p>In the rest an account stood still, often because the waiting tickets needed another one to land first.</p>
          </Dial>
          <Dial share={use.spent} name="Used" words="of each five-hour limit">
            <p className="font-medium">How full a five-hour limit was, on average, when it ended.</p>
            <p>What is left in it is lost: the next one starts at zero.</p>
            <p>A low number is not always bad. Spending every one in full would end the week&rsquo;s limit early.</p>
          </Dial>
        </div>
        <Chart use={use} />
      </div>
    </section>
  );
}

const R = 20;
const ROUND = 2 * Math.PI * R;

function Dial({ share, name, words, children }: { share: number | null; name: string; words: string; children: React.ReactNode }): React.JSX.Element {
  const shown = share === null ? "–" : percent(share);
  return (
    <Explain
      label="What this means"
      className="flex min-w-0 items-center gap-3 text-left max-sm:flex-1 max-sm:basis-36"
      trigger={
        <>
          <svg viewBox="0 0 48 48" className="size-14 shrink-0 -rotate-90" aria-hidden>
            <circle cx="24" cy="24" r={R} fill="none" strokeWidth="6" className="stroke-muted-foreground/20" />
            {share !== null && share > 0 && <circle cx="24" cy="24" r={R} fill="none" strokeWidth="6" strokeLinecap="round" strokeDasharray={`${String(ROUND * Math.min(1, share))} ${String(ROUND)}`} className="stroke-brand" />}
          </svg>
          <span className="flex min-w-0 flex-col">
            <span className="text-lg leading-tight font-semibold tabular-nums">{shown} <span className="text-sm font-medium">{name.toLowerCase()}</span></span>{" "}
            <span className="text-xs text-muted-foreground underline decoration-dotted underline-offset-2">{words}</span>
          </span>
        </>
      }
    >
      {children}
    </Explain>
  );
}

/** Every account's windows on one clock. One of them is picked: the newest, until another is pointed at. */
function Chart({ use }: { use: Usage }): React.JSX.Element {
  const [picked, setPicked] = React.useState<string | null>(null);
  const idOf = (name: string, s: Slot): string => `${name} ${String(s.window.end)}`;
  const all = use.rows.flatMap((r) => r.slots.map((s) => ({ id: idOf(r.name, s), name: r.name, s })));
  const shown = all.find((x) => x.id === picked) ?? all.reduce((a, x) => (x.s.window.end >= a.s.window.end ? x : a));
  const step = (e: React.KeyboardEvent, by: number): void => {
    e.preventDefault();
    const next = all[all.findIndex((x) => x.id === shown.id) + by];
    if (next === undefined) return;
    setPicked(next.id);
    const buttons = [...(e.currentTarget.querySelectorAll<HTMLButtonElement>("button"))];
    buttons[all.indexOf(next)]?.focus();
  };
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <div
        role="group"
        aria-label="Five-hour limits, oldest first"
        className="flex flex-col gap-2"
        onKeyDown={(e) => {
          if (e.key === "ArrowRight") step(e, 1);
          if (e.key === "ArrowLeft") step(e, -1);
        }}
      >
        {use.rows.map((r) => (
          <div key={r.name} className="flex items-end gap-2">
            <span className="w-16 shrink-0 truncate text-xs" title={r.name}>{r.name}</span>
            <ul aria-label={`Windows of ${r.name}`} className="relative h-10 min-w-0 flex-1">
              {use.days.map((d) => <span key={d.at} aria-hidden className="absolute inset-y-0 w-px bg-border" style={{ left: `min(${String(100 * d.left)}%, 100% - 1px)` }} />)}
              {r.slots.map((s) => {
                const id = idOf(r.name, s);
                const on = id === shown.id;
                return (
                  <li key={id} className="absolute inset-y-0 pr-0.5" style={{ left: `${String(100 * s.left)}%`, width: `${String(100 * s.width)}%` }}>
                    <button
                      type="button"
                      tabIndex={on ? 0 : -1}
                      aria-label={windowWords(s.window)}
                      onClick={() => { setPicked(id); }}
                      onFocus={() => { setPicked(id); }}
                      onPointerEnter={() => { setPicked(id); }}
                      className={cn("flex size-full items-end overflow-hidden rounded-sm bg-muted-foreground/15 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", on && "ring-1 ring-foreground/60")}
                    >
                      {/* a window nothing was used in keeps a sliver, so it still shows as one */}
                      <span aria-hidden className={cn("w-full rounded-t-xs bg-brand", s.window.current && "opacity-60")} style={{ height: `${String(Math.max(4, Math.min(100, s.window.used * 100)))}%` }} />
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
        <div aria-hidden className="ml-18 relative h-4 text-xs text-muted-foreground">
          {use.days.map((d) => (
            // just after midnight the new day starts at the right edge: its name ends there, or it would run off the page
            <span key={d.at} className="absolute" style={d.left > 0.85 ? { right: 0 } : { left: `${String(100 * d.left)}%` }}>{new Date(d.at * 1000).toLocaleDateString([], { weekday: "short" })}</span>
          ))}
        </div>
      </div>
      <p data-testid="window-words" aria-live="polite" className="min-h-8 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">{shown.name}.</span> {windowWords(shown.s.window)}
      </p>
    </div>
  );
}
