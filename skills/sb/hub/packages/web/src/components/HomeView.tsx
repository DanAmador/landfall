/**
 * Home, what a bare link opens: the live run to watch and to work on. The run's head has its name, its counts and its
 * controls, once; under it, for the Overview and the Flow, what each computer does now; then the tab picked in the top bar: Overview, every
 * ticket of the run on one screen; Flow, the graph with its agents beside it and the box for plain
 * words under it; To do, the one list of what waits for you; Queue, the line to come.
 */
import { IconAlertTriangle, IconHourglass } from "@tabler/icons-react";
import type * as React from "react";
import { READONLY } from "@/lib/api.ts";
import { brokenBuilds, hubLines, lockLines, type HubFields, type Waits } from "@/lib/board.ts";
import { tabOf, useLink } from "@/lib/link.ts";
import { cn } from "@/lib/utils";
import { AskBox } from "./AskBox.tsx";
import { useBoard } from "./context.tsx";
import { FlowDesk } from "./FlowDesk.tsx";
import { Overview } from "./Overview.tsx";
import { Places } from "./Places.tsx";
import { QueueTab } from "./QueueTab.tsx";
import { RunHead } from "./RunHead.tsx";
import { TodoList } from "./TodoList.tsx";

export function HomeView({ w, projects }: { w: Waits; projects: readonly [string, number][] }): React.JSX.Element {
  const { state, ix } = useBoard();
  const link = useLink();
  const tab = tabOf(link);
  return (
    <div className="flex flex-col gap-4" data-testid="home">
      {brokenBuilds(state.queue.builds, (k) => ix.byKey.get(k)?.title ?? k).map((line) => (
        <p key={line} role="alert" data-testid="build-broken" className="flex items-center gap-2 rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive">
          <IconAlertTriangle className="size-4 shrink-0" aria-hidden />
          {line}
        </p>
      ))}
      {[...hubLines(state.queue as HubFields, state.agents), ...lockLines(state)].map((l) => (
        <p key={l.text} role="status" data-testid="hub-update" className={cn("flex items-center gap-2", l.bad ? "rounded-xl bg-destructive-soft px-3 py-2 text-sm text-destructive" : "text-xs text-muted-foreground")}>
          {l.bad ? <IconAlertTriangle className="size-4 shrink-0" aria-hidden /> : <IconHourglass className="size-4 shrink-0" aria-hidden />}
          {l.text}
        </p>
      ))}
      <RunHead counts={tab !== "overview"} />
      {(tab === "overview" || tab === "flow") && <Places />}
      {tab === "overview" && (
        <>
          <Overview />
          {!READONLY && <AskBox />}
        </>
      )}
      {tab === "flow" && (
        <>
          <FlowDesk />
          {!READONLY && <AskBox />}
        </>
      )}
      {tab === "todo" && <TodoList w={w} projects={projects} />}
      {tab === "queue" && <QueueTab byMap={link.rt === "maps"} />}
    </div>
  );
}
