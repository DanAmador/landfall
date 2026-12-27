/** The queue in the order it starts, on Home's Queue tab: why each waits, with Run next and Remove. */
import { IconArrowBarToUp, IconX } from "@tabler/icons-react";
import type * as React from "react";
import type { Queue, QueueItem } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { hm, itemTitle, mapTitle, openBlockers } from "@/lib/board.ts";
import { say } from "@/lib/notice.ts";
import { keysOf, nowNext, queuedTickets, runNextWords, waitingOn } from "@/lib/now.ts";
import { waitWords } from "@/lib/night.ts";
import { RowTitle } from "./BundleTitle.tsx";
import { useBoard } from "./context.tsx";

export function QueuedList(): React.JSX.Element {
  const { state, ix, tickets, busy: writing, down, queueWrite } = useBoard();
  const n = nowNext(state.queue.items);
  const first = queuedTickets(state.queue.items)[0]?.key;
  const blockers = (k: string): string[] => openBlockers(k, ix.byKey);
  const titleOf = (i: QueueItem): string => itemTitle(i, ix.byKey.get(i.key));
  const name = (k: string): string => {
    const t = ix.byKey.get(k);
    if (t) return t.title;
    const inMap = tickets?.find((x) => x.map === k);
    return inMap ? mapTitle(inMap) : k;
  };
  // a run starts only on Start: with none live, a queued ticket waits for it (a close-off or hub job does not)
  const forStart = (i: QueueItem): boolean => state.queue.night === null && !i.night && !(i.kind === "job" && (i.close_off === true || i.hub === true));
  const why = (i: QueueItem): string =>
    i.waits !== undefined ? waitWords(i.waits, name) : forStart(i) ? "waits for Start" : state.queue.paused ? "the queue is paused" : "starts when an account is free";

  const runNext = (i: QueueItem): void => {
    void queueWrite("POST /api/queue/move", { key: i.key, to: 0, version: state.queue.version }, (a) => runNextWords(a.queue.items, i.key, blockers, name), { retry: true });
  };
  /** Back where Remove took it from. The hub adds a ticket last in its map (and a map it had left, last), so the
   * map and then the ticket are moved back; an account or model set on the row goes back on too. */
  const undo = async (i: QueueItem, before: Queue): Promise<void> => {
    let q: Queue | undefined;
    let left = "";
    const added = await queueWrite("POST /api/queue/add", { keys: [...keysOf(i)], ...(i.agent !== null ? { account: i.agent } : {}) }, (a) => {
      q = a.queue;
      left = a.left_out?.map((x) => x.reason).join("; ") ?? "";
      return "";
    }, { quiet: true });
    if (!added.ok || q === undefined) return;
    if (!queuedTickets(q.items).some((x) => x.key === i.key)) {
      say({ ok: false, words: left || "it could not be queued again" });
      return;
    }
    const map = i.key.slice(0, i.key.lastIndexOf("#"));
    const mapAt = before.maps?.indexOf(map) ?? -1;
    if (mapAt >= 0 && q.maps?.indexOf(map) !== mapAt) {
      const moved = await queueWrite("POST /api/queue/move_map", { map, to: mapAt, version: q.version }, (a) => {
        q = a.queue;
        return "";
      }, { quiet: true, retry: true });
      if (!moved.ok) return;
    }
    const at = queuedTickets(before.items).findIndex((x) => x.key === i.key);
    if (queuedTickets(q.items).findIndex((x) => x.key === i.key) !== at) {
      const moved = await queueWrite("POST /api/queue/move", { key: i.key, to: at, version: q.version }, (a) => {
        q = a.queue;
        return "";
      }, { quiet: true, retry: true });
      if (!moved.ok) return;
    }
    const now_ = q.items.find((x) => x.key === i.key);
    const model = i.model === "haiku" || i.model === "sonnet" || i.model === "opus" ? i.model : undefined;
    if (model !== undefined && now_?.model !== model) {
      const set = await queueWrite("POST /api/queue/item_agent", { key: i.key, model }, "", { quiet: true });
      if (!set.ok) return;
    }
    say({ ok: true, words: "Queued again in its place." });
  };
  const remove = (i: QueueItem): void => {
    if (i.kind === "job") {
      void queueWrite("POST /api/queue/remove_job", { key: i.key, version: state.queue.version }, "Job removed.", { retry: true });
      return;
    }
    const before = state.queue;
    const waiting = waitingOn(before.items, keysOf(i), blockers);
    const words = `Removed from the queue.${waiting === 0 ? "" : ` ${String(waiting)} queued ${waiting === 1 ? "ticket waits" : "tickets wait"} on it.`}`;
    void queueWrite("POST /api/queue/remove", { keys: [i.key] }, words, { action: { label: "Undo", run: () => void undo(i, before) } });
  };
  return (
    <section aria-label="Queued" className="flex flex-col gap-1">
      <h3 className="text-xs font-medium text-muted-foreground uppercase">{`Queued (${String(n.queued.length)})`}</h3>
      {n.queued.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing is queued.</p>
      ) : (
        <ol className="flex flex-col gap-1.5">
          {n.queued.map((i, at) => (
            <li key={i.key} data-key={i.key} className="group/row flex items-start gap-2 text-sm">
              <span className="w-5 shrink-0 text-right text-xs text-muted-foreground tabular-nums">{at + 1}</span>
              <span className="min-w-0 flex-1">
                <span className="flex items-start gap-1">
                  <RowTitle item={i} title={titleOf(i)} className="line-clamp-2 flex-1" />
                </span>
                <span className="block truncate text-xs text-muted-foreground" title={why(i)}>
                  {`${i.kind === "job" ? "job · " : ""}${why(i)}`}
                </span>
              </span>
              {/* shown to a pointer on the row and to the keyboard inside it; a touch screen has neither, so always */}
              <span className="flex shrink-0 opacity-0 group-focus-within/row:opacity-100 group-hover/row:opacity-100 pointer-coarse:opacity-100">
                {i.kind === "ticket" && at > 0 && i.key !== first && (
                  <Button variant="ghost" size="icon-sm" disabled={writing || down} aria-label={`Run next: ${titleOf(i)}`} title="Run next" onClick={() => { runNext(i); }}>
                    <IconArrowBarToUp aria-hidden />
                  </Button>
                )}
                <Button variant="ghost" size="icon-sm" disabled={writing || down} aria-label={`Remove from the queue: ${titleOf(i)}`} title="Remove from the queue" onClick={() => { remove(i); }}>
                  <IconX aria-hidden />
                </Button>
              </span>
            </li>
          ))}
        </ol>
      )}
      {n.closeOff !== null && (
        <p data-testid="close-off-next" className="text-xs text-muted-foreground">
          {n.closeOff.not_before != null ? `Morning note at ${hm(n.closeOff.not_before)}` : "Morning note next"}
        </p>
      )}
    </section>
  );
}
