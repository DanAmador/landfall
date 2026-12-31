/**
 * hub-board: `/sboard` opens the sb hub's night in a pane: what runs, what is queued, the questions waiting (answer
 * with one press) and the failed runs not looked at (Seen with one press). A pane is drawn by the app, the phone's
 * Mods sheet included, and never goes to the model. It is always on: it opens by itself in every session a person
 * has on a screen and is live: it looks every second whether the hub's saved state (state.json) changed and redraws from
 * that file, which costs the hub nothing, and asks the hub itself (127.0.0.1:8765) once a minute for the rest. On the desktop
 * a pointer on an icon or a ticket shows what it is. Closed by hand, it stays closed in that session
 * until `/sboard`. A headless run (a hub worker) opens nothing and reads nothing. `/sboard 10` lists the next 10 tickets (5 by default) with when each should start and its model;
 * `/sboard -10` lists the last 10 that landed instead. Each `/sboard` also sends the pictures and clips of up to 3
 * landed runs not sent yet, newest first, as file cards (they reach the phone too).
 */
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Ask, Board, Row } from '../types'
import { cardAt, drawFlow, flowAlt, flowOf, mapName, NO_TIMES } from './flow'
import type { Band, Times } from './flow'
import { mapEnds, runPlan, ticketIndex, timeLeft } from './plan.js'
import type { Plan } from './plan.js'

const HUB = 'http://127.0.0.1:8765'
const PANE = 'hub-board'
const EVERY_MS = 60_000
/** How often it looks whether the hub's state file changed. */
const LOOK_MS = 1000
/** Ticket titles change slowly and their list is large: read again every this many reads of the board. */
const LEARN_EVERY = 10

const EMPTY: Board = { at: 0, error: '', paused: false, flow: { counts: { queued: 0, work: 0, check: 0, wait: 0 }, tracks: [], eta: { line: '', more: [] } }, running: [], waiting: [], upcoming: [], history: [], recent: [], landed: 0, next: 0, done: 0, today: 0, short: 0, failed: [], questions: [] }
// Change the tag when Board's fields change: it declines what an earlier version stored.
const board = atom({ plugin: 'hub-board', key: 'board' } as const, EMPTY, { shape: 'board-8' })
// The person closed the pane by hand: it stays closed until /sboard.
const closed = atom({ plugin: 'hub-board', key: 'closed' } as const, false)
// The stopped runs are listed under the picture: off until asked for.
const stopped = atom({ plugin: 'hub-board', key: 'stopped' } as const, false)
// The landed runs whose pictures were sent this session (`<key>@<landed time>`), so each is sent once.
const sent = atom({ plugin: 'hub-board', key: 'sent' } as const, [] as string[], { shape: 'sent-2' })
/** Runs whose pictures one `/sboard` sends, and pictures per run. */
const SEND_RUNS = 3
const SEND_FILES = 6

type Item = {
  key: string
  /** In the state file: only a stub of it is there. */
  aged?: boolean
  kind?: string
  state: string
  title?: string | null
  note?: string | null
  model?: string | null
  started?: number | null
  ended?: number | null
  night?: string | null
  repo?: string | null
  verdict?: string | null
  run?: string | null
  spend?: { run_minutes?: number | null } | null
  waits?: { text?: string | null; with?: string | null } | null
}
/** What the queue does not carry for a ticket not started yet: its title, tier and repo, from /api/tickets. */
type Info = { title: string; tier: string; repo: string }
type TicketRow = { map: string; num: number; title?: string; tier?: string | null; repo?: string | null }
type Question = { q: string; options: string[]; default: string; deadline: number; answer: string | null }
type HubState = {
  now: number
  seen?: string[]
  /** In the hub's state file only. */
  nights?: { id: string; state?: string }[]
  questions?: Record<string, Question>
  queue: { paused?: boolean; night?: string | null; agents?: string[] | null; items: Item[]; cleared?: Item[] }
}

const firstLine = (s: string | null | undefined): string => (s ?? '').split('\n', 1)[0]?.trim() ?? ''
const titleOf = (i: Item, info?: Info): string => i.title?.trim() || info?.title || i.key
/** A clock time, HH:MM, in this machine's zone. */
export const hm = (secs: number): string => {
  const d = new Date(secs * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
/** The states that hold a worker, a check or the landing now; `recheck` is built and only waits for its turn. */
const AT_WORK: ReadonlySet<string> = new Set(['running', 'review', 'checking', 'landing'])

/** The hub page's plan of what is left, by its own code; null with no run, before the tickets are read or while it stops. */
function planOf(s: HubState, rows: readonly TicketRow[]): Plan | null {
  if (s.queue.night == null || rows.length === 0 || s.nights?.some(n => n.id === s.queue.night && n.state === 'stopping')) return null
  try {
    return runPlan({ installed: {}, ...s }, ticketIndex(rows, s))
  } catch {
    // a hub whose state has another shape: the board stands without times
    return null
  }
}

/** The plan in words: the run's time left, each map's, and when each ticket should start and land. */
export function timesOf(plan: Plan | null, now: number, nameFor: (map: string) => string): Times {
  if (plan === null || plan.rows.length + plan.held.length === 0) return NO_TIMES
  // no end when all that is left runs longer than any ticket before it
  const known = plan.rows.some(r => !r.over)
  // a ticket that keeps starting over has no end, so what is left is the least it can be
  const stuck = plan.rows.some(r => r.stuck)
  const ends = mapEnds(plan)
  const when = new Map(plan.rows.filter(r => !r.over).map(r => [r.item.key, r.running ? `Lands about ${hm(r.end)}` : `Starts about ${hm(r.start)}, lands about ${hm(r.end)}`]))
  return {
    eta: known
      ? { line: stuck ? `At least ${timeLeft(plan.end - now)} left: a ticket keeps starting over` : `About ${timeLeft(plan.end - now)} left, until ${hm(plan.end)}`, more: ends.slice(0, 6).map(m => `${m.map === '' ? 'Jobs' : nameFor(m.map)}: ${timeLeft(m.end - now)}`) }
      : { line: 'No end time yet', more: [stuck ? 'What is left keeps starting over' : 'What is left runs longer than any ticket like it before'] },
    when,
    left: known ? new Map(ends.map(m => [m.map, stuck ? `At least ${timeLeft(m.end - now)} left` : `About ${timeLeft(m.end - now)} left, until ${hm(m.end)}`])) : new Map(),
  }
}
const mins = (secs: number): string => (secs < 60 ? 'just now' : secs < 3600 ? `${Math.round(secs / 60)} min` : `${(secs / 3600).toFixed(1)} h`)

/** The hub's state cut down to what the pane shows, by the same rules as the hub page's Waits for you. */
/**
 * The last `n` tickets that landed, newest first: judged done (✓) or landed and waiting for the review (◐). A landed
 * run has no end time yet, so its start plus its run minutes stands in.
 */
export function landedRuns(s: HubState, info: ReadonlyMap<string, Info>, n: number): Row[] {
  const at = (i: Item): number => i.ended ?? (i.started ?? 0) + (i.spend?.run_minutes ?? 0) * 60
  return [...s.queue.items, ...(s.queue.cleared ?? [])]
    .filter(i => i.kind !== 'job' && (i.state === 'done' || i.state === 'landed'))
    .sort((a, b) => at(b) - at(a))
    .slice(0, n)
    .map(i => {
      const took = i.started != null ? `${String(Math.round((at(i) - i.started) / 60))}m` : ''
      const judged = i.verdict != null && i.verdict !== 'finished' ? ` ${i.verdict}` : ''
      const num = i.key.split('#')[1]
      return {
        key: i.key,
        title: titleOf(i, info.get(i.key)),
        detail: [i.state === 'done' ? '✓' : '◐', hm(at(i)), i.model ?? '', took].filter(Boolean).join(' ') + judged,
        seen: `${i.key}@${String(Math.round(at(i)))}`,
        at: at(i),
        ...(i.run && num ? { media: `${i.run}/${num}-media` } : {}),
      }
    })
}

const closedTicket = (i: Item): boolean => i.state === 'skipped' && (i.note ?? '').startsWith('no longer open')

export function summarize(s: HubState, info: ReadonlyMap<string, Info> = new Map(), n = 5, back = 0, rows: readonly TicketRow[] = []): Board {
  const items = s.queue.items
  const plan = planOf(s, rows)
  const times = timesOf(plan, s.now, mapName)
  const planned = new Map((plan?.rows ?? []).filter(r => !r.over).map(r => [r.item.key, r]))
  const ends = new Map([...planned].filter(([, r]) => r.running).map(([key, r]) => [key, r.end]))
  // the tickets that can start, soonest first
  const startAt = (i: Item): number => planned.get(i.key)?.start ?? Infinity
  const starts = items.filter(i => i.state === 'queued' && i.kind !== 'job' && !i.waits?.text).sort((a, b) => (startAt(a) === startAt(b) ? 0 : startAt(a) - startAt(b))).slice(0, n)
  const seen = new Set(s.seen ?? [])
  const titles = new Map(items.map(i => [i.key, titleOf(i, info.get(i.key))]))
  /** The hub's sentence with ticket titles in place of their keys, short enough for one or two lines. */
  const named = (text: string): string => {
    const out = text.replace(/[\w./-]+#\d+/g, key => { const t = titles.get(key) ?? info.get(key)?.title; return t ? `“${t}”` : key })
    return out.length > 140 ? `${out.slice(0, 139)}…` : out
  }
  const from = dayStart(s.now)
  // from the state itself: the hub's run list is too slow to ask on a timer
  const today = [...items, ...(s.queue.cleared ?? [])].filter(i => i.kind !== 'job' && (i.ended ?? 0) >= from)
  const doneBy = new Map<string, number>()
  for (const i of items) {
    const map = i.key.split('#')[0] ?? i.key
    if (i.state === 'done' && i.kind !== 'job' && (s.queue.night == null || i.night === s.queue.night)) doneBy.set(map, (doneBy.get(map) ?? 0) + 1)
  }
  const seenKey = (i: Item): string => `${i.key}@${String(i.ended ?? 0)}`
  const running: Row[] = items
    .filter(i => AT_WORK.has(i.state))
    .map(i => ({ key: i.key, title: titleOf(i, info.get(i.key)), detail: [i.state === 'running' ? '' : i.state, i.model ?? '', i.started ? mins(s.now - i.started) : '', ends.has(i.key) ? `ends ~${hm(ends.get(i.key) ?? s.now)}` : ''].filter(Boolean).join(' · ') }))
  // built, but not landed: the note says what it waits for (its Unity turn, the landing)
  const waiting: Row[] = items
    .filter(i => i.state === 'recheck')
    .map(i => ({ key: i.key, title: titleOf(i, info.get(i.key)), detail: named(firstLine(i.note).replace(/^could not land yet: /, '')) }))
  // those that can start come first, with a forecast; the rest of the n say what holds them
  const held = items.filter(i => i.state === 'queued' && i.kind !== 'job' && i.waits?.text).slice(0, Math.max(0, n - starts.length))
  const upcoming: Row[] = [
    ...starts.map(i => ({ key: i.key, title: titleOf(i, info.get(i.key)), detail: `${planned.has(i.key) ? `~${hm(startAt(i))} ` : ''}${i.model ?? info.get(i.key)?.tier ?? '?'}` })),
    ...held.map(i => ({ key: i.key, title: titleOf(i, info.get(i.key)), detail: named(i.waits?.text ?? '') })),
    // a job (close-off, a hub job) waits on its own clock: say what it waits for, not a forecast
    ...items.filter(i => i.state === 'queued' && i.kind === 'job').map(i => ({ key: i.key, title: titleOf(i, info.get(i.key)), detail: `job · ${i.waits?.text || firstLine(i.note) || 'queued'}` })),
  ]
  const failed: Row[] = items
    .filter(i => (i.state === 'failed' || i.state === 'skipped') && !seen.has(seenKey(i)))
    // a run skipped because its ticket closed asks nothing of you (the page leaves it out too)
    .filter(i => !closedTicket(i))
    .sort((a, b) => (b.ended ?? 0) - (a.ended ?? 0))
    .map(i => ({ key: i.key, title: titleOf(i, info.get(i.key)), detail: firstLine(i.note).slice(0, 140) || i.state, seen: seenKey(i) }))
  const questions: Ask[] = Object.entries(s.questions ?? {})
    .filter(([, q]) => q.answer === null)
    .sort(([, a], [, b]) => a.deadline - b.deadline)
    .map(([id, q]) => ({ id, text: q.q, options: q.options, fallback: q.default, left: Math.max(0, q.deadline - s.now) }))
  return {
    at: s.now,
    error: '',
    paused: s.queue.paused === true,
    flow: flowOf(items, doneBy, key => titles.get(key) ?? key, s.now, times),
    running,
    waiting,
    upcoming,
    history: landedRuns(s, info, back),
    recent: landedRuns(s, info, 20),
    landed: items.filter(i => i.state === 'landed').length,
    next: items.filter(i => i.state === 'queued').length,
    done: items.filter(i => i.state === 'done' && (s.queue.night == null || i.night === s.queue.night)).length,
    today: today.filter(i => i.state === 'done').length,
    short: today.filter(i => (i.state === 'failed' || i.state === 'skipped') && !closedTicket(i)).length,
    failed,
    questions,
  }
}

/** Midnight of the day `secs` falls in, in this machine's zone (seconds). */
export const dayStart = (secs: number): number => {
  const d = new Date(secs * 1000)
  d.setHours(0, 0, 0, 0)
  return d.getTime() / 1000
}

/** The board's first line, the same on the pane and in the transcript: what runs, what waits, how today went. */
export function headline(b: Board): string {
  const parts = [
    b.running.length === 0 ? 'nothing running' : `${String(b.running.length)} running`,
    ...(b.waiting.length > 0 ? [`${String(b.waiting.length)} built, waiting to land`] : []),
    `${String(b.next)} queued`,
    `today ${String(b.today)} done${b.short > 0 ? `, ${String(b.short)} fell short` : ''}`,
  ]
  if (b.landed > 0) parts.push(`${String(b.landed)} wait for review`)
  return (b.paused ? 'Paused · ' : '') + parts.join(' · ')
}

let polling = false
/** The pane was opened unasked since this module loaded. */
let shown = false
/** How many queued tickets to list (`/sboard <n>`), and how many landed ones (`/sboard -<n>`): one of them is 0. */
let count = 5
let back = 0
/** Titles, tiers and repos of open tickets, read on `/sboard` and every ten minutes (the queue lacks them before a start). */
let info = new Map<string, Info>()
/** The same tickets as the hub sent them, for its plan. */
let tickets: TicketRow[] = []
/** The run stands in its stop: only the state file says so, so a read of the hub keeps what that said. */
let nights: HubState['nights']

/** Reads the open tickets for what the queue does not say about them; a failed read keeps the last. */
async function learn($: EngineInterface): Promise<void> {
  try {
    const r = await $.http.fetch(`${HUB}/api/tickets`)
    if (!r.ok) return
    const rows = JSON.parse(r.text) as TicketRow[]
    tickets = rows
    info = new Map(rows.map(t => [`${t.map}#${String(t.num)}`, { title: t.title ?? '', tier: t.tier ?? '', repo: t.repo ?? '' }]))
  } catch {
    // titles fall back to keys
  }
}

/** The board as a few short lines for the transcript: the counts, then what runs, asks and failed. */
export function digest(b: Board): string {
  if (b.error !== '' && b.at === 0) return b.error
  const cut = (s: string): string => (s.length > 70 ? `${s.slice(0, 69)}…` : s)
  const lines = [
    headline(b),
    ...(b.flow.eta.line === '' ? [] : [b.flow.eta.line]),
    ...b.running.map(r => `▶ ${cut(r.title)} (${r.detail})`),
    ...b.upcoming.map(r => `→ ${r.detail} · ${cut(r.title)}`),
    ...b.history.map(r => `${r.detail} · ${cut(r.title)}`),
    ...b.questions.map(q => `? ${cut(q.text)} → default ${q.fallback} in ${mins(q.left)}`),
    ...b.failed.slice(0, 5).map(r => `✗ ${cut(r.title)}: ${cut(r.detail)}`),
  ]
  if (b.failed.length > 5) lines.push(`✗ and ${String(b.failed.length - 5)} more failed`)
  if (b.error !== '') lines.push(b.error)
  return lines.join('\n')
}

/** The items of the last full read, by key. */
let extras = new Map<string, Item>()
/** The state file's time and size when it was last read. */
let mark = ''

/** Stores a board when it says something new: the same board again would only restart the picture's pulse. */
async function show($: EngineInterface, b: Board): Promise<void> {
  // a question's time left is shown in minutes
  const said = (x: Board): string => JSON.stringify({ ...x, at: 0, questions: x.questions.map(q => ({ ...q, left: mins(q.left) })) })
  if (said(await read($, board)) !== said(b)) await update($, board, () => b)
}

/** Redraws from the hub's own state file when it changed; with no such file here, the read of the hub each minute stays. */
async function look($: EngineInterface): Promise<void> {
  try {
    const path = `${(await $.env.get('SB_HUB_HOME')) ?? `${(await $.env.get('HOME')) ?? ''}/.sb-hub`}/state.json`
    const { mtimeMs, size } = await $.fs.stat(path)
    const now = `${String(mtimeMs)}:${String(size)}`
    if (now === mark) return
    const s = JSON.parse(await $.fs.read(path)) as HubState
    mark = now
    nights = s.nights
    const items = s.queue.items.map(i => {
      // the file keeps a stub of an old finished ticket: the rest of it, its steps above all, is in the last full read.
      // Any other item is whole in the file, and what it no longer has must not come back.
      return i.aged === true ? { ...extras.get(i.key), ...i } : i
    })
    await show($, summarize({ ...s, now: Date.now() / 1000, queue: { ...s.queue, items } }, info, count, back, tickets))
  } catch {
    // no file, or caught half written: the next look or the minute's read has it
  }
}

/** Reads the hub and stores the board; a failed read keeps the last board and says why. */
async function pull($: EngineInterface): Promise<void> {
  try {
    const r = await $.http.fetch(`${HUB}/api/state`)
    if (!r.ok) throw new Error(`the hub answered ${String(r.status)}`)
    const s = JSON.parse(r.text) as HubState
    extras = new Map(s.queue.items.map(i => [i.key, i]))
    await show($, summarize({ ...s, nights }, info, count, back, tickets))
  } catch (err) {
    const why = err instanceof Error ? err.message : String(err)
    await update($, board, b => ({ ...b, error: `cannot reach the hub: ${why}` }))
  }
}

/**
 * Sends the pictures and clips of up to SEND_RUNS landed runs not sent yet, newest first, as file cards: the hub
 * names a run's pictures, and they sit in its run's `<num>-media` folder. Says how many runs it sent, and why the
 * first refused send failed (a run is marked sent only once the tool says it delivered).
 */
async function sendPictures($: EngineInterface): Promise<{ runs: number; problem: string }> {
  const b = await read($, board)
  const done = new Set(await read($, sent))
  let runs = 0
  let problem = ''
  const from = dayStart(b.at)
  for (const r of b.recent) {
    if (runs >= SEND_RUNS) break
    // only runs that landed today: older pictures were seen on the page long ago
    if ((r.at ?? 0) < from) continue
    if (r.media === undefined || r.seen === undefined || done.has(r.seen)) continue
    const answer = await $.http.fetch(`${HUB}/api/run?key=${encodeURIComponent(r.key)}`).catch(() => null)
    const names = answer?.ok === true ? ((JSON.parse(answer.text) as { run?: { pictures?: string[] | null } }).run?.pictures ?? []) : []
    if (names.length === 0) {
      await update($, sent, list => [...list, r.seen ?? r.key].slice(-500))
      continue
    }
    // stills first: they open at once on a phone
    const files = [...names].sort((x, y) => Number(/\.(mp4|webm)$/i.test(x)) - Number(/\.(mp4|webm)$/i.test(y))).slice(0, SEND_FILES)
    const out = await $.tool.call({ tool: 'SendUserFile', files: files.map(n => `${r.media ?? ''}/${n}`), caption: `${r.detail} · ${r.title}`, status: 'normal', display: 'render' })
    const said = 'deny' in out && typeof out.deny === 'string' ? `refused: ${out.deny}` : 'isError' in out && out.isError === true ? `failed: ${String((out as { text?: unknown }).text ?? '')}` : ''
    if (said !== '') {
      problem ||= said.slice(0, 300)
      break
    }
    await update($, sent, list => [...list, r.seen ?? r.key].slice(-500))
    runs += 1
  }
  return { runs, problem }
}

/** Sends one write to the hub (an answer, a Seen), then reads the board again. */
async function post($: EngineInterface, path: string, body: object): Promise<void> {
  const r = await $.http.fetch(`${HUB}${path}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
  if (!r.ok) $.ui.toast(`The hub refused it (${String(r.status)})`)
  await pull($)
}

/** Reads the board now, then keeps it live while a screen is attached and the pane is not closed. */
async function watch($: EngineInterface): Promise<void> {
  await learn($)
  await pull($)
  if (polling) return
  polling = true
  let looks = 0
  let busy = false
  $.clock.every(LOOK_MS, async () => {
    looks += 1
    const full = looks % (EVERY_MS / LOOK_MS) === 0
    if (busy && !full) return
    busy = true
    try {
      if ((await read($, closed)) || (await $.session.surfaces()).length === 0) return
      if (!full) return await look($)
      if (looks % ((EVERY_MS / LOOK_MS) * LEARN_EVERY) === 0) await learn($)
      await pull($)
    } finally {
      busy = false
    }
  })
}

/** Opens the pane with nobody asking, once per load, unless the person closed it. */
async function showUnasked($: EngineInterface): Promise<void> {
  if (shown || (await $.session.surfaces()).length === 0 || (await read($, closed))) return
  shown = true
  await $.ui.open({ id: PANE, title: 'Hub board' })
  await watch($)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({ name: 'sboard', description: 'The sb hub board: what runs, the next n tickets (5) with start and model (-n: the last n landed), questions, failed runs' })
    // not awaited: a hub that is slow or down must not hold the session's start
    void showUnasked($).catch(() => undefined)
    return next(e)
  })

  // the desktop app and the phone join after the start
  on('session.attach', ($, e, next) => {
    void showUnasked($).catch(() => undefined)
    return next(e)
  })

  on('ui.close', { id: PANE }, async ($, e, next) => {
    const out = await next(e)
    if (e.origin.kind === 'person') await update($, closed, () => true)
    return out
  })

  on('command.run', { command: 'sboard' }, async ($, e) => {
    // `/sboard 10`: the next 10; `/sboard -10` (or `-` alone, 5): the last 10 that landed
    const arg = e.args.trim()
    const n = Number.parseInt(arg.replace(/^-/, ''), 10)
    const many = Number.isNaN(n) ? 5 : Math.min(50, Math.max(0, n))
    ;[count, back] = arg.startsWith('-') ? [0, many] : [many, 0]
    shown = true
    await update($, closed, () => false)
    const opened = await $.ui.open({ id: PANE, title: 'Hub board' })
    await watch($)
    // The pane may open on another screen (the Mac's app while you read on the phone), so the night also goes in
    // the transcript as a few short lines: every surface shows those. About 100 tokens, read with the next prompt.
    const { runs: pics, problem } = await sendPictures($).catch((err: unknown) => ({ runs: 0, problem: err instanceof Error ? err.message : String(err) }))
    const text = digest(await read($, board)) + (pics > 0 ? `\n📎 pictures of ${String(pics)} run${pics === 1 ? '' : 's'} landed today below` : '') + (problem !== '' ? `\n📎 ${pics > 0 ? '' : 'pictures not sent: '}${problem}` : '')
    return { text: text + (opened.isPlaced ? '' : `\n(pane not shown: ${opened.reason})`) }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const b = await read($, board)
    const ago = b.at === 0 ? 'Reading the hub' : b.error !== '' ? `As of ${hm(b.at)}` : `Live, last change ${hm(b.at)}`
    // the picture, where the surface draws one (every app; the terminal keeps the lists)
    const picture = () => {
      if (e.surface === 'terminal') return null
      const { Svg } = $.ui.resolve(e)
      // cells of the app's code font, about 8 px each; it sets the text size and columns, never the drawn width
      const width = (e.props.bodyColumns || 60) * 8
      // never `isInteractive`: the app frames that at 150 px high unless told a height, and the pane's pixels are not
      // known here. A plain picture fills the pane's width and keeps its shape.
      const drawn = drawFlow(b.flow, b.done, b.paused, width)
      const svg = <Svg source={drawn.svg} alt={flowAlt(b.flow, b.done, b.paused)} />
      // a card on hover is the desktop's: elsewhere the picture stands alone
      if (e.surface !== 'desktop') return svg
      // an area grows from nothing by its size, beside others that do the same: exact shares, which whole percents are not
      const cols = e.props.bodyColumns || 60
      // the pane draws the card in place, so it brings its own ground, and hangs from a line with no height at its
      // area's edge: under the area in the upper half, over it in the lower one, where the pane would cut it off
      const card = (tip: readonly string[], x: number, above: boolean) => {
        const { width, left } = cardAt(x, cols)
        return (
          <Box height={0} flexShrink={0}>
            <Box position="absolute" {...(above ? { bottom: 0 } : { top: 0 })} left={left} width={width} flexDirection="column" borderStyle="round" backgroundColor="userMessageBackgroundHover" display="none" hover={{ display: 'flex' }}>
              {tip.map((line, n) => <Text key={String(n)} bold={n === 0} dimColor={n === 1} wrap={n > 1 ? 'truncate-end' : 'wrap'}>{line}</Text>)}
            </Box>
          </Box>
        )
      }
      const row = (band: Band, id: string, from: number, span: number, above: boolean) => {
        const wide = band.spots.reduce((n, s) => n + s.size, 0)
        let at = 0
        return (
          <Box key={id} flexDirection="row" alignItems="stretch" height={0} flexGrow={band.size}>
            {band.spots.map((s, k) => {
              const x = from + (span * at) / wide
              at += s.size
              return (
                <Box key={`${id}.${String(k)}`} width={0} flexGrow={s.size} flexDirection="column" justifyContent={above ? 'flex-start' : 'flex-end'}>
                  {s.tip !== undefined && card(s.tip, x, above)}
                </Box>
              )
            })}
          </Box>
        )
      }
      // hover areas laid over the picture in the same proportions, so they fit whatever width it is drawn at
      const { top, body } = drawn
      const over = top.reduce((n, b) => n + b.size, 0)
      return (
        <Box flexDirection="column" width="100%">
          {svg}
          <Box position="absolute" top={0} left={0} right={0} bottom={0} flexDirection="column">
            {top.map((band, n) => row(band, `top${String(n)}`, 0, cols, false))}
            <Box flexDirection="row" alignItems="stretch" height={0} flexGrow={body.size}>
              {body.columns.map((bands, c) => {
                const span = cols / body.columns.length
                let y = over
                return (
                  <Box key={`col${String(c)}`} flexDirection="column" width={0} flexGrow={1}>
                    {bands.map((band, n) => {
                      const above = y > (over + body.size) / 2
                      y += band.size
                      return row(band, `c${String(c)}.${String(n)}`, c * span, span, above)
                    })}
                  </Box>
                )
              })}
            </Box>
          </Box>
        </Box>
      )
    }
    const lists = e.surface === 'terminal'
    const showStopped = await read($, stopped)
    return (
      <Box flexDirection="column" gap={1}>
        {e.surface !== 'terminal' && b.at > 0 && picture()}

        <Box flexDirection="column">
          {(e.surface === 'terminal' || b.at === 0) && <Text bold>{headline(b)}</Text>}
          {e.surface === 'terminal' && b.flow.eta.line !== '' && <Text>{b.flow.eta.line}</Text>}
          <Text dimColor>{ago}</Text>
          {b.error !== '' && <Text color="red">{b.error}</Text>}
        </Box>

        {b.questions.length > 0 && (
          <Box flexDirection="column">
            <Text bold>Questions ({b.questions.length})</Text>
            {b.questions.map(q => (
              <Box key={q.id} flexDirection="column">
                <Text>{q.text}</Text>
                <Text dimColor>default in {mins(q.left)}: {q.fallback}</Text>
                <Box flexDirection="row" flexWrap="wrap" gap={1}>
                  {q.options.map(o => (
                    <Button key={`${q.id}:${o}`} label={o} variant={o === q.fallback ? 'primary' : 'secondary'} onPress={() => post($, '/api/answer', { qid: q.id, answer: o, by: 'you' })} />
                  ))}
                </Box>
              </Box>
            ))}
          </Box>
        )}

        {lists && <Box flexDirection="column">
          <Text bold>At work</Text>
          {b.running.length === 0 && <Text dimColor>Nothing runs.</Text>}
          {b.running.map(r => (
            <Text key={r.key}>
              {r.title} <Text dimColor>{r.detail}</Text>
            </Text>
          ))}
        </Box>}

        {lists && b.waiting.length > 0 && (
          <Box flexDirection="column">
            <Text bold>Built, waiting to land ({b.waiting.length})</Text>
            {b.waiting.slice(0, 3).map(r => (
              <Text key={r.key}>
                {r.title} <Text dimColor>{r.detail}</Text>
              </Text>
            ))}
            {b.waiting.length > 3 && <Text dimColor>and {b.waiting.length - 3} more</Text>}
          </Box>
        )}

        {lists && b.upcoming.length > 0 && (
          <Box flexDirection="column">
            <Text bold>Queued ({b.next})</Text>
            {b.upcoming.map(r => (
              <Text key={r.key}>
                <Text dimColor>{r.detail}</Text> {r.title}
              </Text>
            ))}
          </Box>
        )}

        {b.history.length > 0 && (
          <Box flexDirection="column">
            <Text bold>Landed, newest first</Text>
            {b.history.map(r => (
              <Text key={r.key}>
                <Text dimColor>{r.detail}</Text> {r.title}
              </Text>
            ))}
          </Box>
        )}

        {!lists && b.failed.length > 0 && (
          <Button key="stopped" label={showStopped ? 'Hide stopped' : `${String(b.failed.length)} stopped`} onPress={() => update($, stopped, v => !v)} />
        )}
        {(lists || showStopped) && b.failed.length > 0 && (
          <Box flexDirection="column">
            <Text bold>Failed, not looked at ({b.failed.length})</Text>
            {b.failed.slice(0, 10).map(r => (
              <Box key={r.key} flexDirection="column">
                <Text>{r.title}</Text>
                <Text color="red">{r.detail}</Text>
                <Button key={`seen:${r.seen ?? r.key}`} label="Seen" dimColor onPress={() => post($, '/api/run/seen', { key: r.seen })} />
              </Box>
            ))}
          </Box>
        )}
      </Box>
    )
  })
}
