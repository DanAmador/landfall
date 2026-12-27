/**
 * Settings' part that restarts the hub: it asks once, waits for a landing when asked to, and says how it went. What it
 * is doing lives in useRestart, above the popover, so closing Settings never ends a wait.
 */
import { IconRefresh } from "@tabler/icons-react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type * as React from "react";
import { RestartLanding, type State } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { get, post } from "@/lib/api.ts";
import { plural } from "@/lib/board.ts";
import { say } from "@/lib/notice.ts";
import { cn } from "@/lib/utils";
import { useBoard } from "./context.tsx";

/** Tickets or repo locks currently in a landing. */
export function activeLandings(state: State): string[] {
  const out: string[] = [];
  for (const [k, v] of Object.entries(state.locks)) {
    if (v.landing !== undefined) {
      if (!out.includes(v.landing.key)) out.push(v.landing.key);
    } else if (k.startsWith("land:") && !out.includes(k)) {
      out.push(k);
    }
  }
  for (const k of Object.keys(state.queue.checking ?? {})) {
    if (!out.includes(k)) out.push(k);
  }
  for (const i of state.queue.items) {
    if (i.state === "landing" && !out.includes(i.key)) out.push(i.key);
  }
  return out;
}

type RestartPhase = "idle" | "waiting" | "restarting" | "asked";

const sleep = (ms: number): Promise<void> => new Promise((r) => { setTimeout(r, ms); });

async function waitForHubReturn(
  beforeItems: number,
  beforeRunning: number,
  qc: QueryClient,
  alive: React.RefObject<boolean>,
  setPhase: (v: RestartPhase) => void,
): Promise<void> {
  // Give the old hub time to exit (150 ms) before polling for the restarted one.
  await sleep(350);
  const deadline = Date.now() + 35_000;
  while (alive.current && Date.now() < deadline) {
    try {
      const next = await get("GET /api/state");
      qc.setQueryData<State>(["state"], next);
      void qc.invalidateQueries({ queryKey: ["tickets"] });
      void qc.invalidateQueries({ queryKey: ["nights"] });
      const afterItems = next.queue.items.length;
      const afterRunning = next.queue.items.filter((i) => i.state === "running").length;
      say({
        ok: true,
        words: `Hub restarted: ${plural(afterItems, "queue item")}, ${String(afterRunning)} running (was ${String(beforeItems)} ${beforeItems === 1 ? "item" : "items"}, ${String(beforeRunning)} running).`,
      });
      setPhase("idle");
      return;
    } catch {
      await sleep(500);
    }
  }
  if (alive.current) {
    say({ ok: false, words: "The hub did not answer within 35 s; check its log." });
    setPhase("idle");
  }
}

/** The hub took the restart into its own safe restart (POST /api/restart answered `waits`): it waits for anything a
 * restart would cut, builds the page, restarts through the service and checks the new hub. The board watches for a
 * new hub process (its queue lock's holder changes), for up to three hours. */
async function waitForNewHub(
  holder: string | undefined,
  beforeItems: number,
  beforeRunning: number,
  qc: QueryClient,
  alive: React.RefObject<boolean>,
  setPhase: (v: RestartPhase) => void,
): Promise<void> {
  const deadline = Date.now() + 3 * 3600_000;
  while (alive.current && Date.now() < deadline) {
    await sleep(3000);
    try {
      const next = await get("GET /api/state");
      if (next.queue_lock?.holder === undefined || next.queue_lock.holder === holder) continue;
      qc.setQueryData<State>(["state"], next);
      void qc.invalidateQueries({ queryKey: ["tickets"] });
      void qc.invalidateQueries({ queryKey: ["nights"] });
      const afterRunning = next.queue.items.filter((i) => i.state === "running").length;
      say({
        ok: true,
        words: `Hub restarted: ${plural(next.queue.items.length, "queue item")}, ${String(afterRunning)} running (was ${String(beforeItems)} ${beforeItems === 1 ? "item" : "items"}, ${String(beforeRunning)} running).`,
      });
      setPhase("idle");
      return;
    } catch {
      // the hub is between processes: look again
    }
  }
  if (alive.current) {
    say({ ok: false, words: "The hub has not restarted in three hours; the Flow tab says what it waits for." });
    setPhase("idle");
  }
}

async function runRestart(
  force: boolean,
  snapItems: number,
  snapRunning: number,
  qc: QueryClient,
  alive: React.RefObject<boolean>,
  setServerLandings: (v: readonly string[] | null) => void,
  setAsking: (v: boolean) => void,
  setPhase: (v: RestartPhase) => void,
  holder?: string,
): Promise<void> {
  const out = await post("POST /api/restart", force ? { force: true } : {});
  if (!alive.current) return;
  if (out.ok && out.data.waits !== undefined) {
    const waits = out.data.waits;
    setServerLandings(null);
    setAsking(false);
    setPhase("asked");
    say({
      ok: true,
      words: waits === null
        ? "Restart asked: the page builds, then the hub restarts. Workers keep running."
        : `Restart asked: the hub restarts once ${waits} ends. Workers keep running.`,
    });
    void waitForNewHub(holder, out.data.items, out.data.running, qc, alive, setPhase);
    return;
  }
  if (out.ok) {
    setServerLandings(null);
    setAsking(false);
    setPhase("restarting");
    void waitForHubReturn(out.data.items, out.data.running, qc, alive, setPhase);
    return;
  }
  const landing = out.status === 409 ? RestartLanding.safeParse(out.data) : null;
  if (landing?.success === true) {
    setServerLandings(landing.data.landings);
    setAsking(true);
    setPhase("idle");
    return;
  }
  setAsking(false);
  setPhase("idle");
  say({ ok: false, words: out.error || `could not restart (had ${String(snapItems)} items, ${String(snapRunning)} running)` });
}

export interface Restart {
  readonly phase: RestartPhase;
  /** What it is doing, for the Settings button; null while nothing is going on. */
  readonly doing: string | null;
  /** The question is on screen. */
  readonly asking: boolean;
  readonly landings: readonly string[];
  readonly ask: (v: boolean) => void;
  readonly trigger: (force: boolean) => void;
  readonly wait: () => void;
  readonly cancel: () => void;
}

const DOING: Readonly<Record<RestartPhase, string | null>> = { idle: null, waiting: "Waiting…", restarting: "Restarting…", asked: "Restart asked" };

/** `show` opens or shuts Settings: shut once a restart starts, open again when a landing holds it. */
export function useRestart(show: (open: boolean) => void): Restart {
  const { state } = useBoard();
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const [phase, setPhase] = useState<RestartPhase>("idle");
  const [serverLandings, setServerLandings] = useState<readonly string[] | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const liveLandings = activeLandings(state);
  const itemCount = state.queue.items.length;
  const running = state.queue.items.filter((i) => i.state === "running").length;
  const holder = state.queue_lock?.holder;
  const trigger = (force: boolean): void => {
    void runRestart(force, itemCount, running, qc, alive, setServerLandings, (v) => { setAsking(v); show(v); }, setPhase, holder);
  };
  const ask = (v: boolean): void => {
    setAsking(v);
    if (!v) setServerLandings(null);
  };

  // When waiting for a landing to finish, start the restart as soon as the lock clears.
  useEffect(() => {
    if (phase === "waiting" && liveLandings.length === 0) {
      void runRestart(false, itemCount, running, qc, alive, setServerLandings, (v) => { setAsking(v); show(v); }, setPhase, holder);
    }
  }, [phase, liveLandings.length, itemCount, running, qc, holder, show]);

  return {
    phase,
    doing: DOING[phase],
    asking,
    landings: serverLandings !== null && serverLandings.length > 0 ? serverLandings : liveLandings,
    ask,
    trigger,
    wait: () => { setPhase("waiting"); },
    cancel: () => { setPhase("idle"); ask(false); },
  };
}

export function RestartHub({ r }: { r: Restart }): React.JSX.Element {
  const { state, down } = useBoard();
  const running = state.queue.items.filter((i) => i.state === "running").length;
  const waitsFor = state.queue.hub_update?.waits ?? null;
  const held = r.landings.join(", ");
  const force = (label: string): React.JSX.Element => (
    <Button size="sm" variant="destructive" onClick={() => { r.trigger(true); }}>{label}</Button>
  );
  const cancel = <Button size="sm" variant="outline" onClick={r.cancel}>Cancel</Button>;
  return (
    <section aria-label="Hub" data-testid="restart" className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">Hub</h3>
        <Button
          size="sm"
          variant="outline"
          disabled={r.phase !== "idle" || down}
          aria-expanded={r.asking}
          title="Restart the hub"
          onClick={() => { r.ask(!r.asking); }}
        >
          <IconRefresh className={cn(r.phase === "restarting" && "animate-spin")} aria-hidden />
          {r.doing ?? "Restart"}
        </Button>
      </div>
      {r.phase === "asked" ? (
        <Step
          title="Restart asked"
          text={waitsFor === null ? "The hub builds its page, then restarts. Workers keep running." : `It waits for ${waitsFor} to end, so nothing is cut. Workers keep running.`}
        >
          {force("Restart now")}
        </Step>
      ) : r.phase === "waiting" ? (
        <Step title="Waiting for landing" text={`A landing holds a repo lock (${held}). The hub will restart as soon as it finishes.`}>
          {cancel}
          {force("Restart anyway")}
        </Step>
      ) : r.phase === "idle" && r.asking ? (
        r.landings.length > 0 ? (
          <Step title="Landing in progress" text={`A landing holds a repo lock (${held}). Wait for it to finish, or confirm again to restart anyway.`}>
            {cancel}
            <Button size="sm" variant="brand" onClick={r.wait}>Wait and restart</Button>
            {force("Restart anyway")}
          </Step>
        ) : (
          <Step title="Restart the hub?" text={running === 1 ? "1 worker keeps running." : `${String(running)} workers keep running.`}>
            {cancel}
            <Button size="sm" variant="brand" onClick={() => { r.trigger(false); }}>Restart hub</Button>
          </Step>
        )
      ) : null}
    </section>
  );
}

/** One question or one wait: what it is, what happens to the workers, and its buttons. */
function Step({ title, text, children }: { title: string; text: string; children: React.ReactNode }): React.JSX.Element {
  return (
    <div role="group" aria-label={title} className="flex flex-col gap-3 rounded-md border bg-muted/50 p-2.5">
      <div className="flex flex-col gap-1">
        <p className="text-sm font-medium">{title}</p>
        <p className="text-xs break-words text-muted-foreground">{text}</p>
      </div>
      <div className="flex flex-wrap items-center justify-end gap-2">{children}</div>
    </div>
  );
}
