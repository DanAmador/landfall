/**
 * The Agents view: who can work and what still fits, a card per account with its two limits drawn as bars and a menu for
 * the model it runs for each size of work, how well the last three days were used, then how many agents each project runs
 * at once. A read-only page (the phone) shows the models as words.
 */
import { IconCopy, IconEyeOff, IconLock, IconRobot } from "@tabler/icons-react";
import { useState } from "react";
import type * as React from "react";
import type { AgentsModelsAnswer, DevicesAnswer, Installed, State } from "@sb-hub/contract";
import { Button } from "@/components/ui/button";
import { Explain } from "@/components/ui/explain";
import { READONLY } from "@/lib/api.ts";
import { itemTitle, poolOf } from "@/lib/board.ts";
import { holds, holdsLine } from "@/lib/holds.ts";
import { useAgentsModels } from "@/lib/hub.ts";
import { setLink } from "@/lib/link.ts";
import { poolWith, repoLines } from "@/lib/night.ts";
import { say } from "@/lib/notice.ts";
import { accountNow, agyLine, GATE_5H, GATE_7D, modelName, poolPace, poolStory, resetAt, shutWords, signedOutOf, signIn, type AccountPace, type AccountTone, type Tier } from "@/lib/pace.ts";
import { cn } from "@/lib/utils";
import { SectionTitle, Toggle } from "./bits.tsx";
import { useBoard } from "./context.tsx";
import { Devices, ProjectLine, type Change } from "./Devices.tsx";
import { UsageHistory } from "./UsageHistory.tsx";

const NUMBERS = [1, 2, 3, 4, 5, 6, 7, 8] as const;
/** What the hub runs at once on an account with no limit of its own (hub_usage.MAX_PER_AGENT). */
const OWN_MAX = 4;
const pct = (x: number): string => `${String(Math.round(100 * x))}%`;

/** What needs a look among the accounts, in a few words, for the dot on the Agents tab; null when nothing does. */
export function warning(state: State): string | null {
  const out = signedOutOf(state);
  if (out.length > 0) return `${out.join(", ")} signed out`;
  const inPool = poolPace(state).accounts.filter((a) => a.inPool);
  const full = inPool.filter((a) => (state.installed[a.name]?.limited_until ?? 0) > state.now || a.week?.stopped === true).map((a) => a.name);
  if (full.length > 0) return `${full.join(", ")} at ${full.length === 1 ? "its" : "their"} limit`;
  const soon = inPool.filter((a) => (a.week?.stopsAt ?? null) !== null).map((a) => a.name);
  if (soon.length > 0) return `${soon.join(", ")} will use up the week early`;
  const low = inPool.filter((a) => a.five !== null && a.five.used >= 0.85).map((a) => a.name);
  return low.length > 0 ? `${low.join(", ")} almost at the five-hour limit` : null;
}

export function AgentsView(): React.JSX.Element {
  const { state, writes, queueWrite, down, busy } = useBoard();
  const pace = poolPace(state);
  const story = poolStory(state);
  const models = useAgentsModels().data?.accounts;
  const hidden = Object.entries(state.installed).filter(([, e]) => e.hidden === true).map(([n]) => n);
  return (
    <div data-testid="agents" className="flex flex-col gap-6">
      <HoldsLine />
      <section aria-label="Accounts" data-testid="usage" className="flex flex-col gap-3">
        <header>
          <h2 className="text-base font-semibold" data-testid="pool-title">{story.title}</h2>
          {story.room !== "" && <p data-testid="pool-room" className="text-sm text-muted-foreground">{story.room}</p>}
        </header>
        {pace.accounts.length === 0 ? (
          <p className="text-sm text-muted-foreground">No accounts found yet.</p>
        ) : (
          <>
            <Legend />
            <ul className="grid gap-3 lg:grid-cols-2 2xl:grid-cols-3">
              {pace.accounts.map((a) => {
                const e = state.installed[a.name];
                return e === undefined ? null : <Account key={a.name} a={a} e={e} models={models?.[a.name]} />;
              })}
            </ul>
          </>
        )}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {hidden.length > 0 && (
            <p data-testid="hidden-accounts" className="flex flex-wrap items-center gap-x-1 text-xs text-muted-foreground">
              Hidden:
              {hidden.map((n) => (
                <span key={n} className="inline-flex items-center gap-1">
                  {n}
                  <Button variant="ghost" size="xs" disabled={down || busy} aria-label={`Show ${n} again`} onClick={() => { void queueWrite("POST /api/queue/agent_hide", { name: n, hidden: false, version: state.queue.version }, `${n} is on the list again.`); }}>
                    Show
                  </Button>
                </span>
              ))}
            </p>
          )}
          <Button variant="ghost" size="xs" className="ml-auto" disabled={down || busy} onClick={() => { void writes.scan().then(say); }}>
            Look for new accounts
          </Button>
        </div>
      </section>
      <UsageHistory />
      <Devices projects={(data, off, change) => <AtOnce data={data} off={off} change={change} />} />
    </div>
  );
}

/** What holds the queue back, in one line; a ticket it names opens. It stands here and in the run's head. */
export function HoldsLine(): React.JSX.Element {
  const { state, ix } = useBoard();
  const items = state.queue.items;
  const titleOf = (key: string): string => {
    const i = items.find((x) => x.key === key);
    return i === undefined ? (ix.byKey.get(key)?.title ?? key) : itemTitle(i, ix.byKey.get(key));
  };
  return (
    <p data-testid="holds" className="text-sm font-medium break-words">
      {holdsLine(holds(items)).map((part, n) => (typeof part === "string" ? part : (
        <button key={`${part.key} ${String(n)}`} type="button" className="text-left text-brand underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" onClick={() => { setLink({ t: part.key }); }}>
          {titleOf(part.key)}
        </button>
      )))}
    </p>
  );
}

const HELD = "bg-[repeating-linear-gradient(135deg,var(--brand)_0_2px,transparent_2px_5px)] bg-brand/25";
const KEPT = "bg-[repeating-linear-gradient(135deg,var(--muted-foreground)_0_1px,transparent_1px_5px)] opacity-60";
const ROOM = "border border-brand/60";

function Legend(): React.JSX.Element {
  const key = (mark: string, words: string): React.JSX.Element => (
    <span className="inline-flex items-center gap-1.5"><span className={cn("h-3 w-3.5 rounded-xs", mark)} aria-hidden />{words}</span>
  );
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {key("bg-brand", "used")}
      {key(HELD, "running work will take")}
      {key(ROOM, "room for one ticket")}
      {key(KEPT, "kept back")}
      <Explain label="What the bars mean">
        <p><span className="font-medium">Five hours:</span> each account may use so much in five hours. Then it starts again at zero.</p>
        <p><span className="font-medium">Week:</span> a second limit over seven days. When it is full, the account stops until it resets.</p>
        <p><span className="font-medium">Kept back:</span> on Claude accounts the hub starts nothing past {pct(GATE_5H)} of five hours or {pct(GATE_7D)} of the week, so work that runs can finish.</p>
      </Explain>
    </div>
  );
}

// ---- one account ----

const TONES: Record<AccountTone, string> = { bad: "text-destructive", warn: "text-warn", run: "text-brand", ok: "text-ok", off: "text-muted-foreground" };
const KINDS: Record<Installed["kind"], string> = { claude: "Claude", agy: "Antigravity", codex: "Codex" };

function Account({ a, e, models }: { a: AccountPace; e: Installed; models: AccountModels | undefined }): React.JSX.Element {
  const { state, ix, queueWrite, down, busy } = useBoard();
  const can = !down && !busy;
  const pool = poolOf(state);
  const now = accountNow(a, e, state.now);
  const titles = state.queue.items.filter((i) => i.state === "running" && i.runner === a.name).map((i) => itemTitle(i, ix.byKey.get(i.key)));
  const flip = (): void => {
    const next = poolWith(pool, a.name, !a.inPool);
    if (next !== null) void queueWrite("POST /api/queue/agents", { names: next, version: state.queue.version }, a.inPool ? `${a.name} is out of the run's accounts.` : `${a.name} is in the run's accounts.`);
  };
  return (
    <li data-testid="account-line" data-account={a.name} className="flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-3 text-sm">
      <div className="flex items-start gap-2">
        {now.tone === "bad" ? <IconLock className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden /> : <IconRobot className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />}
        <div className="min-w-40 flex-1">
          <p className="flex flex-wrap items-baseline gap-x-2">
            <span className="truncate font-medium">{a.name}</span>
            <span className="text-xs text-muted-foreground">{KINDS[e.kind]}</span>
            {titles.length > 0 ? (
              <Explain
                label="Which tickets"
                trigger={<span data-testid="account-now" className={cn("text-xs font-medium underline decoration-dotted underline-offset-2", TONES[now.tone])}>{now.words}</span>}
              >
                <p className="font-medium">Running here now</p>
                <ul className="flex list-disc flex-col gap-1 pl-4">{titles.map((t, n) => <li key={`${t}${String(n)}`}>{t}</li>)}</ul>
              </Explain>
            ) : (
              <span data-testid="account-now" className={cn("text-xs", TONES[now.tone], now.tone !== "off" && "font-medium")}>{now.words}</span>
            )}
          </p>
        </div>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={`Hide ${a.name}`}
          title="Hide this account: the hub stops using it. Its folder stays."
          disabled={!can || a.running > 0 || (a.inPool && pool.length <= 1)}
          onClick={() => { void queueWrite("POST /api/queue/agent_hide", { name: a.name, hidden: true, version: state.queue.version }, `${a.name} is hidden; Show brings it back.`); }}
        >
          <IconEyeOff aria-hidden />
        </Button>
        <span className="flex h-8 items-center">
          <Toggle on={a.inPool} label={`${a.name} takes work in the run`} title={a.inPool ? "On: it takes work. Click to switch it off" : "Off: it takes no work. Click to switch it on"} disabled={!can || (a.inPool && pool.length <= 1)} onFlip={flip} />
        </span>
      </div>
      {e.login === "expired" ? <SignIn e={e} /> : <Use a={a} now={state.now} shut={shutWords(a, e, state.now)} metered={e.kind === "claude"} />}
      <SizeModels name={a.name} e={e} models={models} />
      <div className="mt-auto flex items-center gap-2 text-xs text-muted-foreground">
        Agents at once
        <Explain label={`Agents at once on ${a.name}`}>
          <p>The most agents this account runs side by side. Automatic stops at {OWN_MAX}.</p>
          <p>More agents use up the five hours sooner. They do not make one ticket faster.</p>
        </Explain>
        <span className="ml-auto">
          <Pick
            label={`The most agents at once on ${a.name}`}
            value={e.max ?? null}
            auto={`Auto, up to ${String(OWN_MAX)}`}
            disabled={!can}
            onPick={(n) => { void queueWrite("POST /api/queue/agent_max", { name: a.name, n, version: state.queue.version }, n === null ? `${a.name} is back on automatic.` : `${a.name} runs up to ${String(n)} at once.`); }}
          />
        </span>
      </div>
    </li>
  );
}

type AccountModels = AgentsModelsAnswer["accounts"][string];
const SIZES: readonly (readonly [Tier, string, string])[] = [["opus", "Smart", "hard tickets"], ["sonnet", "Fast", "most tickets"], ["haiku", "Small", "small tickets"]];

/** The model for each size of work: a menu where the hub knows the names, else the name alone and why there is no menu. */
function SizeModels({ name, e, models }: { name: string; e: Installed; models: AccountModels | undefined }): React.JSX.Element {
  return (
    <div role="group" aria-label={`Models of ${name}`} className="flex flex-col gap-1.5 text-xs">
      {SIZES.map(([tier, word, use]) => {
        const model = models?.sizes[tier].model ?? e.models?.[tier];
        return (
          <div key={tier} data-testid={`model-${tier}`} className="flex min-h-8 items-center gap-2">
            <span className="w-10 shrink-0 text-muted-foreground sm:w-28"><span className="font-medium text-foreground">{word}</span><span className="max-sm:sr-only">, {use}</span></span>
            {models !== undefined && models.offered.length > 0 && !READONLY
              ? <ModelMenu name={name} tier={tier} word={word} models={models} />
              : <span className="min-w-0 flex-1 font-medium break-words">{model === undefined ? "not known yet" : modelName(model)}</span>}
          </div>
        );
      })}
      {models?.why != null && <p data-testid="no-models" className="break-words text-muted-foreground">No menu: {models.why}.</p>}
    </div>
  );
}

/** Newest first, then every name the hub offers. A pick shows at once and goes back when the hub refuses it. */
function ModelMenu({ name, tier, word, models }: { name: string; tier: Tier; word: string; models: AccountModels }): React.JSX.Element {
  const { writes, down, busy } = useBoard();
  const { model, picked } = models.sizes[tier];
  const [asked, setAsked] = useState<string | null>(null);
  const pick = async (to: string): Promise<void> => {
    setAsked(to);
    say(await writes.model(name, tier, to === "" ? null : to, to === "" ? `${name} follows the newest ${word.toLowerCase()} model.` : `${name} runs ${modelName(to)} for ${word.toLowerCase()} work.`));
    setAsked(null);
  };
  // a pick the list no longer names is still what runs
  const names = picked && !models.offered.includes(model) ? [model, ...models.offered] : models.offered;
  return (
    <select
      aria-label={`${word} model of ${name}`}
      value={asked ?? (picked ? model : "")}
      disabled={down || busy || asked !== null}
      onChange={(ev) => { void pick(ev.currentTarget.value); }}
      className="h-8 min-w-0 flex-1 rounded-md border bg-background px-2 text-xs disabled:opacity-50"
    >
      <option value="">{picked ? "Newest" : `Newest: ${modelName(model)}`}</option>
      {names.map((n) => <option key={n} value={n}>{modelName(n)}</option>)}
    </select>
  );
}

/** How to sign in again: a signed-out account's old usage says nothing, so this stands in its place. */
function SignIn({ e }: { e: Installed }): React.JSX.Element {
  const { command, then } = signIn(e);
  return (
    <div data-testid="sign-in" className="flex flex-col gap-1 text-xs text-muted-foreground">
      <div className="flex items-center gap-1 rounded-md bg-muted py-1 pr-1 pl-2">
        <code className="min-w-0 flex-1 break-all text-foreground">{command}</code>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Copy the sign-in command"
          title="Copy"
          onClick={() => {
            void navigator.clipboard.writeText(command).then(() => { say({ ok: true, words: "Copied." }); }, () => { say({ ok: false, words: "Could not copy: select the command instead." }); });
          }}
        >
          <IconCopy aria-hidden />
        </Button>
      </div>
      <p>Run this in a terminal, {then}. It takes no work until then.</p>
    </div>
  );
}

const tickets = (n: number): string => (n === 1 ? "1 more ticket" : `${String(n)} more tickets`);

/** How many more tickets fit before the reset, in words. */
function fitsWords(fits: NonNullable<AccountPace["five"]>["fits"]): string {
  const n = "tickets" in fits ? fits.tickets : fits.sonnet;
  if (n === null) return "No ticket has finished here yet, so its room is not known.";
  if (n === 0) return "No room for another ticket before the reset.";
  return `Room for about ${tickets(n)}${"opus" in fits && fits.opus > 0 ? `, or ${String(fits.opus)} hard ${fits.opus === 1 ? "one" : "ones"}` : ""}.`;
}

/** The two limits as bars, then what they mean for the next ticket. `shut`: why it takes none now. `metered`: the hub
 * stops short of the limits of a Claude account; it runs the others until they say no. */
function Use({ a, now, shut, metered }: { a: AccountPace; now: number; shut: string | null; metered: boolean }): React.JSX.Element {
  const { five: f, week: w, tokens: t } = a;
  const fits = f === null ? 0 : (("tickets" in f.fits ? f.fits.tickets : f.fits.sonnet) ?? 0);
  const early = w !== null && !w.stopped && w.stopsAt !== null;
  return (
    <div className="flex flex-col gap-3">
      {(f !== null || t === null) && (
        <>
          <Bar
            label="5 hours"
            words={f === null ? "no reading" : `${pct(f.used)}${f.resets !== null ? ` · resets ${resetAt(f.resets, now)}` : ""}`}
            used={f?.used ?? null}
            held={f?.held ?? 0}
            room={shut === null && f !== null && f.each !== null ? { n: fits, each: f.each } : null}
            gate={metered ? GATE_5H : null}
            warn={(f?.used ?? 0) >= 0.85}
            today={null}
          >
            {f === null ? <p>The hub has no reading of this limit yet.</p> : (
              <>
                <p><span className="font-medium">{pct(f.used)} used</span>{f.resets !== null ? `. It starts again at zero ${resetAt(f.resets, now)}.` : ". The next five hours start with the next ticket."}</p>
                {f.held >= 0.005 && <p><span className="font-medium">About {pct(f.held)}</span> more for the work that runs now.</p>}
                {(shut !== null || t === null) && <p>{shut ?? fitsWords(f.fits)}</p>}
              </>
            )}
          </Bar>
          <Bar
            label="week"
            words={w === null ? "no reading" : `${pct(w.used)} · resets ${resetAt(w.resets, now)}`}
            used={w?.used ?? null}
            held={0}
            room={null}
            gate={metered ? GATE_7D : null}
            warn={early || (w?.used ?? 0) >= 0.85}
            today={w?.gone ?? null}
          >
            {w === null ? <p>The hub has no reading of this limit yet.</p> : (
              <>
                <p><span className="font-medium">{pct(w.used)} used, {pct(w.gone)} of the week gone.</span> The line marks today.</p>
                <p>{w.stopped ? `The week is used up. It starts again ${resetAt(w.resets, now)}.` : w.stopsAt !== null ? `Use is ahead of the week: it runs out ${resetAt(w.stopsAt, now)}, before the reset.` : "Use is behind the week, so the limit lasts until the reset."}</p>
              </>
            )}
          </Bar>
        </>
      )}
      <div className="flex flex-col gap-0.5 text-xs text-muted-foreground">
        {t !== null && <p data-testid="agy-tokens">{agyLine({ ...t, limitedUntil: null }).replace(f !== null ? " · no quota share, not paced" : "", "")}</p>}
        {t === null && f !== null && shut === null && <p data-testid="account-room">{fitsWords(f.fits)}</p>}
        {f?.old === true && <p className="text-warn">{`Last read ${resetAt(f.at, now)}, so this may be out of date.${shut === null && metered ? " Until a new reading, one agent at a time starts here." : ""}`}</p>}
        {early && <p className="text-warn">At this rate the week runs out {resetAt(w.stopsAt ?? 0, now)}, before it resets.</p>}
      </div>
    </div>
  );
}

/** One limit as a bar: used, what runs now, one box for each ticket that still fits, and the part the hub keeps back. */
function Bar({ label, words, used, held, room, gate, warn, today, children }: {
  label: string; words: string; used: number | null; held: number; room: { n: number; each: number } | null; gate: number | null; warn: boolean; today: number | null; children: React.ReactNode;
}): React.JSX.Element {
  const share = (x: number): number => 100 * Math.min(1, Math.max(0, x));
  const from = share((used ?? 0) + held);
  // each mark ends 2 px early, so two of them never touch
  const at = (left: number, width: number): React.CSSProperties => ({ left: `${String(left)}%`, width: `max(1px, calc(${String(width)}% - 2px))` });
  const name = label === "week" ? "Week" : "Five hours";
  const boxes = room === null || room.each < 0.03 ? 0 : room.n; // smaller than that they are lines, not boxes
  return (
    <div className="min-w-0" data-testid={`bar-${label}`}>
      <Explain
        label="What this means"
        className="block w-full text-left"
        trigger={
          <>
            <span className="flex items-baseline justify-between gap-2 text-xs">
              <span className="underline decoration-dotted underline-offset-2">{name}</span>{" "}
              <span className="text-muted-foreground tabular-nums">{words}</span>
            </span>
            <span className={cn("relative mt-1.5 block rounded-sm bg-muted-foreground/15", label === "week" ? "h-2.5" : "h-5")}>
              {gate !== null && <span className={cn("absolute inset-y-0 rounded-sm", KEPT)} style={{ left: `${String(share(gate))}%`, right: 0 }} />}
              {(used ?? 0) > 0 && <span className={cn("absolute inset-y-0 rounded-sm", warn ? "bg-warn" : "bg-brand")} style={at(0, share(used ?? 0))} />}
              {held > 0 && <span className={cn("absolute inset-y-0 rounded-sm", HELD)} style={at(share(used ?? 0), Math.min(share(held), 100 - share(used ?? 0)))} />}
              {room !== null && Array.from({ length: boxes }, (_, n) => <span key={n} data-testid="room" className={cn("absolute inset-y-0 rounded-xs", ROOM)} style={at(from + share(room.each) * n, share(room.each))} />)}
              {room !== null && boxes === 0 && room.n > 0 && <span className={cn("absolute inset-y-0 rounded-xs", ROOM)} style={at(from, share(room.each * room.n))} />}
              {today !== null && <span data-testid="today" className="absolute -inset-y-1 w-0.5 rounded-full bg-foreground" style={{ left: `${String(share(today))}%` }} />}
            </span>
          </>
        }
      >
        {children}
      </Explain>
      <span role="progressbar" aria-label={`${label} use`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(100 * (used ?? 0))} className="sr-only" />
    </div>
  );
}

// ---- how many run at once ----

/** Each project's limit: automatic (what files, ticket order and the accounts let run), or a number of yours. */
function AtOnce({ data, off, change }: { data: DevicesAnswer; off: boolean; change: Change }): React.JSX.Element {
  const { state, ix, queueWrite, down, busy } = useBoard();
  const repos = repoLines(state.queue, (i) => i.repo ?? ix.byKey.get(i.key)?.repo);
  const can = !down && !busy && !READONLY;
  const projects = [...data.projects, ...repos.filter((r) => !data.projects.some((p) => p.path === r.repo)).map((r) => ({ path: r.repo, name: r.name, device: null, why_not: null }))].sort((a, b) => a.name.localeCompare(b.name));
  return (
    <section aria-label="Projects" className="flex flex-col gap-2">
      <SectionTitle>
        <span className="inline-flex items-center gap-1">
          Projects
          <Explain label="How many agents run at once in a project">
            <p>One square is one place for an agent. A filled one is working now.</p>
            <p>Automatic opens a place for every ticket that does not need another one first and shares no files with it, as far as the accounts have room.</p>
            <p>The words under a project give each ticket's first reason to wait. The line that says what holds the queue follows it to the end of its chain.</p>
          </Explain>
        </span>
      </SectionTitle>
      {projects.length > 0 && (
        <ul className="flex flex-col divide-y rounded-xl border bg-card">
          {projects.map((p) => {
            const r = repos.find((line) => line.repo === p.path);
            const waiting = state.queue.items.filter((i) => i.state === "queued" && (i.repo ?? ix.byKey.get(i.key)?.repo) === p.path).length;
            return (
            <li key={p.path} data-testid="repo-line" data-repo={p.name} data-project={p.name} className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm">
              <div className="min-w-40 flex-1">
                <p className="break-words font-medium">{p.name}</p>
                <p data-testid="repo-words" className="text-xs text-muted-foreground">{r?.words ?? "0 running"} · {waiting} waiting</p>
              </div>
              {r !== undefined && Math.max(r.most, r.running) > 0 && (
                <span aria-hidden data-testid="repo-places" className="flex max-w-24 flex-wrap justify-end gap-1">
                  {Array.from({ length: Math.max(r.most, r.running) }, (_, n) => <span key={n} className={cn("size-2.5 rounded-xs", n < r.running ? "bg-brand" : "border border-muted-foreground/60")} />)}
                </span>
              )}
              <ProjectLine p={p} data={data} off={off || !can} change={change} />
              <Pick
                label={`Agents at once in ${p.name}`}
                value={state.queue.limits?.[p.path]}
                auto="Automatic"
                disabled={!can}
                onPick={(n) => { void queueWrite("POST /api/queue/parallel", { repo: p.path, n: n ?? "auto", version: state.queue.version }, n === null ? `${p.name} runs as many as it can.` : `${p.name} runs up to ${String(n)} at once.`); }}
              />
            </li>
          ); })}
        </ul>
      )}
      <div className="flex items-center gap-1 text-sm">
      <label className="flex items-center gap-2 px-1">
        <input
          type="checkbox"
          className="size-4 accent-[var(--brand)]"
          checked={state.queue.final_review === true}
          disabled={!can}
          onChange={(ev) => {
            const on = ev.currentTarget.checked;
            void queueWrite(
              "POST /api/queue/options",
              { stop_at: state.queue.stop_at ?? null, final_review: on, version: state.queue.version },
              on ? "A final review follows the last ticket." : "No final review.",
            );
          }}
        />
        Final review after the last ticket
      </label>
      <Explain label="What the final review is"><p>One more review of everything the run landed, once its last ticket is done.</p></Explain>
      </div>
    </section>
  );
}

/** Automatic (null), or a number from 1 to 8. */
function Pick({ label, value, auto, disabled, onPick }: { label: string; value: number | null | undefined; auto: string; disabled: boolean; onPick: (n: number | null) => void }): React.JSX.Element {
  return (
    <select
      aria-label={label}
      title={label}
      value={value === undefined ? "unread" : value ?? ""}
      disabled={disabled}
      onChange={(ev) => { onPick(ev.currentTarget.value === "" ? null : Number(ev.currentTarget.value)); }}
      className="h-8 shrink-0 rounded-md border bg-background px-2 text-xs disabled:opacity-50"
    >
      {value === undefined && <option value="unread" disabled>Not read yet</option>}
      <option value="">{auto}</option>
      {NUMBERS.map((n) => <option key={n} value={n}>{`Up to ${String(n)}`}</option>)}
    </select>
  );
}
