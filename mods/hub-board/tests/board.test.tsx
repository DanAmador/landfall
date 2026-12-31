import { expect, mock, test } from 'claude-code/testing'

import { cardAt, drawFlow, flowOf } from '../hooks/flow'
const flowSvg = (...a: Parameters<typeof drawFlow>): string => drawFlow(...a).svg
import { hm, summarize } from '../hooks/register'

const PANE = {
  plugin: 'hub-board',
  component: 'Pane',
  requestId: 'hub-board',
  props: {
    title: 'Hub board',
    isFocused: false,
    bodyColumns: 40,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const NOW = 1_000_000
const STATE = {
  now: NOW,
  seen: ['m/a#4@' + String(NOW - 50)],
  questions: {
    q1: { q: 'Where do the sounds come from?', options: ['Made by code', 'A sound pack'], default: 'Made by code', deadline: NOW + 600, answer: null },
    q2: { q: 'Already answered', options: ['x', 'y'], default: 'x', deadline: NOW + 60, answer: 'x' },
  },
  queue: {
    paused: false,
    night: 'n1',
    agents: ['personal'],
    items: [
      { key: 'm/a#1', kind: 'ticket', state: 'running', title: 'Blast knife explodes once', model: 'sonnet', started: NOW - 600, night: 'n1', repo: '/r' },
      { key: 'm/a#2', kind: 'ticket', state: 'queued', night: 'n1' },
      { key: 'm/a#8', kind: 'ticket', state: 'queued', night: 'n1' },
      { key: 'job:x', kind: 'job', state: 'queued', title: 'close-off', waits: { text: 'starts at 09:00' } },
      { key: 'm/a#3', kind: 'ticket', state: 'failed', title: 'Ropes hold', note: 'no commit after abc\nmore', ended: NOW - 100, night: 'n1' },
      { key: 'm/a#4', kind: 'ticket', state: 'failed', title: 'Already seen', note: 'x', ended: NOW - 50, night: 'n1' },
      { key: 'm/a#5', kind: 'ticket', state: 'skipped', title: 'Merged away', note: 'no longer open: dropped: merged into 9', ended: NOW - 40, night: 'n1' },
      { key: 'm/a#6', kind: 'ticket', state: 'done', title: 'Done tonight', started: NOW - 1230, ended: NOW - 30, night: 'n1' },
      { key: 'm/a#7', kind: 'ticket', state: 'landed', title: 'Waits for review', model: 'opus', started: NOW - 900, spend: { run_minutes: 14 }, night: 'n1' },
    ],
    cleared: [
      { key: 'm/a#0', kind: 'ticket', state: 'done', title: 'Landed yesterday', model: 'sonnet', started: NOW - 90000, ended: NOW - 89000, verdict: 'partly' },
      { key: 'job:c', kind: 'job', state: 'done', title: 'close-off', started: NOW - 5000, ended: NOW - 4000 },
    ],
  },
}

test('the board shows the night on the phone, and a press answers a question', async ($, on) => {
  const posts: { url: string; body: string }[] = []
  // the queue carries no title or model for a ticket not started: the ticket list does
  const TICKETS = [
    { map: 'm/a', num: 2, title: 'Next one', tier: 'opus', repo: '/r', blocked_by: [], blocked_by_open: [] },
    { map: 'm/a', num: 8, title: 'Then this', tier: 'sonnet', repo: '/r', blocked_by: [], blocked_by_open: [] },
  ]
  on('command.register', () => ({ value: { command: 'sboard' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('http.fetch', (_, e) => {
    if (e.init?.method === 'POST') posts.push({ url: e.url, body: typeof e.init.body === 'string' ? e.init.body : '' })
    const text = e.init?.method === 'POST' ? '{"ok":true}' : e.url.endsWith('/api/tickets') ? JSON.stringify(TICKETS) : JSON.stringify(STATE)
    return { value: { status: 200, ok: true, headers: {}, text } }
  })

  await $.session.start({ cwd: '/', surface: 'mobile', isInteractive: true })
  const said = await $.command.run({ command: 'sboard', args: '1' } as Parameters<typeof $.command.run>[0])
  // the transcript gets the night too, for a screen that does not show the pane (the phone)
  expect(said.text).toContain('1 running · 3 queued · today 1 done, 2 fell short · 1 wait for review')
  // a queued job says what it waits for
  expect(said.text).toContain('→ job · starts at 09:00 · close-off')
  // the hub page's plan: 90 min a ticket while too few have finished, one at a time in a repo, so three in a row
  expect(said.text).toContain(`About 4 h 20 min left, until ${hm(NOW + 15600)}`)
  expect(said.text).toContain(`▶ Blast knife explodes once (sonnet · 10 min · ends ~${hm(NOW + 4800)})`)
  expect(said.text).toContain(`→ ~${hm(NOW + 4800)} opus · Next one`)
  // /sboard 1 lists one
  expect(said.text).not.toContain('Then this')
  expect(said.text).toContain('? Where do the sounds come from?')
  expect(said.text).toContain('✗ Ropes hold: no commit after abc')

  const ui = await $.ui.mount({ ...PANE, surface: 'mobile' })
  // the night is a picture on the phone; its words are for a reader that cannot see it
  const drawn = await ui.find({ type: 'Svg' })
  expect(String(drawn?.props.alt)).toBe(`About 4 h 20 min left, until ${hm(NOW + 15600)}. 2 queued, 1 working, 0 in checks, 0 waiting to land, 1 done. A: Blast knife explodes once`)
  // the app frames an interactive picture at 150 px high: a plain one fills the pane
  expect(drawn?.props.isInteractive).toBeUndefined()
  expect(String(drawn?.props.source)).toContain('<title>Next one: queued</title>')
  expect(await ui.find({ type: 'Text', text: /Where do the sounds come from/ })).toBeDefined()
  // an answered question, a run already seen and a run skipped for a closed ticket are left out
  expect(await ui.find({ type: 'Text', text: /Already answered/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /Already seen/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /Merged away/ })).toBeUndefined()
  // the stopped runs are one button until asked for
  expect(await ui.find({ type: 'Text', text: /Failed, not looked at/ })).toBeUndefined()
  await ui.press({ key: 'stopped' })
  expect(await ui.find({ type: 'Text', text: /Failed, not looked at \(1\)/ })).toBeDefined()

  await ui.press({ key: 'q1:A sound pack' })
  expect(posts.at(-1)).toEqual({ url: 'http://127.0.0.1:8765/api/answer', body: JSON.stringify({ qid: 'q1', answer: 'A sound pack', by: 'you' }) })
  await ui.press({ key: 'seen:m/a#3@' + String(NOW - 100) })
  expect(posts.at(-1)?.body).toBe(JSON.stringify({ key: 'm/a#3@' + String(NOW - 100) }))

  // with no number it lists 5; the second ticket starts once the first is done (one repo, one at a time)
  const all = await $.command.run({ command: 'sboard', args: '' } as Parameters<typeof $.command.run>[0])
  expect(all.text).toContain(`→ ~${hm(NOW + 10200)} sonnet · Then this`)

  // with a minus: the last ones that landed, newest first, cleared ones too, never a job; no next list
  const back = await $.command.run({ command: 'sboard', args: '-5' } as Parameters<typeof $.command.run>[0])
  const lines = (back.text ?? '').split('\n')
  expect(lines.filter(l => / · (Waits for review|Done tonight|Landed yesterday)/.test(l))).toEqual([
    `✓ ${hm(NOW - 30)} 20m · Done tonight`,
    `◐ ${hm(NOW - 60)} opus 14m · Waits for review`,
    `✓ ${hm(NOW - 89000)} sonnet 17m partly · Landed yesterday`,
  ])
    expect(lines.some(l => l.startsWith('→ ~'))).toBe(false)
  await ui.unmount()
})

test('a hub that cannot be reached says so', async ($, on) => {
  on('command.register', () => ({ value: { command: 'sboard' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('http.fetch', () => {
    throw new Error('connection refused')
  })
  await $.session.start({ cwd: '/', surface: 'mobile', isInteractive: true })
  await $.command.run({ command: 'sboard', args: '' } as Parameters<typeof $.command.run>[0])
  const ui = await $.ui.mount({ ...PANE, surface: 'mobile' })
  expect(await ui.find({ type: 'Text', text: /cannot reach the hub/ })).toBeDefined()
  await ui.unmount()
})

test('each /sboard sends the pictures of landed runs not sent yet, stills first, once', async ($, on) => {
  const sends: { files: string[]; caption?: string }[] = []
  const state = {
    now: NOW,
    queue: {
      items: [
        { key: 'm/a#7', kind: 'ticket', state: 'landed', title: 'Arms', model: 'opus', started: NOW - 900, run: '/runs/tonight' },
        { key: 'm/a#9', kind: 'ticket', state: 'done', title: 'No pictures', started: NOW - 2000, ended: NOW - 1500, run: '/runs/tonight' },
        { key: 'm/a#5', kind: 'ticket', state: 'done', title: 'Yesterday', started: NOW - 90000, ended: NOW - 89000, run: '/runs/old' },
      ],
    },
  }
  on('command.register', () => ({ value: { command: 'sboard' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('http.fetch', (_, e) => {
    const text = e.url.includes('/api/run?key=m%2Fa%235')
      ? JSON.stringify({ run: { pictures: ['old.png'] } })
      : e.url.includes('/api/run?key=m%2Fa%237')
      ? JSON.stringify({ run: { pictures: ['idle.mp4', 'still.png'] } })
      : e.url.includes('/api/run?') ? JSON.stringify({ run: { pictures: [] } })
      : e.url.endsWith('/api/tickets') ? '[]' : JSON.stringify(state)
    return { value: { status: 200, ok: true, headers: {}, text } }
  })
  on('tool.call', (_, e) => {
    if (e.tool === 'SendUserFile') sends.push({ files: [...(e as unknown as { files: string[] }).files], caption: (e as unknown as { caption?: string }).caption })
    return { result: {} }
  })
  await $.session.start({ cwd: '/', surface: 'mobile', isInteractive: true })
  const first = await $.command.run({ command: 'sboard', args: '' } as Parameters<typeof $.command.run>[0])
  expect(sends).toHaveLength(1)
  expect(sends[0]?.files).toEqual(['/runs/tonight/7-media/still.png', '/runs/tonight/7-media/idle.mp4'])
  expect(sends[0]?.caption).toContain('Arms')
  expect(first.text).toContain('📎 pictures of 1 run landed today below')
  const again = await $.command.run({ command: 'sboard', args: '' } as Parameters<typeof $.command.run>[0])
  expect(sends).toHaveLength(1)
  expect(again.text).not.toContain('📎')
})

const LIVE = {
  now: NOW,
  queue: {
    agents: ['personal'],
    items: [
      { key: 'm/a#1', state: 'checking', title: 'In its checks', started: NOW - 600 },
      { key: 'm/a#2', state: 'recheck', title: 'Built one', note: 'could not land yet: waits for Unity: m/a#1 is in its Unity stage', started: NOW - 900 },
      { key: 'm/a#3', state: 'queued', title: 'Held back', waits: { text: 'comes after m/a#2, which has not landed' } },
      { key: 'm/a#4', state: 'queued', title: 'Free to start' },
    ],
  },
}

test('the board opens by itself on a screen, and refreshes on a timer; a headless run does neither', async ($, on) => {
  let opens = 0
  let reads = 0
  let surfaces: string[] = []
  on('command.register', () => ({ value: { command: 'sboard' } }))
  on('session.surfaces', () => ({ value: surfaces }) as never)
  on('ui.open', () => { opens += 1; return { value: { isPlaced: true } } })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))
  on('http.fetch', (_, e) => {
    if (e.url.endsWith('/api/state')) reads += 1
    return { value: { status: 200, ok: true, headers: {}, text: e.url.endsWith('/api/tickets') ? '[]' : JSON.stringify(LIVE) } }
  })
  const clock = mock.clock(on)

  // a hub worker (`claude -p`): no screen, so nothing opens and the hub is not asked
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  await clock.advance(120_000)
  expect(opens).toBe(0)
  expect(reads).toBe(0)

  surfaces = ['desktop']
  await $.session.attach({ surface: 'desktop', clientId: 'd1' })
  await clock.advance(1)
  expect(opens).toBe(1)
  expect(reads).toBe(1)
  // the phone joining opens no second one
  await $.session.attach({ surface: 'mobile', clientId: 'p1' })
  await clock.advance(60_000)
  expect(opens).toBe(1)
  expect(reads).toBe(2)

  // the terminal draws no picture: it keeps the lists
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /1 running · 1 built, waiting to land · 2 queued/ })).toBeDefined()
  // a worker that ended has no forecast end
  expect((await ui.find({ type: 'Text', text: /^In its checks/ }))?.text).toBe('In its checks checking · 10 min')
  expect(await ui.find({ type: 'Text', text: /Built one waits for Unity: “In its checks” is in its Unity stage/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /comes after “Built one”, which has not landed Held back/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^\? Free to start/ })).toBeDefined()
  await ui.unmount()
})

test('a pane the person closed stays shut when another screen joins', async ($, on) => {
  let opens = 0
  on('command.register', () => ({ value: { command: 'sboard' } }))
  on('session.surfaces', () => ({ value: ['desktop'] }) as never)
  on('state.get', (_, e, next) => (e.key === 'closed' ? { value: { value: true, version: 1 } } : next(e)) as never)
  on('ui.open', () => { opens += 1; return { value: { isPlaced: true } } })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))
  const clock = mock.clock(on)
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  await $.session.attach({ surface: 'mobile', clientId: 'p2' })
  await clock.advance(60_000)
  expect(opens).toBe(0)
})

test('the picture draws a track per map, work first, names what holds a map, and escapes titles', () => {
  const items = [
    { key: 'p/held-map#1', state: 'queued', waits: { with: 'p/one-push#2', text: 'comes after it' } },
    { key: 'p/one-push#2', state: 'recheck' },
    { key: 'p/one-push#3', state: 'running', started: NOW - 1500 },
    { key: 'job:x', kind: 'job', state: 'queued' },
  ]
  const f = flowOf(items, new Map([['p/one-push', 4]]), key => `<${key}> & "co"`, NOW)
  expect(f.counts).toEqual({ queued: 1, work: 1, check: 0, wait: 1 })
  expect(f.tracks.map(t => [t.map, t.done, t.heldBy, t.mins])).toEqual([['p/one-push', 4, '', 25], ['p/held-map', 0, 'p/one-push', 0]])
  const svg = flowSvg(f, 4, false, 360)
  expect(svg).toContain('Waits for One push')
  expect(svg).toContain('&lt;p/one-push#3&gt; &amp; &quot;co&quot;: working')
  expect(svg).not.toContain('<p/')
  // it fills any panel: a stated width no panel reaches, the text size set by the drawn width
  expect(svg).toContain('width="4000"')
  expect(svg).toContain('viewBox="0 0 300 ')
  expect(flowSvg(f, 4, false, 1000)).toContain('viewBox="0 0 769 ')
  // a long queue stays inside the picture and under the engine's limit
  const many = Array.from({ length: 400 }, (_, k) => ({ key: `p/m${String(k % 40)}#${String(k)}`, state: 'queued' }))
  const big = flowSvg(flowOf(many, new Map(), key => key.repeat(12), NOW), 0, false, 360)
  expect(big.length).toBeLessThan(131072)
  expect(big).toContain('24 more maps')
})

test('the board is live: a change of the hub\'s state file shows a second later, with no request; no change draws nothing', async ($, on) => {
  let requests = 0
  let file = { at: 1, state: LIVE as unknown }
  let reads = 0
  on('command.register', () => ({ value: { command: 'sboard' } }))
  on('session.surfaces', () => ({ value: ['desktop'] }) as never)
  on('env.get', (_, e) => ({ value: e.name === 'HOME' ? '/me' : undefined }) as never)
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))
  on('fs.stat', (_, e) => {
    if (e.path !== '/me/.sb-hub/state.json') throw new Error(`asked for ${e.path}`)
    return { value: { kind: 'file', size: 10, mtimeMs: file.at, isLink: false } } as never
  })
  on('fs.read', () => { reads += 1; return { value: JSON.stringify(file.state) } as never })
  on('http.fetch', (_, e) => {
    requests += 1
    return { value: { status: 200, ok: true, headers: {}, text: e.url.endsWith('/api/tickets') ? '[]' : JSON.stringify(LIVE) } }
  })
  const clock = mock.clock(on)
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  await $.session.attach({ surface: 'desktop', clientId: 'd1' })
  await clock.advance(5_000)
  const asked = requests
  expect(reads).toBe(1)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(String((await ui.find({ type: 'Svg' }))?.props.alt)).toContain('0 working, 1 in checks')
  expect(await ui.find({ type: 'Button', text: /Refresh/ })).toBeUndefined()
  // every ticket and stage explains itself under the pointer
  expect(await ui.find({ type: 'Text', text: /^In its checks$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^Built, its checks run now$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^Built, but not landed yet/ })).toBeDefined()

  // the pane draws a tooltip in place: without a ground of its own the picture shows through it
  const cards = (await ui.findAll({ type: 'Box' })).filter(b => b.props.display === 'none')
  expect(cards.length).toBeGreaterThan(5)
  expect(cards.every(b => b.props.backgroundColor !== undefined && b.props.borderStyle !== undefined && typeof b.props.width === 'number')).toBe(true)

  const [first, ...rest] = LIVE.queue.items
  file = { at: 2, state: { ...LIVE, queue: { ...LIVE.queue, items: [{ ...first, state: 'running' }, ...rest] } } }
  await clock.advance(1_000)
  expect(String((await ui.find({ type: 'Svg' }))?.props.alt)).toContain('1 working, 0 in checks')
  expect(reads).toBe(2)
  expect(requests).toBe(asked)
  await ui.unmount()
})

test('a ticket that keeps starting over has no end, and the time left says at least', () => {
  const rows = [{ map: 'm/a', num: 2, title: 'Next one', tier: 'opus', repo: '/r', blocked_by: [], blocked_by_open: [] }]
  const step = (state: string, ago: number) => ({ state, at: NOW - ago * 60, try: 1, note: '' })
  const stages = [...[300, 200, 100].flatMap(m => [step('running', m), step('checking', m - 20), step('recheck', m - 21)]), step('running', 5)]
  const items = STATE.queue.items.map(i => (i.state === 'running' ? { ...i, stages } : i))
  const s = { ...STATE, queue: { ...STATE.queue, items } } as unknown as Parameters<typeof summarize>[0]
  const { flow } = summarize(s, new Map(), 5, 0, rows)
  expect(flow.eta.line).toMatch(/^At least .+ left: a ticket keeps starting over$/)
  expect(flow.tracks[0]?.left).toMatch(/^At least .+ left$/)
})

test('the time left: on the picture, per map and per ticket; none while the run stops or nothing is known', () => {
  const rows = [{ map: 'm/a', num: 2, title: 'Next one', tier: 'opus', repo: '/r', blocked_by: [], blocked_by_open: [] }, { map: 'm/a', num: 8, title: 'Then this', tier: 'sonnet', repo: '/r', blocked_by: [], blocked_by_open: [] }]
  const s = STATE as unknown as Parameters<typeof summarize>[0]
  const { flow } = summarize(s, new Map(), 5, 0, rows)
  expect(flow.eta).toEqual({ line: `About 4 h 20 min left, until ${hm(NOW + 15600)}`, more: ['A: 4 h 20 min', 'Jobs: 1 h 30 min'] })
  expect(flow.tracks[0]?.left).toBe(flow.eta.line)
  expect(flow.tracks[0]?.stops.map(x => x.when)).toEqual([`Lands about ${hm(NOW + 4800)}`, `Starts about ${hm(NOW + 4800)}, lands about ${hm(NOW + 10200)}`, `Starts about ${hm(NOW + 10200)}, lands about ${hm(NOW + 15600)}`])
  expect(flowSvg(flow, 1, false, 400)).toContain('About 4 h 20 min left')
  expect(summarize({ ...s, nights: [{ id: 'n1', state: 'stopping' }] }, new Map(), 5, 0, rows).flow.eta.line).toBe('')
  expect(summarize(s).flow.eta.line).toBe('')
})

test('a tooltip stays inside the pane, wherever its icon is', () => {
  // `font`: how much wider the app's text column is than the code column it counts the pane in
  for (const font of [0.9, 1, 1.07, 1.17]) for (const cols of [30, 60, 120]) for (let x = 0; x < cols; x += 1) {
    const { width, left } = cardAt(x, cols)
    expect(x + left * font >= 0 && x + (left + width) * font <= cols).toBe(true)
  }
})

test('the hover areas cover the picture: each row fills the width, each column the height', () => {
  const items = Array.from({ length: 60 }, (_, k) => ({ key: `p/m${String(k % 5)}#${String(k)}`, state: k % 7 === 0 ? 'running' : 'queued', started: NOW - 600 }))
  const near = (a: number, b: number): boolean => Math.abs(a - b) < 0.001
  for (const px of [300, 560, 1000]) {
    const { top, body, svg } = drawFlow(flowOf(items, new Map([['p/m1', 12]]), key => key, NOW), 12, false, px)
    const [, w, h] = /viewBox="0 0 (\d+) (\d+)"/.exec(svg) ?? []
    expect(near(top.reduce((n, b) => n + b.size, 0) + body.size, Number(h))).toBe(true)
    for (const bands of body.columns) {
      expect(near(bands.reduce((n, b) => n + b.size, 0), body.size)).toBe(true)
      for (const b of bands.filter(x => x.spots.length > 0)) expect(near(b.spots.reduce((n, s) => n + s.size, 0), Number(w) / body.columns.length)).toBe(true)
    }
  }
})
