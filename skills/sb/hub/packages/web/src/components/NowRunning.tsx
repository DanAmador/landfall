/**
 * The rows of tickets in their checks or second pass (who ran it, its state, its title, why it waits), and the joined
 * chats in charge of no map.
 */
import { IconHourglass, IconMessages } from "@tabler/icons-react";
import type * as React from "react";
import type { QueueItem, State } from "@sb-hub/contract";
import { Badge } from "@/components/ui/badge";
import { accountOf, dur, firstLine, itemInScope, itemTitle, type Scope } from "@/lib/board.ts";
import { liveState, nightBlocks, pairNight, type Pairing } from "@/lib/night.ts";
import { long } from "@/lib/now.ts";
import { helperCards, sessionCards, type SessionCard } from "@/lib/sessions.ts";
import { BADGE_TONE, forReview, itemStatus } from "@/lib/status.ts";
import { cn } from "@/lib/utils";
import { who } from "@/lib/who.ts";
import { BranchTag, WhoLabels } from "./bits.tsx";
import { RowTitle } from "./BundleTitle.tsx";
import { ChatLink } from "./AskBox.tsx";
import { useBoard } from "./context.tsx";
import { WhereTag } from "./Places.tsx";
import { HelperList, SessionButton } from "./QueueTab.tsx";
import { StuckFlag } from "./StuckFlag.tsx";

const CHECKING: readonly QueueItem["state"][] = ["checking", "landing", "landed", "review", "recheck"];

/** The tickets whose worker finished and that nothing has closed yet, in the given pick. */
export const inChecks = (state: State, scope: Scope): QueueItem[] => state.queue.items.filter((i) => CHECKING.includes(i.state) && !forReview(i) && itemInScope(scope, i));

/** How long it has been in its checks: from when it landed, else from when its worker started. */
function waitedFor(i: QueueItem, now: number): string {
  const since = i.landed_at ?? i.started;
  return since == null ? "" : long(now - since);
}

/**
 * The one row of a worker and of a ticket in its checks: the labels for its model, program and state, then the account
 * and the time; the title; what it does now.
 */
function TicketLine(props: {
  item: QueueItem;
  title: string;
  state: React.ReactNode;
  meta: readonly string[];
  action?: React.ReactNode;
  className?: string | false;
  children?: React.ReactNode;
}): React.JSX.Element {
  const { state } = useBoard();
  return (
    <li data-key={props.item.key} className={cn("flex flex-col gap-1 rounded-lg px-2 py-1.5 text-sm", props.className)}>
      <span className="flex flex-wrap items-center gap-1">
        <WhoLabels who={who(state.installed, props.item)} />
        {props.state}
        <WhereTag item={props.item} />
        <span data-testid="row-meta" className="ml-auto text-right text-xs text-muted-foreground tabular-nums">
          {props.meta.filter(Boolean).join(" · ")}
        </span>
      </span>
      <span className="flex items-start gap-1">
        <RowTitle item={props.item} title={props.title} className="line-clamp-2 flex-1" />
        {props.action}
      </span>
      <BranchTag branch={state.branches?.[props.item.key]} />
      {props.children}
    </li>
  );
}

export function CheckLine({ item }: { item: QueueItem }): React.JSX.Element {
  const { state, ix } = useBoard();
  const st = itemStatus(item);
  const why = firstLine(item.note);
  return (
    <TicketLine
      item={item}
      title={itemTitle(item, ix.byKey.get(item.key))}
      state={
        <Badge data-testid="row-state" tone={BADGE_TONE[st.tone]} className="whitespace-normal">
          <IconHourglass aria-hidden />
          {st.words}
        </Badge>
      }
      meta={[accountOf(item, state.queue.agent), waitedFor(item, state.now)]}
    >
      {why !== "" && (
        <span data-testid="row-doing" title={why} className="line-clamp-2 text-xs text-muted-foreground">
          {why}
        </span>
      )}
      <StuckFlag item={item} />
    </TicketLine>
  );
}

/** A chat heard from longer ago than this folds away under "Quiet for over an hour". */
const QUIET_CHAT = 3600;

/** Chats in charge of no map, each with its helpers folded under it; the quiet ones folded away. */
export function JoinedChats(): React.JSX.Element | null {
  const { state, ix, scope, agents } = useBoard();
  const night = nightBlocks(liveState(state), ix, scope, true);
  const pairing = pairNight(state, night, sessionCards(state, ix, agents), helperCards(state, ix, agents));
  if (pairing.chats.length === 0) return null;
  const awake = pairing.chats.filter((c) => c.chat.quiet < QUIET_CHAT);
  const quiet = pairing.chats.filter((c) => c.chat.quiet >= QUIET_CHAT);
  return (
    <section aria-label="Joined chats" data-testid="other-chats" className="flex flex-col gap-1">
      <h3 className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground uppercase">
        <IconMessages className="size-3.5" aria-hidden />
        {`Chats (${String(pairing.liveChats)} live)`}
      </h3>
      {awake.length > 0 && <ChatList list={awake} />}
      {quiet.length > 0 && (
        <details data-testid="quiet-chats">
          <summary className="cursor-pointer py-1 text-xs text-muted-foreground">{`Quiet for over an hour (${String(quiet.length)})`}</summary>
          <ChatList list={quiet} />
        </details>
      )}
    </section>
  );
}

/** Hand off on a chat's row: a new chat writes the handoff of this one. */
export function HandOff({ chat }: { chat: SessionCard }): React.JSX.Element | null {
  return <ChatLink label="Hand off" words={`handoff the chat “${chat.title}” (session ${chat.id})`} folder={chat.agent.project ?? ""} title="Moves its work to a new chat." />;
}

function ChatList({ list }: { list: Pairing["chats"] }): React.JSX.Element {
  const { state } = useBoard();
  return (
    <ul className="flex flex-col gap-1.5">
      {list.map(({ chat, helpers }) => (
        <li key={chat.id} className="text-sm">
          <SessionButton c={chat} label="Open the chat: " className="w-full flex-col items-start gap-0">
            <span className="max-w-full truncate font-medium">{chat.title}</span>
            <span className="max-w-full truncate text-xs text-muted-foreground">{`${chat.agent.joined?.role ?? "chat"} · ${chat.project !== "" ? `${chat.project} · ` : ""}${chat.agent.state ?? "working"}${chat.silent ? ` · silent ${dur(chat.quiet)}` : ""}`}</span>
          </SessionButton>
          <BranchTag branch={state.branches?.[chat.id]} />
          <div>
            <HandOff chat={chat} />
          </div>
          {helpers.length > 0 && (
            <details className="mt-0.5">
              <summary className="cursor-pointer text-xs text-muted-foreground">{`Helpers (${String(helpers.length)})`}</summary>
              <HelperList list={helpers} />
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}
