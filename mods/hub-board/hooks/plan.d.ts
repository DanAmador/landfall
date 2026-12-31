/** The parts of the hub page's plan the pane reads (plan.js, written by the hub's mod/bundle.ts). */
export type PlanRow = { item: { key: string }; running: boolean; start: number; end: number; over: boolean; stuck: boolean }
export type Plan = { rows: readonly PlanRow[]; held: readonly { item: { key: string }; by: string }[]; end: number }
export type Index = { readonly byKey: ReadonlyMap<string, unknown> }
export declare function ticketIndex(tickets: readonly unknown[], state: unknown): Index
export declare function runPlan(state: unknown, ix: Index | null): Plan
export declare function mapEnds(plan: Plan): readonly { map: string; end: number }[]
export declare function timeLeft(secs: number): string
