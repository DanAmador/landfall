/**
 * The tickets a worker finished that are in their checks or wait for their review, a group per map with its review button, and
 * the button in the run's head that drops them down.
 */
import { IconChecklist, IconChevronDown, IconHourglass } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { itemMapKey, mapTitle, plural } from "@/lib/board.ts";
import { forReview } from "@/lib/status.ts";
import { Fold, SectionTitle } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { CheckLine, inChecks } from "./NowRunning.tsx";
import { MapReview, ReviewNow } from "./RunControls.tsx";

/** More tickets than this and each map folds its own: the maps and their review buttons stay on one screen. */
const LONG = 8;

export function InChecks(): React.JSX.Element | null {
  const { state, scope, tickets } = useBoard();
  const between = inChecks(state, scope);
  if (between.length === 0) return null;
  const maps = new Map<string, QueueItem[]>();
  for (const i of between) maps.set(itemMapKey(i), [...(maps.get(itemMapKey(i)) ?? []), i]);
  const nameOf = (map: string, first: QueueItem | undefined): string => {
    const t = tickets?.find((x) => x.map === map);
    return t !== undefined ? mapTitle(t) : first?.kind === "ticket" && first.map_title ? first.map_title : map || "Jobs";
  };
  return (
    <section aria-labelledby="checks-title" data-testid="run-checks" className="flex flex-col gap-1">
      <SectionTitle>
        <span id="checks-title">Finished, in checks or review</span>
        <span className="ml-2 font-normal text-muted-foreground tabular-nums">{between.length}</span>
      </SectionTitle>
      <div className="flex flex-col gap-3">
        {[...maps].map(([map, its]) => {
          const name = nameOf(map, its[0]);
          return (
            <section key={map} aria-label={name} data-testid="map-frame" className="flex flex-col gap-2 rounded-xl border bg-card px-4 py-3">
              <h3 className="text-sm font-semibold">{name}</h3>
              {map !== "" && <MapReview map={map} />}
              <Fold defaultOpen={between.length <= LONG} summary={<span className="text-muted-foreground">{plural(its.length, "ticket")}</span>}>
                <ul aria-label={`In checks: ${name}`} className="-mx-2 flex flex-col">
                  {its.map((i) => <CheckLine key={i.key} item={i} />)}
                </ul>
              </Fold>
            </section>
          );
        })}
      </div>
    </section>
  );
}

/** What workers finished and nothing has closed yet: the button is there only while something is in its checks or waits for a review. */
export function InChecksButton(): React.JSX.Element | null {
  const { state, scope } = useBoard();
  const landed = state.queue.night === null ? 0 : state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed" && !forReview(i)).length;
  if (landed === 0 && inChecks(state, scope).length === 0) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        {/* on a phone it shares one row with the run's two buttons */}
        <Button variant="outline" size="sm" className="max-sm:px-2">
          {landed > 0 ? <IconChecklist className="max-sm:hidden" aria-hidden /> : <IconHourglass className="max-sm:hidden" aria-hidden />}
          {landed > 0 ? `${String(landed)} to review` : "In checks"}
          <IconChevronDown aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" aria-label="In checks or waiting for a review" className="flex max-h-[70dvh] w-[min(40rem,calc(100vw-2rem))] flex-col gap-4 overflow-y-auto">
        {landed > 0 && <ReviewNow />}
        <InChecks />
      </PopoverContent>
    </Popover>
  );
}
