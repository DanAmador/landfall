/** A run on the board: its key, its title and what to say beside it; `media`, a landed run's pictures folder. */
export type Row = { key: string; title: string; detail: string; seen?: string; media?: string; at?: number }

/** An open question the hub holds, answered from the pane. */
export type Ask = { id: string; text: string; options: string[]; fallback: string; left: number }

/** One ticket on a map's track. */
/** `when` says when it should start or land, "" when that is not known. */
export type Stop = { title: string; state: 'work' | 'check' | 'wait' | 'queued'; when: string }
/** One map's line on the picture: how many are done tonight, its open tickets, and the one worked on now. */
export type Track = { map: string; done: number; stops: Stop[]; now: string; mins: number; heldBy: string; left: string }
/** The time the whole run has left, by the hub page's own plan: the line ("" for none) and what its tooltip adds. */
export type Eta = { line: string; more: string[] }
/** The picture's data: tickets per stage and a track per map. */
export type Flow = { counts: { queued: number; work: number; check: number; wait: number }; tracks: Track[]; eta: Eta }

/** What the pane shows: the hub's state cut down to what a phone reads. */
export type Board = {
  /** When it was read (seconds); 0 before the first read. */
  at: number
  /** Why the last read failed, or "" when it worked. */
  error: string
  paused: boolean
  flow: Flow
  running: Row[]
  /** Built and not landed yet, each with what it waits for in `detail`. */
  waiting: Row[]
  /** The next tickets in queue order, each with its forecast start and model in `detail`. */
  upcoming: Row[]
  /** The last tickets that landed, newest first: `detail` is a mark (✓ judged, ◐ waits for review), time, model, minutes. */
  history: Row[]
  /** The last 20 that landed, for sending their pictures. */
  recent: Row[]
  landed: number
  /** Everything queued, jobs included. */
  next: number
  done: number
  /** Today's runs from midnight, from the queue: done, and failed or skipped (not those whose ticket closed). */
  today: number
  short: number
  failed: Row[]
  questions: Ask[]
}

declare module 'claude-code' {
  interface PluginState {
    'hub-board': { board: Shaped<Board>; sent: Shaped<string[]>; closed: boolean; stopped: boolean }
  }
}
