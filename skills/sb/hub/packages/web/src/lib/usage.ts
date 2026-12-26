/**
 * The last three days of five-hour limits, account by account, on one clock: how full each got before it reset, and how
 * much of the time an agent worked while tickets waited. The hub records the windows (hub_window.py).
 */
import type { UsageWindow, WindowUse } from "@sb-hub/contract";
import { WINDOW } from "./pace.ts";

const DAYS = 3;

/** One window in its place: `left` and `width` are shares of the three days. */
export interface Slot {
  readonly window: UsageWindow;
  readonly left: number;
  readonly width: number;
}

export interface Usage {
  readonly from: number;
  readonly to: number;
  /** How many days that is, for the title: three, or fewer while the hub's record is younger. */
  readonly count: number;
  readonly rows: readonly { readonly name: string; readonly slots: readonly Slot[] }[];
  /** Hours an agent ran over hours with work to do; null when there was none. */
  readonly busy: number | null;
  readonly busyHours: number;
  readonly workHours: number;
  /** The average limit used in the windows that have ended: what was left in them is gone. Null with none. */
  readonly spent: number | null;
  /** The midnights in between, for the day marks. */
  readonly days: readonly { readonly at: number; readonly left: number }[];
}

/** Null when nothing ran in them. `order`: the accounts as the page lists them; one that is not in it comes last. */
export function usageOf3Days(use: WindowUse, now: number, order: readonly string[] = []): Usage | null {
  const worked = (w: UsageWindow): boolean => w.end > now - DAYS * 86400 && (w.queued_h > 0 || w.used > 0);
  // an account that had nothing to do is left out: its one old window would only stretch the clock
  const accounts = use.accounts.filter((a) => a.windows.some((w) => worked(w) && w.queued_h > 0));
  const all = accounts.flatMap((a) => a.windows.filter(worked));
  if (all.length === 0) return null;
  const to = Math.max(now, ...all.map((w) => w.end)); // the running window is shown whole
  const from = Math.max(to - DAYS * 86400, Math.min(...all.map((w) => w.end)) - WINDOW);
  const place = (t: number): number => (t - from) / (to - from);
  const rank = (name: string): number => (order.includes(name) ? order.indexOf(name) : order.length);
  const rows = [...accounts]
    .sort((a, b) => rank(a.name) - rank(b.name))
    .map((a) => ({
      name: a.name,
      slots: a.windows.filter((w) => w.end > from + 60).map((window) => {
        const left = Math.max(0, place(window.end - WINDOW));
        return { window, left, width: place(window.end) - left };
      }),
    }))
    .filter((r) => r.slots.length > 0);
  const shown = rows.flatMap((r) => r.slots.map((s) => s.window));
  const busyHours = shown.reduce((n, w) => n + w.busy_h, 0);
  const workHours = shown.reduce((n, w) => n + w.queued_h, 0);
  const ended = shown.filter((w) => !w.current && w.queued_h > 0);
  const days: { at: number; left: number }[] = [];
  const day = new Date(from * 1000);
  day.setHours(24, 0, 0, 0);
  for (; day.getTime() / 1000 < to; day.setDate(day.getDate() + 1)) days.push({ at: day.getTime() / 1000, left: place(day.getTime() / 1000) });
  return {
    from, to, rows, count: Math.ceil((to - from) / 86400 - 0.01), busyHours, workHours, days,
    busy: workHours > 0 ? busyHours / workHours : null,
    spent: ended.length > 0 ? ended.reduce((n, w) => n + Math.min(1, w.used), 0) / ended.length : null,
  };
}
