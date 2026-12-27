/** Today on History: one day's clock with a block per run, from the hour the first began to now. A click opens the run. */
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { dayStart, hm, itemTitle } from "@/lib/board.ts";
import { useRuns } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { dayBlocks, nowNext } from "@/lib/now.ts";
import { ENDED_KINDS, noCounts, statusLine, type StatusTone } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";

const HOUR_PX = 44;
/** An hour mark in the reader's own clock: "10 AM" or "10". */
const hourWord = (sec: number): string => new Date(sec * 1000).toLocaleTimeString([], { hour: "numeric" });
const TONES: Readonly<Record<StatusTone, string>> = {
  ok: "border-ok bg-ok/15",
  bad: "border-destructive bg-destructive-soft",
  warn: "border-warn bg-warn-soft",
  muted: "border-muted-foreground bg-muted",
  brand: "border-brand bg-brand-soft",
};

/** Today on one clock: from the hour the first run began (or the last hour) to now, a block per run. */
export function Today(): React.JSX.Element {
  const { state, ix } = useBoard();
  const at = nowNext(state.queue.items);
  const running = [...at.running, ...at.checks];
  const titleOf = (i: QueueItem): string => itemTitle(i, ix.byKey.get(i.key));
  const from = dayStart(state.now);
  const runs = useRuns(from, 200);
  const { blocks, lanes } = dayBlocks(runs.data?.runs ?? [], running, titleOf, from, state.now);
  const counts = noCounts();
  for (const b of blocks) if (b.kind !== "unknown") counts[b.kind] += 1;
  const hourOf = (t: number): number => Math.floor((t - from) / 3600);
  const first = Math.min(hourOf(state.now) - 1, ...blocks.map((b) => hourOf(b.start)));
  const top = from + Math.max(0, first) * 3600;
  const hours = Math.max(1, Math.ceil((state.now - top) / 3600));
  const y = (t: number): number => ((t - top) / 3600) * HOUR_PX;
  return (
    <section aria-label="Today" className="flex flex-col gap-1">
      <h3 className="text-xs font-medium text-muted-foreground uppercase">
        Today
        <span className="ml-2 normal-case">{statusLine(counts, ENDED_KINDS) || "nothing ended yet"}</span>
      </h3>
      <div className="relative mt-3 ml-11 border-l" style={{ height: hours * HOUR_PX }} data-testid="today-clock">
        {Array.from({ length: hours + 1 }, (_, h) => (
          <div key={h} className="absolute inset-x-0 border-t border-dashed border-border/70" style={{ top: h * HOUR_PX }}>
            <span className="absolute -top-2 -left-11 w-9 text-right text-[10px] whitespace-nowrap text-muted-foreground tabular-nums">{hourWord(top + h * 3600)}</span>
          </div>
        ))}
        <div className="absolute inset-x-0 border-t border-brand" style={{ top: y(state.now) }} aria-hidden />
        {blocks.map((b) => (
          <button
            key={`${b.key}@${String(b.start)}`}
            type="button"
            data-outcome={b.kind}
            title={`${b.title}\n${hm(b.start)}–${b.kind === "running" ? "now" : hm(b.end)} · ${b.words}${b.account !== null ? ` · ${b.account}` : ""}`}
            aria-label={`${b.title}, ${b.words}, ${hm(b.start)} to ${b.kind === "running" ? "now" : hm(b.end)}`}
            onClick={() => {
              setLink(b.kind === "running" ? { t: b.key } : { view: "history", run: b.key, pic: "" });
            }}
            className={cn("absolute overflow-hidden rounded-sm border-l-2 px-1 text-left text-[10px] leading-tight text-foreground hover:ring-2 hover:ring-ring focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none", TONES[b.tone])}
            style={{ top: y(b.start), height: Math.max(4, y(b.end) - y(b.start)), left: `calc(${String((b.lane / lanes) * 100)}% + 2px)`, width: `calc(${String(100 / lanes)}% - 4px)` }}
          >
            {y(b.end) - y(b.start) >= 14 && <span className="line-clamp-2">{b.title}</span>}
          </button>
        ))}
      </div>
    </section>
  );
}
