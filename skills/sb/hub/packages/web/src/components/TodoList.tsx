/**
 * Home's To do tab (tickets 334, 347): the one list of what waits for you, each thing once: work not landed, what fell
 * short by its outcome, questions, accounts in trouble; then, folded with their count, old branches the queue no longer
 * holds, the tickets that need a talk (ticket 247), those that need a decision, and what landed.
 */
import { IconAlertTriangle, IconChecks, IconLock } from "@tabler/icons-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { folder, isScoped, projOf, seenKey, tkey, type Waits } from "@/lib/board.ts";
import { byOutcome, homeOf } from "@/lib/home.ts";
import { say } from "@/lib/notice.ts";
import { Empty, Fold, ProjectChips, SectionTitle, ToneIcon } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { DecideLine } from "./DecideLine.tsx";
import { groupBy, MarkSeen, RunList, RunSection } from "./EndedRuns.tsx";
import { NotLandedList, NotLandedSection } from "./NotLanded.tsx";
import { QuestionCard, TakeDefaults } from "./QuestionCard.tsx";
import { TalkLine } from "./TalkLine.tsx";

export function TodoList({ w, projects }: { w: Waits; projects: readonly [string, number][] }): React.JSX.Element {
  const { state, scope, writes, down } = useBoard();
  const h = homeOf(state, w, scope);
  const trouble = w.signedOut.length + w.badWidgets.length;
  const nothing = h.runs.length + h.notLanded.length + h.oldBranches.length + h.questions.length + h.decisions.length + w.talk.length + trouble === 0;
  return (
    <div data-testid="home-list" className="flex w-full max-w-4xl flex-col gap-4 sm:gap-3">
      <div className="flex flex-wrap items-center gap-2 empty:hidden">
        {/* a wide screen's sidebar is always open and picks the project */}
        <div className="min-w-0 flex-1 lg:hidden">
          <ProjectChips counts={projects} label="Projects with something waiting" />
        </div>
        {h.runs.length > 0 && (
          <Button
            variant="outline"
            size="xs"
            className="ml-auto"
            disabled={down}
            title="Moves every run listed here to History; nothing in the queue or the vault changes"
            onClick={() => { void writes.seen(h.runs.map(seenKey)).then(say); }}
          >
            <IconChecks aria-hidden />
            Mark all seen
          </Button>
        )}
      </div>
      {nothing && <Empty>{isScoped(scope) ? "Nothing waits for you in this project." : "Nothing waits for you."}</Empty>}
      <NotLandedSection rows={h.notLanded} old={h.oldBranches.length} failed={h.fellShort.filter((r) => r.item.kind === "ticket").length} />
      {byOutcome(h.fellShort).map((g) => (
        <RunSection key={g.id} id={g.id} title={g.title} rows={g.rows} />
      ))}
      {h.questions.length > 0 && (
        <section aria-labelledby="questions-title" className="flex flex-col gap-2">
          <SectionTitle aside={<TakeDefaults />}>
            <span id="questions-title">Questions</span>
          </SectionTitle>
          <div className="grid gap-3 md:grid-cols-2">
            {h.questions.map(([id, q]) => (
              <QuestionCard key={id} id={id} q={q} />
            ))}
          </div>
        </section>
      )}
      {trouble > 0 && <Trouble w={w} />}
      {h.oldBranches.length > 0 && (
        <Folded id="old-branches" title="Old branches" count={h.oldBranches.length}>
          <p className="pb-2 text-sm text-muted-foreground">Work left on a branch by tickets the queue no longer holds. Nothing waits for it; land one if you still want it.</p>
          <NotLandedList rows={h.oldBranches} held={false} />
        </Folded>
      )}
      {w.talk.length > 0 && (
        <Folded id="talk" title="Needs a talk" count={w.talk.length}>
          <p className="pb-2 text-sm text-muted-foreground">The queue leaves these out: each cannot run alone until its reasons are settled.</p>
          <ul aria-label="Tickets that need a talk" className="flex flex-col divide-y border-t">
            {w.talk.map((t) => (
              <TalkLine key={tkey(t)} t={t} />
            ))}
          </ul>
        </Folded>
      )}
      {h.decisions.length > 0 && (
        <Folded id="decide" title="Tickets that need a decision" count={h.decisions.length}>
          <p className="pb-2 text-sm text-muted-foreground">Design questions no worker can settle. They wait days, not minutes, so the count on the tab leaves them out.</p>
          <div className="flex flex-col divide-y border-t">
            {groupBy(h.decisions, (t) => projOf(t.map)).map(([p, ts]) => (
              <Fold key={p} className="py-1.5" summary={<><span className="font-medium">{p}</span><span className="text-muted-foreground tabular-nums">{String(ts.length)}</span></>}>
                <ul className="flex flex-col divide-y pb-2">
                  {ts.map((t) => (
                    <DecideLine key={tkey(t)} t={t} />
                  ))}
                </ul>
              </Fold>
            ))}
          </div>
        </Folded>
      )}
      {h.landed.length > 0 && (
        <Folded id="landed" title="Landed" count={h.landed.length} note={h.look > 0 ? `${String(h.look)} ${h.look === 1 ? "needs" : "need"} your look` : undefined}>
          <div className="flex justify-end pb-1">
            <MarkSeen runs={h.landed.flatMap((r) => [r.item, ...r.behind])} title="Landed" />
          </div>
          <RunList rows={h.landed} />
        </Folded>
      )}
    </div>
  );
}

/** A section that starts shut: its title and count are the line that opens it. */
function Folded({ id, title, count, note, children }: { id: string; title: string; count: number; note?: string | undefined; children: React.ReactNode }): React.JSX.Element {
  return (
    <section aria-labelledby={`${id}-title`} data-testid={`home-${id}`} className="rounded-xl border bg-card px-4 py-1">
      <Fold
        summary={
          <>
            <h2 id={`${id}-title`} className="text-sm font-semibold">{title}</h2>
            <span className="text-xs text-muted-foreground tabular-nums">{String(count)}</span>
            {note !== undefined && <span className="ml-auto text-xs font-medium text-warn">{note}</span>}
          </>
        }
      >
        {children}
      </Fold>
    </section>
  );
}

/** Accounts signed out and widgets that fail: nothing to press here, but work stops on them. */
function Trouble({ w }: { w: Waits }): React.JSX.Element {
  return (
    <section aria-labelledby="trouble-title" className="flex flex-col gap-2">
      <SectionTitle>
        <span id="trouble-title">Accounts and projects</span>
      </SectionTitle>
      <ul className="flex flex-col divide-y rounded-xl border bg-card">
        {w.signedOut.map((n) => (
          <li key={`out-${n}`} className="flex items-center gap-3 px-4 py-2.5 text-sm">
            <ToneIcon icon={IconLock} tone="bad" label="signed out" />
            <span><span className="font-medium">{n}</span> is signed out: sign in again; until then it runs nothing.</span>
          </li>
        ))}
        {w.badWidgets.map((b) => (
          <li key={`w-${b.project}-${b.panel}-${b.label}`} className="flex items-center gap-3 px-4 py-2.5 text-sm">
            <ToneIcon icon={IconAlertTriangle} tone="bad" label="failing" />
            <span className="shrink-0 font-medium">{`${folder(b.project)} · ${b.label}`}</span>
            <span className="truncate text-muted-foreground">{b.value.slice(0, 160)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
