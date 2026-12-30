/**
 * The board as a picture: a strip of icons with counts (queued, working, checks, waiting, done), then a track per map
 * like a metro line, a stop per ticket. Pure functions: the hub's state in, SVG out.
 */
import type { Eta, Flow, Stop, Track } from '../types'

type FlowItem = { key: string; kind?: string; state: string; title?: string | null; started?: number | null; note?: string | null; waits?: { with?: string | null; text?: string | null } | null }
type StopState = Stop['state']

const STATE: Readonly<Record<string, StopState>> = { running: 'work', review: 'work', checking: 'check', landing: 'check', recheck: 'wait', queued: 'queued' }
const RANK: Readonly<Record<StopState, number>> = { work: 0, check: 1, wait: 2, queued: 3 }
const mapOf = (key: string): string => key.split('#')[0] ?? key
/** `sk4te/one-push` reads as `One push`, as on the hub page. */
export const mapName = (map: string): string => {
  const words = (map.split('/')[1] ?? map).replace(/-/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/** What the plan says of each ticket and map, and of the run. */
export type Times = { eta: Eta; when: ReadonlyMap<string, string>; left: ReadonlyMap<string, string> }
export const NO_TIMES: Times = { eta: { line: '', more: [] }, when: new Map(), left: new Map() }

/** The tracks to draw: every map with a ticket not finished, those with work under way first. */
export function flowOf(items: readonly FlowItem[], done: ReadonlyMap<string, number>, titleFor: (key: string) => string, now: number, times: Times = NO_TIMES): Flow {
  const live = items.filter(i => i.kind !== 'job' && STATE[i.state] !== undefined)
  const state = (i: FlowItem): StopState => STATE[i.state] ?? 'queued'
  const count = (s: StopState): number => live.filter(i => state(i) === s).length
  const byMap = new Map<string, FlowItem[]>()
  for (const i of live) byMap.set(mapOf(i.key), [...(byMap.get(mapOf(i.key)) ?? []), i])
  const tracks: Track[] = [...byMap].map(([map, list]) => {
    const sorted = [...list].sort((a, b) => RANK[state(a)] - RANK[state(b)])
    const head = sorted[0]
    // a map with nothing under way whose every ticket is held: the other map that holds it
    const holder = sorted.every(i => i.state === 'queued' && i.waits?.text) ? sorted.map(i => mapOf(i.waits?.with ?? '')).find(m => m !== '' && m !== map) : undefined
    return {
      map,
      done: done.get(map) ?? 0,
      stops: sorted.map(i => ({ title: titleFor(i.key), state: state(i), when: times.when.get(i.key) ?? '' })),
      now: head !== undefined && state(head) === 'work' ? titleFor(head.key) : '',
      mins: head?.started != null && state(head) === 'work' ? Math.round((now - head.started) / 60) : 0,
      heldBy: holder ?? '',
      left: times.left.get(map) ?? '',
    }
  })
  const best = (t: Track): number => Math.min(...t.stops.map(s => RANK[s.state]))
  tracks.sort((a, b) => best(a) - best(b))
  return { counts: { queued: count('queued'), work: count('work'), check: count('check'), wait: count('wait') }, tracks, eta: times.eta }
}

/** Tabler icons (MIT), 24 x 24 outlines, as path data. */
const ICON = {
  stack: ["M12 4l-8 4l8 4l8 -4l-8 -4", "M4 12l8 4l8 -4", "M4 16l8 4l8 -4"],
  robot: ["M6 6a2 2 0 0 1 2 -2h8a2 2 0 0 1 2 2v4a2 2 0 0 1 -2 2h-8a2 2 0 0 1 -2 -2l0 -4", "M12 2v2", "M9 12v9", "M15 12v9", "M5 16l4 -2", "M15 14l4 2", "M9 18h6", "M10 8v.01", "M14 8v.01"],
  checks: ["M3.5 5.5l1.5 1.5l2.5 -2.5", "M3.5 11.5l1.5 1.5l2.5 -2.5", "M3.5 17.5l1.5 1.5l2.5 -2.5", "M11 6l9 0", "M11 12l9 0", "M11 18l9 0"],
  hourglass: ["M6.5 7h11", "M6.5 17h11", "M6 20v-2a6 6 0 1 1 12 0v2a1 1 0 0 1 -1 1h-10a1 1 0 0 1 -1 -1", "M6 4v2a6 6 0 1 0 12 0v-2a1 1 0 0 0 -1 -1h-10a1 1 0 0 0 -1 1"],
  flag: ["M5 5a5 5 0 0 1 7 0a5 5 0 0 0 7 0v9a5 5 0 0 1 -7 0a5 5 0 0 0 -7 0v-9", "M5 21v-7"],
  clock: ["M3 12a9 9 0 1 0 18 0a9 9 0 0 0 -18 0", "M12 7v5l3 3"],
  lock: ["M5 13a2 2 0 0 1 2 -2h10a2 2 0 0 1 2 2v6a2 2 0 0 1 -2 2h-10a2 2 0 0 1 -2 -2v-6", "M11 16a1 1 0 1 0 2 0a1 1 0 0 0 -2 0", "M8 11v-4a4 4 0 1 1 8 0v4"],
  pause: ["M6 6a1 1 0 0 1 1 -1h2a1 1 0 0 1 1 1v12a1 1 0 0 1 -1 1h-2a1 1 0 0 1 -1 -1l0 -12", "M14 6a1 1 0 0 1 1 -1h2a1 1 0 0 1 1 1v12a1 1 0 0 1 -1 1h-2a1 1 0 0 1 -1 -1l0 -12"],
  check: ["M5 12l5 5l10 -10"],
} as const
type IconName = keyof typeof ICON

const esc = (s: string): string => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
const cut = (s: string, px: number, perChar: number): string => {
  const n = Math.max(4, Math.floor(px / perChar))
  return s.length > n ? `${s.slice(0, n - 1).trimEnd()}…` : s
}
const icon = (name: IconName, cx: number, cy: number, size: number, cls: string): string =>
  `<g class="i ${cls}" transform="translate(${String(cx - size / 2)} ${String(cy - size / 2)}) scale(${String(size / 24)})">${ICON[name].map(d => `<path d="${d}"/>`).join('')}</g>`

const STYLE = `
.bg{fill:#fff;stroke:#e2e2e0}.t{fill:#1c1c1a}.m{fill:#6d6d69}.rail{stroke:#d4d4d0}.card{fill:#fff}
.i{fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.c-queued{stroke:#6d6d69}.c-work{stroke:#4a5fd0}.c-check{stroke:#1f7f94}.c-wait{stroke:#a86a10}.c-done{stroke:#3d8350}.c-off{stroke:#b9b9b4}.on{stroke:#fff}
.f-work{fill:#4a5fd0}.f-done{fill:#3d8350}
@media (prefers-color-scheme:dark){.bg{fill:#191918;stroke:#33332f}.t{fill:#f1f1ee}.m{fill:#a3a39d}.rail{stroke:#45453f}.card{fill:#191918}
.c-queued{stroke:#a3a39d}.c-work{stroke:#98a5ff}.c-check{stroke:#5fc3d9}.c-wait{stroke:#e8ab4d}.c-done{stroke:#7cc48e}.c-off{stroke:#55554f}.on{stroke:#fff}.f-work{fill:#5a6be0}.f-done{fill:#3d8350}}
.pulse{animation:p 2s ease-out infinite;transform-box:fill-box;transform-origin:center}
@keyframes p{from{transform:scale(1);opacity:.6}to{transform:scale(1.7);opacity:0}}
@media (prefers-reduced-motion:reduce){.pulse{animation:none;opacity:.3}}
text{font-family:-apple-system,system-ui,"Segoe UI",sans-serif}`

const STAGES: readonly { id: 'queued' | 'work' | 'check' | 'wait' | 'done'; icon: IconName; word: string }[] = [
  { id: 'queued', icon: 'stack', word: 'Queued' },
  { id: 'work', icon: 'robot', word: 'Working' },
  { id: 'check', icon: 'checks', word: 'Checks' },
  { id: 'wait', icon: 'hourglass', word: 'Waiting' },
  { id: 'done', icon: 'flag', word: 'Done' },
]
const PAD = 14
const STRIP_H = 104
/** The most tracks drawn; the rest are one line. */
const TRACKS = 16
/** Where the tracks start: the names stand left of it. */
const NAME_W = 116

const stopIcon: Readonly<Record<Exclude<StopState, 'queued'>, IconName>> = { work: 'robot', check: 'checks', wait: 'hourglass' }
const stateWord: Readonly<Record<StopState, string>> = { work: 'working', check: 'in checks', wait: 'built, waiting to land', queued: 'queued' }

/** A hover area on the picture: a share of its row, with the words it shows, or none. */
export type Spot = { size: number; tip?: readonly string[] }
/** One row of hover areas, `size` units high. */
export type Band = { size: number; spots: Spot[] }
/** How wide a tooltip is in a pane `cols` columns wide, and how far right of its area's left edge it starts, so that it
 * stays inside. The app counts a pane's columns in its code font and draws a card's in its text font, up to a sixth wider. */
export function cardAt(column: number, columns: number): { width: number; left: number } {
  const [x, cols] = [column * 0.85, columns * 0.85]
  const width = Math.max(16, Math.min(40, cols - 3))
  return { width, left: Math.max(1, Math.min(x, cols - width - 2)) - x }
}

/** The picture with where its parts are, all in drawn units: the time left and the strip of stages, then a column of rows per column of tracks. */
export type Picture = { svg: string; top: Band[]; body: { size: number; columns: Band[][] } }

/** What a stage means, for somebody who sees the board for the first time. */
const STAGE_HELP: Readonly<Record<(typeof STAGES)[number]['id'], string>> = {
  queued: 'Not started. A ticket starts when an agent is free and nothing holds it back.',
  work: 'An agent is on these now.',
  check: 'The work is written. The hub runs its checks and lands it.',
  wait: 'Built, but not landed yet: something else must finish first.',
  done: 'Landed and finished in this run.',
}
const STATE_HELP: Readonly<Record<StopState, string>> = {
  work: 'An agent is on it now',
  check: 'Built, its checks run now',
  wait: 'Built, waits for its turn to land',
  queued: 'Queued, not started',
}
const took = (mins: number): string => (mins < 60 ? `${String(mins)} min` : `${(mins / 60).toFixed(1)} h`)
/** Areas from `[from, to, tip]` marks in order, with empty ones between them, up to `w`. */
function spread(marks: readonly (readonly [number, number, readonly string[]])[], w: number): Spot[] {
  const out: Spot[] = []
  let at = 0
  for (const [from, to, tip] of marks) {
    const start = Math.max(at, from)
    if (start > at) out.push({ size: start - at })
    if (to > start) out.push({ size: to - start, tip })
    at = Math.max(at, to)
  }
  if (at < w) out.push({ size: w - at })
  return out
}

/** One map's track, its top at `y`: its name, then done pill, stops and what is left; returns its markup, height and hover areas. */
function track(t: Track, y: number, w: number): { svg: string; h: number; bands: Band[] } {
  const line = y + 14
  const right = w - PAD
  const from = PAD + NAME_W
  const active = t.now !== ''
  const name = mapName(t.map)
  let out = `<g><title>${esc(name)}</title><text class="${active ? 't' : 'm'}" x="${String(PAD)}" y="${String(line + 4.5)}" font-size="13" font-weight="${active ? '650' : '500'}">${esc(cut(name, NAME_W - 8, 6.8))}</text></g>`
  let x = from
  let marks = ''
  const spots: [number, number, string[]][] = [[0, from - 6, [name, `${String(t.done)} done in this run, ${String(t.stops.length)} to go`, ...(t.left === '' ? [] : [t.left]), ...(t.heldBy === '' ? [] : [`Nothing here can start until ${mapName(t.heldBy)} is further along`])]]]
  if (t.done > 0) {
    const pill = 26 + String(t.done).length * 8
    marks += `<g><title>${String(t.done)} done</title><rect class="f-done" x="${String(x)}" y="${String(line - 10)}" width="${String(pill)}" height="20" rx="10"/>${icon('check', x + 12, line, 12, 'on')}<text x="${String(x + 20)}" y="${String(line + 4)}" font-size="12" font-weight="600" fill="#fff">${String(t.done)}</text></g>`
    spots.push([x - 4, x + pill + 4, [`${String(t.done)} done`, `Tickets of ${name} that landed in this run`]])
    x += pill + 8
  }
  let shown = 0
  let end = x
  for (const s of t.stops) {
    const size = s.state === 'queued' ? 10 : 24
    const more = t.stops.length - shown
    if (x + size > right - (more > 1 ? 34 : 0)) break
    const cx = x + size / 2
    const tip = `<title>${esc(s.title)}: ${stateWord[s.state]}</title>`
    if (s.state === 'queued') marks += `<g>${tip}<circle class="card c-queued" cx="${String(cx)}" cy="${String(line)}" r="4.5" stroke-width="1.5" stroke-dasharray="2.6 1.8"/></g>`
    else if (s.state === 'work') marks += `<g>${tip}<circle class="f-work pulse" cx="${String(cx)}" cy="${String(line)}" r="12"/><circle class="f-work" cx="${String(cx)}" cy="${String(line)}" r="12"/>${icon('robot', cx, line, 15, 'on')}</g>`
    else marks += `<g>${tip}<circle class="card c-${s.state}" cx="${String(cx)}" cy="${String(line)}" r="11" stroke-width="1.75"/>${icon(stopIcon[s.state], cx, line, 13, `c-${s.state}`)}</g>`
    spots.push([x - 4, x + size + 4, [s.title, s.state === 'work' && s.title === t.now ? `${STATE_HELP.work}, for ${took(t.mins)}` : s.state === 'queued' && t.heldBy !== '' ? `Queued, waits for ${mapName(t.heldBy)}` : STATE_HELP[s.state], ...(s.when === '' ? [] : [s.when])]])
    shown += 1
    end = cx
    x += size + 8
  }
  const left = t.stops.length - shown
  if (left > 0) marks += `<text class="m" x="${String(x)}" y="${String(line + 4)}" font-size="12">+${String(left)}</text>`
  if (left > 0) spots.push([x - 4, w, [`${String(left)} more`, ...t.stops.slice(shown, shown + 8).map(s => s.title), ...(left > 8 ? [`and ${String(left - 8)} more`] : [])]])
  // held by another map: a lock and that map's name, where the row has room for it
  if (left === 0 && t.heldBy !== '') {
    const room = right - x - 16
    const holder = mapName(t.heldBy)
    spots.push([x - 4, w, [`Waits for ${holder}`, `Every ticket left here comes after one of ${holder}`]])
    marks += `<g><title>Waits for ${esc(holder)}</title>${icon('lock', x + 6, line, 12, 'c-queued')}${room > 50 ? `<text class="m" x="${String(x + 16)}" y="${String(line + 4)}" font-size="11">${esc(cut(holder, room, 6))}</text>` : ''}</g>`
  }
  out += `<line class="rail" x1="${String(from + 4)}" y1="${String(line)}" x2="${String(end)}" y2="${String(line)}" stroke-width="2"/>${marks}`
  if (!active) return { svg: out, h: 32, bands: [{ size: 32, spots: spread(spots, w) }] }
  out += `<text class="m" x="${String(PAD)}" y="${String(line + 28)}" font-size="12">${esc(cut(t.now, w - 2 * PAD - 52, 6.1))}</text><text class="m" x="${String(right)}" y="${String(line + 28)}" font-size="12" text-anchor="end">${took(t.mins)}</text>`
  // the ticket's name is cut to the row: its tooltip has all of it
  return { svg: out, h: 58, bands: [{ size: 30, spots: spread(spots, w) }, { size: 28, spots: [{ size: w, tip: [t.now, `${STATE_HELP.work}, for ${took(t.mins)}`, ...(t.stops[0]?.when ? [t.stops[0].when] : [])] }] }] }
}

/** What the picture says, for a reader that cannot see it. */
export const flowAlt = (f: Flow, done: number, paused: boolean): string =>
  `${paused ? 'Paused. ' : ''}${f.eta.line === '' ? '' : `${f.eta.line}. `}${String(f.counts.queued)} queued, ${String(f.counts.work)} working, ${String(f.counts.check)} in checks, ${String(f.counts.wait)} waiting to land, ${String(done)} done. ${f.tracks.filter(t => t.now !== '').map(t => `${mapName(t.map)}: ${t.now}`).join('. ')}`

/** Drawn units to screen pixels: a 13-unit name reads at 17 px, whatever the panel's width. */
const ZOOM = 1.3
/** The least width a column of tracks needs, in drawn units. */
const COLUMN_W = 300
/** The app stretches a drawing up to its own stated width: one no panel reaches makes it fill any panel. */
const FILL_W = 4000

/**
 * The whole board as one SVG document for a panel `px` pixels wide. It fills the panel whatever `px` says; `px` picks
 * the text size and the columns: one in a side panel, two or three in a wide one.
 */
export function drawFlow(f: Flow, done: number, paused: boolean, px: number): Picture {
  const w = Math.round(Math.max(COLUMN_W, px / ZOOM))
  const cols = Math.max(1, Math.min(3, Math.floor(w / COLUMN_W), f.tracks.length))
  const grow = Math.min(1.5, Math.max(1, w / 400))
  const strip = stages(f, done, paused, w / grow)
  // the time left stands over the strip, in the middle, its clock just left of the words
  const etaH = f.eta.line === '' ? 0 : 30 * grow
  const top = etaH + STRIP_H * grow
  const eta = f.eta.line === '' ? '' : `<g transform="scale(${grow.toFixed(3)})">${icon('clock', w / grow / 2 - f.eta.line.length * 3.15 - 5, 21, 15, 'c-queued')}<text class="t" x="${(w / grow / 2 + 6).toFixed(1)}" y="25.5" font-size="13" font-weight="600" text-anchor="middle">${esc(f.eta.line)}</text></g>`
  let out = `${eta}<g transform="translate(0 ${etaH.toFixed(1)}) scale(${grow.toFixed(3)})">${strip}</g><line class="rail" x1="0" y1="${top.toFixed(1)}" x2="${String(w)}" y2="${top.toFixed(1)}" stroke-width="1"/>`
  const drawn = f.tracks.slice(0, TRACKS)
  const each = Math.ceil(drawn.length / cols)
  const colW = w / cols
  let bottom = top + 14
  const columns: Band[][] = []
  for (let c = 0; c < cols; c++) {
    let y = top + 14
    const bands: Band[] = [{ size: 14, spots: [] }]
    for (const t of drawn.slice(c * each, (c + 1) * each)) {
      const one = track(t, y, colW)
      out += `<g transform="translate(${(c * colW).toFixed(1)} 0)">${one.svg}</g>`
      y += one.h
      bands.push(...one.bands)
    }
    bottom = Math.max(bottom, y)
    columns.push(bands)
  }
  const more = f.tracks.length - TRACKS
  if (more > 0) {
    out += `<text class="m" x="${String(PAD)}" y="${String(bottom + 10)}" font-size="12">${String(more)} more map${more === 1 ? '' : 's'}</text>`
    bottom += 24
  }
  if (f.tracks.length === 0) {
    out += `<text class="m" x="${String(w / 2)}" y="${String(bottom + 14)}" font-size="13" text-anchor="middle">The queue is empty</text>`
    bottom += 34
  }
  const h = Math.round(bottom + 4)
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${String(FILL_W)}" height="${String(Math.round((FILL_W * h) / w))}" viewBox="0 0 ${String(w)} ${String(h)}"><style>${STYLE}</style><rect class="bg" x=".5" y=".5" width="${String(w - 1)}" height="${String(h - 1)}" rx="8"/>${out}</svg>`
  // every column is as high as the picture's body, whatever it holds
  const size = h - top
  for (const bands of columns) bands.push({ size: Math.max(0, size - bands.reduce((n, b) => n + b.size, 0)), spots: [] })
  const step = w / STAGES.length
  const time: Band[] = etaH === 0 ? [] : [{ size: etaH, spots: [{ size: w, tip: [f.eta.line, 'An estimate from how long tickets like these took. The hub page shows the same.', ...f.eta.more] }] }]
  return { svg, top: [...time, { size: top - etaH, spots: STAGES.map(s => ({ size: step, tip: stageTip(s, f, done, paused) })) }], body: { size, columns } }
}

/** A stage's tooltip: its count, what the stage means and the tickets there now. */
function stageTip(s: (typeof STAGES)[number], f: Flow, done: number, paused: boolean): string[] {
  if (s.id === 'done') return [`${String(done)} done`, STAGE_HELP.done]
  const titles = f.tracks.flatMap(t => t.stops.filter(x => x.state === s.id).map(x => x.title))
  const help = paused && s.id === 'work' ? 'The queue is paused: no new ticket starts.' : STAGE_HELP[s.id]
  return [`${String(f.counts[s.id])} ${s.id === 'check' ? 'in checks' : s.word.toLowerCase()}`, help, ...titles.slice(0, 6), ...(titles.length > 6 ? [`and ${String(titles.length - 6)} more`] : [])]
}

/** The strip of stages, `w` units wide. */
function stages(f: Flow, done: number, paused: boolean, w: number): string {
  const step = (w - 2 * PAD - 44) / (STAGES.length - 1)
  const mid = 38
  let out = ''
  STAGES.forEach((s, k) => {
    const n = s.id === 'done' ? done : f.counts[s.id]
    const cx = PAD + 22 + k * step
    const live = s.id === 'work' && n > 0 && !paused
    const tone = n === 0 ? 'c-off' : `c-${s.id}`
    if (k > 0 && step > 58) out += `<path class="rail" d="M${String(cx - step + 25)} ${String(mid)}H${String(cx - 26)}m-4 -4l4 4l-4 4" fill="none" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/>`
    if (live) out += `<circle class="f-work pulse" cx="${String(cx)}" cy="${String(mid)}" r="20"/>`
    out += live
      ? `<circle class="f-work" cx="${String(cx)}" cy="${String(mid)}" r="20"/>${icon('robot', cx, mid, 22, 'on')}`
      : `<circle class="card ${tone}" cx="${String(cx)}" cy="${String(mid)}" r="19" stroke-width="1.75"/>${icon(paused && s.id === 'work' ? 'pause' : s.icon, cx, mid, 20, tone)}`
    out += `<text class="${n === 0 ? 'm' : 't'}" x="${String(cx)}" y="${String(mid + 39)}" font-size="16" font-weight="650" text-anchor="middle">${String(n)}</text><text class="m" x="${String(cx)}" y="${String(mid + 54)}" font-size="11" text-anchor="middle">${paused && s.id === 'work' ? 'Paused' : s.word}</text>`
  })
  return out
}
