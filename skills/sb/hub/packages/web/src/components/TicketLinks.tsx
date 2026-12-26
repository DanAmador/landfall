/**
 * The head of a ticket's panel: the minutes worked, large, how much of start to finish was not work, and the tickets
 * it needs and unblocks, across maps. A click on a row opens that ticket and moves the flow to it. The run is the one
 * the graph beside it draws: History's open run, else the live one.
 */
import type * as React from "react";
import type { MapTicket, QueueItem } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { itemMapKey, itemTitle, projOf } from "@/lib/board.ts";
import { useMapRoute, useMapRoutes, useNight } from "@/lib/hub.ts";
import { setLink, useLink } from "@/lib/link.ts";
import { chatItems, liveItems, withChats } from "@/lib/night.ts";
import { frozenInfo, infoOf, took } from "@/lib/nightGraph.ts";
import { collator, groupOf, nameOf } from "@/lib/nightGraphLayers.ts";
import { BADGE_TONE, type StatusTone } from "@/lib/status.ts";
import { workedMinutes } from "@/lib/work.ts";
import { useBoard } from "./context.tsx";

export interface RowBadge {
  words: string;
  tone: StatusTone;
}
interface Row {
  key: string;
  title: string;
  map: string;
  badge: RowBadge | null;
  minutes: number | null;
  /** Its queue item when it is in the run. */
  run: QueueItem | undefined;
}

const mapOf = (key: string): string => (key.includes("#") ? key.slice(0, key.lastIndexOf("#")) : "");

interface Props {
  itemKey: string;
  /** The ticket's last queue item, one cleared off the list too. */
  itemOf: (key: string) => QueueItem | null;
  /** The state as the panel's own badge says it. */
  badgeOf: (key: string, item: QueueItem | null, ticket: MapTicket | undefined, status: string | undefined) => RowBadge | null;
}

export function TicketLinks({ itemKey, itemOf, badgeOf }: Props): React.JSX.Element | null {
  const { state, ix, scope } = useBoard();
  const link = useLink();
  const openRun = link.view === "history" ? link.night : "";
  const past = useNight(openRun);
  const night = openRun === "" ? undefined : past.data?.night;
  // the run: what the flow draws, one item per key
  const items = night === undefined ? liveItems(state.queue, state) : withChats(night.items, chatItems(state, night.id));
  const run = new Map(items.map((i) => [i.key, i]));
  // the ticket as it stands now: the queue's item, else the run's own (a chat's ticket, or a run off the line)
  const now = (key: string): QueueItem | null => itemOf(key) ?? run.get(key) ?? null;
  const own = mapOf(itemKey);
  const ownRoute = useMapRoute(own).data;
  const mine = ownRoute === undefined ? undefined : ownRoute.tickets.find((t) => `${own}#${String(t.num)}` === itemKey);
  const blockerMaps = mine === undefined ? [] : mine.blocked_by.map((b) => b.map);
  // the run's maps (the flow reads the same), and those of a ticket outside them that this one needs or unblocks
  const maps = [...new Set([
    ...(night?.maps ?? state.queue.maps ?? []),
    ...[...run.values()].filter((i) => i.kind === "ticket").map(itemMapKey),
    ...blockerMaps,
    ...[...ix.byKey.values()].filter((t) => t.blocked_by.some((b) => (typeof b === "number" ? `${t.map}#${String(b)}` : b) === itemKey)).map((t) => t.map),
    own,
  ])].filter((m) => m !== "");
  const routes = useMapRoutes(maps).flatMap((r) => (r.data === undefined ? [] : [r.data]));

  const tickets = new Map<string, MapTicket>(routes.flatMap((m) => m.tickets.map((t): [string, MapTicket] => [`${m.map}#${String(t.num)}`, t])));
  const named = new Map(routes.flatMap((m) => m.tickets.flatMap((t) => t.blocked_by.map((b): [string, { title: string; status: string }] => [`${b.map}#${String(b.num)}`, b]))));
  // what a ticket came after, as the graph reads it: an ended run's tickets kept theirs when they started, a live one
  // tells it only while its map is not read
  const read = new Set(routes.map((m) => m.map));
  const kept = night?.state === "ended" ? items : items.filter((i) => i.kind === "ticket" && !read.has(itemMapKey(i)));
  const info = frozenInfo(kept, infoOf(routes, [...ix.byKey.values()]));
  const after = (key: string): readonly string[] => info.tickets.get(key)?.after ?? [];

  const row = (key: string): Row => {
    const ticket = tickets.get(key);
    const item = now(key);
    return {
      key,
      title: ticket?.title ?? info.tickets.get(key)?.title ?? (item !== null ? itemTitle(item, null) : (named.get(key)?.title ?? key)),
      map: mapOf(key),
      badge: badgeOf(key, item, ticket, named.get(key)?.status),
      minutes: workedMinutes(ticket, item, state.now),
      run: run.get(key),
    };
  };
  const rows = (keys: readonly string[]): Row[] => [...new Set(keys)].filter((k) => k !== itemKey).sort(collator.compare).map(row);
  const needs = rows(after(itemKey));
  const unblocks = rows([...new Set([...info.tickets.keys(), ...run.keys()])].filter((k) => after(k).includes(itemKey)));

  const open = ({ key, map, run: item }: Row): void => {
    const project = item !== undefined ? groupOf(item).replace(/^jobs:/, "") : map;
    setLink({
      t: key,
      ...(item !== undefined && scope.map === "" && { fm: groupOf(item) }),
      // the sidebar's pick goes along, else the flow would not hold the ticket
      ...(scope.project !== "" && map !== "" && scope.project !== projOf(project) && { project: projOf(project) }),
      ...(scope.map !== "" && map !== "" && scope.map !== map && { map }),
    });
  };

  const list = (name: string, its: readonly Row[]): React.JSX.Element | null =>
    its.length === 0 ? null : (
      <section className="flex flex-col gap-1.5" aria-label={name}>
        <h3 className="text-xs font-medium text-muted-foreground">{name}</h3>
        <ul className="flex flex-col gap-1">
          {its.map((r) => (
            <li key={r.key}>
              <button type="button" data-key={r.key} className="flex w-full flex-col gap-1 rounded-lg border bg-card px-2.5 py-2 text-left hover:bg-muted" onClick={() => { open(r); }}>
                <span className="line-clamp-2 text-sm leading-snug">{r.title}</span>
                <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                  {r.badge !== null && <Badge tone={BADGE_TONE[r.badge.tone]}>{r.badge.words}</Badge>}
                  {r.minutes !== null && <span className="tabular-nums">{took(r.minutes * 60)}</span>}
                  {r.map !== own && r.map !== "" && <span>{nameOf(r.map)}</span>}
                  {r.run === undefined && <span>not in this run</span>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </section>
    );

  // until History's run is read, nothing says which tickets are in it
  if (openRun !== "" && past.isPending) return null;
  return (
    <>
      <WorkTime ticket={tickets.get(itemKey)} item={now(itemKey)} timed={run.get(itemKey) ?? itemOf(itemKey)} now={state.now} />
      {list("Needs", needs)}
      {list("Unblocks", unblocks)}
    </>
  );
}

/** Whole minutes, as said, so the three numbers add up; under one says one. Outside the component: the React compiler
 * fails on this arithmetic inside it. */
const wholeMinutes = (m: number): number => Math.max(1, Math.round(m));

/** `item` counts the work to now; `timed` is the run's, whose start to end the line tells. */
function WorkTime({ ticket, item, timed, now }: { ticket: MapTicket | undefined; item: QueueItem | null; timed: QueueItem | null; now: number }): React.JSX.Element | null {
  const worked = workedMinutes(ticket, item, now);
  if (worked === null) return null;
  const work = wholeMinutes(worked);
  // start to end of the last try; a new try moves the start, so this can be shorter than the work
  const whole = timed?.started != null && timed.ended != null ? wholeMinutes((timed.ended - timed.started) / 60) : 0;
  return (
    <section className="flex flex-col gap-2" data-testid="work-time">
      <p className="flex items-baseline gap-2">
        <span className="text-3xl font-semibold tracking-tight tabular-nums">{took(work * 60)}</span>
        <span className="text-sm text-muted-foreground">of work</span>
      </p>
      {whole > work && (
        <>
          <div className="flex h-2 gap-0.5 overflow-hidden rounded-full" aria-hidden>
            <span className="bg-foreground" style={{ width: `${String((work / whole) * 100)}%` }} />
            <span className="flex-1 bg-muted-foreground/25" />
          </div>
          <p className="text-sm text-muted-foreground">{`${took(whole * 60)} from start to finish, so ${took((whole - work) * 60)} was checks, review and waiting.`}</p>
        </>
      )}
    </section>
  );
}
