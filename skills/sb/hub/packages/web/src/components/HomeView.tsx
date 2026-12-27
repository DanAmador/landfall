/**
 * Home, the view a bare link opens: the live run to watch and to work on, in one place (it was Home and Run until
 * 2026-12-27). The run's head has its name, its counts and its controls, once. Then three tabs: Flow, the graph with its
 * agents beside it and the box for plain words under it; To do, the one list of what waits for you; Queue, the line to
 * come. What is in its checks or waits for a review drops down from the tabs' row.
 */
import { IconAlertTriangle, IconChecklist, IconChevronDown, IconHourglass, IconListCheck, IconListNumbers, IconTopologyStar3 } from "@tabler/icons-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { READONLY } from "@/lib/api.ts";
import { brokenBuilds, hubLines, type HubFields, type Waits } from "@/lib/board.ts";
import { RUN_TABS, setLink, useLink } from "@/lib/link.ts";
import { cn } from "@/lib/utils";
import { AskBox } from "./AskBox.tsx";
import { useBoard } from "./context.tsx";
import { FlowDesk } from "./FlowDesk.tsx";
import { InChecks } from "./InChecks.tsx";
import { inChecks } from "./NowRunning.tsx";
import { QueueTab } from "./QueueTab.tsx";
import { ReviewNow } from "./RunControls.tsx";
import { RunHead } from "./RunHead.tsx";
import { TodoList } from "./TodoList.tsx";

export function HomeView({ w, projects }: { w: Waits; projects: readonly [string, number][] }): React.JSX.Element {
  const { state, ix } = useBoard();
  const link = useLink();
  return (
    <div className="flex flex-col gap-4" data-testid="home">
      <h2 className="sr-only">Home</h2>
      {brokenBuilds(state.queue.builds, (k) => ix.byKey.get(k)?.title ?? k).map((line) => (
        <p key={line} role="alert" data-testid="build-broken" className="flex items-center gap-2 rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive">
          <IconAlertTriangle className="size-4 shrink-0" aria-hidden />
          {line}
        </p>
      ))}
      {hubLines(state.queue as HubFields, state.agents).map((l) => (
        <p key={l.text} role="status" data-testid="hub-update" className={cn("flex items-center gap-2", l.bad ? "rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive" : "text-xs text-muted-foreground")}>
          {l.bad ? <IconAlertTriangle className="size-4 shrink-0" aria-hidden /> : <IconHourglass className="size-4 shrink-0" aria-hidden />}
          {l.text}
        </p>
      ))}
      <RunHead />
      <Tabs
        // the queue map by map is the Queue tab too
        value={link.rt === "maps" ? "queue" : link.rt}
        onValueChange={(v) => {
          const rt = RUN_TABS.find((x) => x === v);
          if (rt) setLink({ rt });
        }}
        className="flex flex-col gap-4"
      >
        <div className="flex flex-wrap items-center gap-2">
          <TabsList aria-label="Run" className="max-w-full justify-start overflow-x-auto">
            <TabsTrigger value="flow" className="px-2 sm:px-3">
              <IconTopologyStar3 aria-hidden className="hidden size-4 sm:block" />
              Flow
            </TabsTrigger>
            <TabsTrigger value="todo" className="px-2 sm:px-3">
              <IconListCheck aria-hidden className="hidden size-4 sm:block" />
              To do
              {w.count > 0 && (
                <span className="min-w-5 rounded-full bg-destructive px-1.5 text-xs leading-5 font-medium text-white tabular-nums" aria-label={`${String(w.count)} waiting`}>
                  {w.count}
                </span>
              )}
            </TabsTrigger>
            <TabsTrigger value="queue" className="px-2 sm:px-3">
              <IconListNumbers aria-hidden className="hidden size-4 sm:block" />
              Queue
            </TabsTrigger>
          </TabsList>
          <Checks />
        </div>
        <TabsContent value="flow" className="flex flex-col gap-4 outline-none">
          <FlowDesk />
          {!READONLY && <AskBox />}
        </TabsContent>
        <TabsContent value="todo" className="outline-none">
          <TodoList w={w} projects={projects} />
        </TabsContent>
        <TabsContent value="queue" className="outline-none">
          <QueueTab byMap={link.rt === "maps"} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

/** What workers finished and nothing has closed yet, on every tab: the button is there only while something is in its checks or waits for a review. */
function Checks(): React.JSX.Element | null {
  const { state, scope } = useBoard();
  const landed = state.queue.night === null ? 0 : state.queue.items.filter((i) => i.kind === "ticket" && i.state === "landed").length;
  if (landed === 0 && inChecks(state, scope).length === 0) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" className="ml-auto">
          {landed > 0 ? <IconChecklist aria-hidden /> : <IconHourglass aria-hidden />}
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
