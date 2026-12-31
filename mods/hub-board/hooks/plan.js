// Written by skills/sb/hub/packages/web/mod/bundle.ts from the hub page's plan.ts. Do not edit.
// src/lib/board.ts
/** A ticket's estimate when the queue's end is reckoned: 1.5 h. */
var ESTIMATE = 5400;
var tkey = (t) => `${t.map}#${String(t.num)}`;
/** A map's wayfinder project, as the hub names it: the folder prefix, else the name before a dash. */
function projOf(map) {
	const parts = map.split("/");
	return parts.length > 1 ? parts[0] ?? "" : map.split("-")[0] ?? "";
}
/** A path's last folder: the project of a session or a job. */
var folder = (path) => (path ?? "").split("/").filter(Boolean).pop() ?? "";
/** The accounts the queue runs on tonight. */
function poolOf(state) {
	const q = state.queue;
	return q.agents && q.agents.length > 0 ? [...q.agents] : q.agent !== null ? [q.agent] : [];
}
var blockerKeyOf = (t, b) => typeof b === "number" ? `${t.map}#${String(b)}` : /^[^[\]|#]+#\d+$/.test(b) ? b : null;
var blockersOf = (t) => t.blocked_by_open.map((b) => blockerKeyOf(t, b));
/** The keys of the open tickets `key` waits on; none when the ticket list does not have it. */
var openBlockers = (key, byKey) => {
	const t = byKey.get(key);
	return t === void 0 ? [] : blockersOf(t).filter((b) => b !== null);
};
function ticketIndex(tickets, state) {
	const items = state.queue.items;
	return {
		byKey: new Map(tickets.map((t) => [tkey(t), t])),
		live: new Set(items.filter((i) => i.state === "queued" || i.state === "running" || i.state === "checking" || i.state === "landing").map((i) => i.key)),
		doneKeys: new Set(items.filter((i) => i.kind === "ticket" && i.state === "done").map((i) => i.key)),
		order: new Map([...items.filter((i) => i.state === "running"), ...items.filter((i) => i.state === "queued")].map((i, n) => [i.key, n]))
	};
}
function itemProject(i, t) {
	if (i.kind === "job") return folder(i.project) || i.project;
	return projOf(t ? t.map : i.key.split("#")[0] ?? "");
}
/** Time left until an estimated end, in words: "2 h 10 min", "25 min", "under 1 min". */
function timeLeft(secs) {
	const min = Math.round(secs / 60);
	if (min < 1) return "under 1 min";
	const h = Math.floor(min / 60);
	return [h > 0 ? `${String(h)} h` : "", min % 60 > 0 ? `${String(min % 60)} min` : ""].filter(Boolean).join(" ");
}
/** The map a queue item belongs to, "" for a job. */
var itemMapKey = (i) => i.kind === "job" ? "" : i.key.replace(/#\d+$/, "");
// src/lib/now.ts
/** The tickets an item runs: a bundle's, else its own. */
var keysOf = (i) => i.kind === "ticket" && i.bundle !== void 0 ? i.bundle.keys : [i.key];
// src/lib/pace.ts
var tierOf = (model) => {
	const m = model ?? "";
	return m.includes("opus") ? "opus" : m.includes("haiku") || m.includes("hydrogen") ? "haiku" : "sonnet";
};
// src/lib/plan.ts
/** A worker or the hub's checks have it: what waits for it cannot start before it lands. */
var WORKING = [
	"running",
	"checking",
	"landing",
	"recheck"
];
var ENDED = [
	"landed",
	"done",
	"failed",
	"skipped"
];
var DAY = 86400;
/** Fewer finished tasks than this say nothing about the next one. */
var ENOUGH = 3;
/** What a task gets that has run longer than all before it. */
var OVER = 600;
/** A task whose run ended and went back to wait for its checks this many times has not got further each time. */
var STUCK = 3;
var median = (xs) => {
	const s = [...xs].sort((a, b) => a - b);
	const m = s.length >> 1;
	return s.length % 2 === 1 ? s[m] ?? 0 : ((s[m - 1] ?? 0) + (s[m] ?? 0)) / 2;
};
/** The first go that landed, else the one it is in now; null when its steps do not say. */
function goOf(i) {
	let began = null;
	let checks = null;
	let again = 0;
	let ran = false;
	for (const s of i.stages ?? []) {
		if (began !== null && (s.state === "landed" || s.state === "done")) return {
			began,
			checks,
			landed: s.at,
			again
		};
		if (ENDED.includes(s.state)) {
			began = checks = null;
			again = 0;
			ran = false;
		} else if (s.state === "running") {
			began ??= s.at;
			checks = null;
			ran = true;
		} else if (began !== null) {
			checks ??= s.at;
			if (ran && s.state === "recheck") {
				again += 1;
				ran = false;
			}
		}
	}
	return began === null ? null : {
		began,
		checks,
		landed: null,
		again
	};
}
var plausible = (secs, least) => secs >= least && secs < DAY;
/** How long a finished task took from its first worker to its landing; null when its steps do not say. */
function tookOf(i) {
	const go = goOf(i);
	if (go?.landed == null) return null;
	return plausible(go.landed - go.began, 60) ? go.landed - go.began : null;
}
/** The go a task is in now: the steps after its last landing or failure. */
function goNow(i) {
	const stages = i.stages ?? [];
	const from = stages.reduce((n, s, at) => ENDED.includes(s.state) ? at + 1 : n, 0);
	return goOf({
		...i,
		stages: stages.slice(from)
	});
}
/** The accounts' worker slots (2 for an account with a learned cost, else 1; never more than its own limit). */
var slotsOf = (state) => poolOf(state).map((n) => state.installed[n]).filter((e) => e !== void 0 && e.login !== "expired").reduce((n, e) => n + Math.min(e.max ?? 2, e.costs && Object.keys(e.costs).length > 0 ? 2 : 1), 0);
var isCloseOff = (i) => i.kind === "job" && i.close_off === true;
function runPlan(state, ix) {
	const { items } = state.queue;
	const byKey = ix?.byKey ?? /* @__PURE__ */ new Map();
	const repos = /* @__PURE__ */ new Map();
	for (const i of items) if (i.repo != null) repos.set(itemProject(i, byKey.get(i.key)), i.repo);
	const repoOf = (i) => {
		const project = itemProject(i, byKey.get(i.key));
		return i.repo ?? byKey.get(i.key)?.repo ?? repos.get(project) ?? project;
	};
	const sizeOf = (i) => tierOf(i.model ?? byKey.get(i.key)?.tier);
	const past = items.flatMap((i) => {
		const took = i.kind === "ticket" ? tookOf(i) : null;
		const go = goOf(i);
		const checks = go?.landed != null && go.checks !== null ? go.landed - go.checks : null;
		return took === null || (go?.again ?? 0) >= STUCK ? [] : [{
			took,
			checks,
			map: itemMapKey(i),
			repo: repoOf(i),
			size: sizeOf(i),
			at: i.landed_at ?? i.ended ?? 0
		}];
	}).sort((a, b) => a.at - b.at);
	/** How long tasks like it took: the whole of each (`took`), or its checks alone (`checks`). */
	const like = (i, part = "took") => {
		const timesOf = (ps) => ps.map((p) => p[part]).filter((t) => t !== null);
		if (i.kind === "ticket") {
			const [map, repo, size] = [
				itemMapKey(i),
				repoOf(i),
				sizeOf(i)
			];
			const own = past.filter((p) => p.map === map && p.size === size);
			if (own.length >= ENOUGH) return {
				times: timesOf(own),
				basis: "map"
			};
			const near = past.filter((p) => p.repo === repo);
			const same = near.filter((p) => p.size === size);
			const from = same.length >= ENOUGH ? same : near;
			if (from.length >= ENOUGH) return {
				times: timesOf(from.slice(-40)),
				basis: "project"
			};
		}
		return {
			times: [ESTIMATE],
			basis: "guess"
		};
	};
	const working = items.filter((i) => WORKING.includes(i.state));
	const queued = items.filter((i) => i.state === "queued" && !isCloseOff(i));
	const holder = new Map([...working, ...queued].flatMap((i) => keysOf(i).map((k) => [k, i])));
	const built = new Set(items.filter((i) => [
		"landed",
		"review",
		"done"
	].includes(i.state)).flatMap(keysOf));
	const waitsFor = (i) => {
		const own = keysOf(i);
		const named = own.flatMap((k) => openBlockers(k, byKey));
		if (i.waits?.kind === "after" && i.waits.with?.includes("#") === true) named.push(i.waits.with);
		return [...new Set(named)].filter((k) => !own.includes(k) && !built.has(k));
	};
	const lanes = /* @__PURE__ */ new Map();
	const lanesOf = (repo) => {
		const had = lanes.get(repo);
		if (had !== void 0) return had;
		const made = Array.from({ length: Math.max(1, state.queue.repos?.[repo]?.at_once ?? 1) }, () => state.now);
		lanes.set(repo, made);
		return made;
	};
	const slots = Array.from({ length: slotsOf(state) }, () => state.now);
	/** Takes the place that is free first until `end`. */
	const hold = (places, end) => {
		if (places.length > 0) places[places.indexOf(Math.min(...places))] = end;
	};
	const drafts = /* @__PURE__ */ new Map();
	/** Each queued task's last hold-up: the task whose landing let it start. */
	const freedBy = /* @__PURE__ */ new Map();
	for (const i of working) {
		const go = goNow(i);
		const start = Math.min(go?.began ?? i.started ?? state.now, state.now);
		const since = i.state !== "running" && go?.checks != null ? go.checks : null;
		const { times, basis } = like(i, since === null ? "took" : "checks");
		const gone = state.now - (since ?? start);
		const stuck = (go?.again ?? 0) >= STUCK;
		const longer = stuck ? [] : times.filter((t) => t > gone);
		const end = state.now + (longer.length > 0 ? median(longer) - gone : OVER);
		const takes = end - start;
		hold(lanesOf(repoOf(i)), end);
		hold(slots, end);
		drafts.set(i.key, {
			item: i,
			running: true,
			start,
			end,
			takes,
			basis,
			over: longer.length === 0,
			stuck,
			after: null
		});
	}
	const held = /* @__PURE__ */ new Map();
	let left = [...queued];
	while (left.length > 0) {
		let best = null;
		for (const i of left) {
			let ready = state.now;
			let after = null;
			let open = true;
			for (const k of waitsFor(i)) {
				const b = holder.get(k);
				if (b === void 0 || held.has(b.key)) {
					held.set(i.key, {
						item: i,
						by: k
					});
					open = false;
					break;
				}
				const d = drafts.get(b.key);
				if (d === void 0) open = false;
				else if (after === null || d.end > ready) [ready, after] = [Math.max(ready, d.end), b.key];
			}
			if (!open) continue;
			const start = Math.max(ready, Math.min(...lanesOf(repoOf(i))), slots.length > 0 ? Math.min(...slots) : 0);
			if (best === null || start < best.start) best = {
				item: i,
				start,
				after
			};
		}
		left = left.filter((i) => !held.has(i.key));
		if (best === null) {
			if (left.length > 0 && left.every((i) => waitsFor(i).every((k) => {
				const b = holder.get(k);
				return b !== void 0 && !held.has(b.key);
			}))) {
				for (const i of left) held.set(i.key, {
					item: i,
					by: waitsFor(i)[0] ?? ""
				});
				break;
			}
			continue;
		}
		const { item, start, after } = best;
		const { times, basis } = like(item);
		const takes = median(times);
		const freed = after !== null && drafts.get(after)?.end === start ? after : [...drafts.values()].find((d) => d.end === start)?.item.key ?? null;
		hold(lanesOf(repoOf(item)), start + takes);
		hold(slots, start + takes);
		drafts.set(item.key, {
			item,
			running: false,
			start,
			end: start + takes,
			takes,
			basis,
			over: false,
			stuck: false,
			after
		});
		if (freed !== null) freedBy.set(item.key, freed);
		left = left.filter((i) => i !== item);
	}
	const all = [...drafts.values()];
	const last = all.reduce((a, d) => a === null || d.end > a.end ? d : a, null);
	const decides = /* @__PURE__ */ new Set();
	for (let key = last?.item.key; key !== void 0 && !decides.has(key); key = freedBy.get(key)) decides.add(key);
	return {
		rows: all.map((d) => ({
			...d,
			decides: decides.has(d.item.key)
		})).sort((a, b) => Number(b.running) - Number(a.running) || a.start - b.start || a.end - b.end),
		held: [...held.values()],
		end: last?.end ?? 0
	};
}
/** When each map's last task should land, the latest map first; "" holds the jobs, which have no map. */
function mapEnds(plan) {
	const ends = /* @__PURE__ */ new Map();
	for (const r of plan.rows) ends.set(itemMapKey(r.item), Math.max(ends.get(itemMapKey(r.item)) ?? 0, r.end));
	return [...ends].map(([map, end]) => ({
		map,
		end
	})).sort((a, b) => b.end - a.end);
}
export { mapEnds, runPlan, ticketIndex, timeLeft };
