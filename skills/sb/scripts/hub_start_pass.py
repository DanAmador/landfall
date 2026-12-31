# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""One pass of the queue's starts (hub_sup_starts.Starts._start_pass): what could start by the last list of tickets, then,
on a list read fresh, which of it does, in what order and in which folder, and its launch once the hub's lock is free."""
from __future__ import annotations

import os
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection, Iterable, Mapping

if TYPE_CHECKING:
    from hub_sup_base import Item, RepoHold, Row
    from hub_supervisor import Supervisor

Place = tuple["str | None", "str | None", "list[str] | None"]  # a ticket's worktree, its branch, the paths it holds


def _note(item: Item, why: str) -> bool:
    """Say on the item why it waits; whether that changed it."""
    if item.get("note") == why:
        return False
    item["note"] = why
    return True


class Pass:
    """`look` (is there anything to start?), `plan` (mark what starts), `launch` (start it). `look` and `plan` hold the
    hub's lock while they read and write the queue; git, sbmap and the workers run outside it."""

    def __init__(self, sup: Supervisor, holds: Mapping[str, RepoHold],
                 fails: list[tuple[str | None, str, Exception]]) -> None:
        self.sup, self.hub, self.kinds = sup, sup.hub, sup.kinds
        self.holds, self.fails = holds, fails
        self.now = self.hub.now()
        self.project_errors: dict[str | None, str] = {}  # repo -> why none of its tickets can start, "" when they can
        self.free: set[str] = set()  # what `look` found: their time has come and an account has room for them
        self.tickets = False  # one of those is a ticket
        self.picks: list[tuple[Item, Row | None, str, dict[str, Any]]] = []  # what `plan` starts, for `launch`
        self.befores: dict[str, Item] = {}  # what goes back in the queue when its launch raises
        self.changed = False

    def project_error(self, repo: str | None) -> str:
        if repo not in self.project_errors:  # queued since the lock was let go
            self.project_errors[repo] = self.sup._project_error(repo)
        return self.project_errors[repo]

    def save(self) -> None:
        self.q["version"] += 1
        self.hub._save()

    # ---- the first look, on the list of tickets as last read ----

    def look(self) -> bool:
        """Note on each queued item why it waits; whether one of them could start now."""
        with self.hub._lock:
            rows_now = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            wanted = {(rows_now.get(i["key"]) or {}).get("repo") or i.get("repo")
                      for i in self.hub._data["queue"]["items"] if i["state"] == "queued" and i["kind"] == "ticket"}
        # a project file is read by a git command, and none runs under the lock api/state needs (ticket 241)
        self.project_errors.update({r: self.sup._project_error(r) for r in wanted})
        with self.hub._lock:
            self.q = q = self.hub._data["queue"]
            if q.get("stop_due"):
                self._past_stop()
                return False
            cached = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            self.load = self.sup._load([i for i in q["items"] if i["state"] == "running"])
            startable, noted = [], False
            for i in q["items"]:
                if i["state"] != "queued":
                    continue
                row = cached.get(i["key"])
                repo = (row or {}).get("repo") or i.get("repo")
                if self.holds and str(repo) in self.holds:  # its repo is held: it says why and does not start
                    noted |= _note(i, "waits: " + self.sup.hold_words(self.holds[str(repo)]))
                    continue
                try:  # one item that raises here never holds the others
                    can, why = self._could_by(i, row, repo)
                    if can:
                        startable.append(i)
                    if why is not None:
                        noted |= _note(i, why)
                except Exception as e:  # counted against its repo once the lock is free
                    self.fails.append((repo, i["key"], e))
            if noted:
                self.save()
            if q["paused"] or not startable:
                return False  # nothing could start: no need to read the tickets
            self.tickets = any(i["kind"] == "ticket" for i in startable)
            self.free = {i["key"] for i in startable}
        return True

    def _could_by(self, i: Item, row: Row | None, repo: str | None) -> tuple[bool, str | None]:
        """(whether `i` could start by its last read row, its new note or None to leave the one it has)."""
        if i["kind"] == "ticket" and (why := self.project_error(repo)):
            return False, why
        if self.hub._waits_start(i):  # no run is live: it waits for Start
            return False, None
        if (i.get("not_before") or 0) > self.now:  # a timed job: never before its time
            return False, "waits until {}".format(hub_usage._hm(i["not_before"]))
        left = hub_base.landing_left(self.q["items"], i)
        if left:
            return False, "waits: until the landing of {} has ended".format(", ".join(left))
        name, _, why = self.sup._pick(self.q, i, row, self.load, self.now)
        if why and not name:  # the owner reads why it waits
            return False, str(why)
        # what it waited for went, or it is only busy now: the reason goes
        return bool(name), "" if str(i.get("note") or "").startswith("waits: ") else None

    def _past_stop(self) -> None:
        """The stop timer fired; also what waits for an agent's reset ends."""
        q = self.q
        waiting = [i for i in q["items"] if i["state"] == "queued"]
        for i in waiting:
            i.update(state="skipped", note="past the stop time", ended=self.now)
        night = self.hub._night_live()
        if waiting and night:
            night["stop_time"] = True
        ended = not any(i["state"] in hub_base.BUSY for i in q["items"])
        if ended:  # the night is over: tomorrow's items are not skipped at once
            q.pop("stop_due", None)
        if waiting or ended:
            self.save()

    # ---- what starts, on a list read fresh ----

    def plan(self) -> None:
        """Mark what starts now `running`, on the tickets re-read just before: the vault may have changed."""
        rows = self.hub._fresh_tickets() if self.tickets else []
        if rows is None:
            return
        self.rows: list[dict[str, Any]] = rows
        self.by = by = {sbqueue.key(t): t for t in rows}
        self.minutes, self.typical = self.sup._built()
        # the hub's own claim left by a release that failed is no claim against its own queued item
        self.mine = {k: ({**t, "status": "open", "claimed_by": None} if hub_run._hub_holds(t) else t)
                     for k, t in by.items()}
        self.known = self.sup._parallel_now([t.get("repo") for t in rows])
        for r in {by[k].get("repo") for k in self.free if k in by} - self.project_errors.keys():  # its map moved to another repo
            self.project_errors[r] = self.sup._project_error(r)
        self.restarts = self.sup.runner.rebuild.first()  # nothing starts that a waiting restart of the hub would then wait for
        with self.hub._lock:
            self.q = q = self.hub._data["queue"]
            if q["paused"]:
                return
            self.live = self.hub._live_keys()
            self.hub._sync_maps(q)
            self.sup._wave_pass(q["items"], self.mine, rows)
            self._skip_stuck()
            self._take_stock()
            self._in_order()
            for bundled, name, k, why in self.split:  # after its bundle, each as a single item, judged at the next pass
                q["items"].insert(q["items"].index(bundled) + 1, self.sup._single(bundled, k, "queued", why, name=name))
                self.changed = True
            if self.changed:
                self.save()

    def _tool_held(self, k: str, repo: str | None) -> bool:
        """Its repo's tool does not answer and the ticket it waits on did not really fail."""
        items = self.q["items"]
        if not self.kinds.down(self.q, repo):
            return False
        root, why = sbqueue.stuck_on(k, self.mine, self.live, items)
        return why != "failed" or self.kinds.unreached(next((i.get("note") for i in items if i["key"] == root), ""))

    def _paused_held(self, k: str) -> bool:
        """It waits on a ticket of a paused map: it waits until the map is reopened."""
        root = sbqueue.stuck_on(k, self.mine, self.live, self.q["items"])[0]
        return bool((self.mine.get(root) or {}).get("map_paused"))

    def _skip_stuck(self) -> None:
        """No map waits for another (ticket 209): the list is in map order, so of two tickets that could start the
        earlier map's goes first. A map with no work and nothing to start is stuck, and what is left of it is skipped
        naming the ticket it is stuck on. A map whose landing could not be backed out waits whole and is not judged
        (ticket 192)."""
        q, by = self.q, self.by
        cached = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
        stuck = sbqueue.stuck_maps(hub_undo.undo_free(q, q["items"]), self.mine, self.live)
        for k in [k for ks in stuck.values() for k in ks]:
            root, why = sbqueue.stuck_on(k, self.mine, self.live, q["items"])
            item = next(i for i in q["items"] if i["key"] == k)
            if self._paused_held(k) or self._tool_held(k, (cached.get(k) or {}).get("repo") or item.get("repo")):
                continue  # its repo's tool does not answer, or its blocker is paused: it waits, it is not stuck
            title = (by.get(root) or {}).get("title") or next(
                (i.get("title") for i in q["items"] if i["key"] == root and i.get("title")), "")
            note = ("blocked: after {} ({}, {}): the map is stuck on it".format(title or root, root, why)
                    if root != k else "the map is stuck on {}{} ({})".format(root, " " + title if title else "", why))
            item.update(state="skipped", ended=self.now, note=note, **({"title": by[k]["title"]} if k in by else {}))
            self.changed = True
        if stuck:
            self.hub._sync_maps(q)

    def _take_stock(self) -> None:
        """What runs and what holds what, as this pass finds it; each start then adds to it."""
        items, by = self.q["items"], self.by
        # not judged yet: no longer holds anything, but a research or gate ticket holds until judged
        self.landed = {i["key"] for i in items if sbqueue.frees_next(i, by.get(i["key"]))}  # a wave member waits for its own review first (ticket 275)
        self.held_at = {i["key"]: i for i in items if i.get("wave_held")}
        self.load = self.sup._load([i for i in items if i["state"] == "running"])
        self.par: dict[str | None, int] = {}
        self.busy: dict[str | None, list[Any]] = {}  # repo -> the paths of each worktree ticket running in it; None for one in the checkout itself
        self.aside: dict[str | None, int] = {}  # repo -> those a merge fixer has now: their files stay taken, their place is free (ticket 344)
        self.first = self.sup._retry_first(items, by)
        # one being checked or landed still holds its repo: its checks may run in the checkout itself
        for i in [i for i in items if i["state"] in hub_base.BUSY]:  # a layer ticket holds its repo against every ticket outside the stack (None)
            self.busy.setdefault(i.get("repo"), []).append(
                hub_git.claim_paths(i.get("repo"), hub_git.held_paths(by.get(i["key"]), i.get("paths")))
                if i.get("tree") and not i.get("layer") else None)
            if i["key"] in self.sup.fixing:
                self.aside[i.get("repo")] = self.aside.get(i.get("repo"), 0) + 1
        self.split: list[tuple[Item, str, str, str]] = []  # (bundle item, its name, key, why): a bundle's ticket that cannot run with it goes back alone
        self.begun = {i["key"] for i in items if i["state"] == "queued" and sbqueue.begun(i, by.get(i["key"]), items, by)}
        self.full: Collection[str | None] = self.sup._stage_full(items, by)

    def _in_order(self) -> None:
        """Start what can start. Who goes first (ticket 377): what is begun already; then, for each free builder, the
        repo furthest below its share of the building time, of those with something that can start; inside a repo the
        list's own order."""
        q, minutes = self.q, self.minutes
        line = [i for i in q["items"] if i["state"] == "queued" and (i.get("not_before") or 0) <= self.now
                and not self.hub._waits_start(i)]
        lanes: dict[str | None, list[Item]] = {}
        for item in line:
            if item["key"] in self.begun:
                if self._attempt(item) and not item.get("integrate_only"):
                    repo = str(self._repo_at(item))
                    minutes[repo] = minutes.get(repo, 0.0) + self.typical
            else:
                lanes.setdefault(self._repo_at(item), []).append(item)
        rest: list[Item] = []  # what cannot start in this pass: a start only takes room, so none is asked twice
        while True:
            for repo, lane in list(lanes.items()):
                while lane and not self._could(lane[0]):
                    rest.append(lane.pop(0))
                if not lane:
                    del lanes[repo]
            if not lanes:
                break
            shares = sbqueue.shares_of([str(r) for r in lanes], q.get("shares"), lambda r: self.kinds.of(r).stage(r))
            behind = sbqueue.furthest_behind(shares, minutes)
            if self._attempt(next(lane for r, lane in lanes.items() if str(r) == behind).pop(0)):
                minutes[behind] = minutes.get(behind, 0.0) + self.typical  # so one pass does not give it every builder
        place = {i["key"]: n for n, i in enumerate(line)}
        for item in sorted(rest, key=lambda i: place[i["key"]]):
            self._attempt(item)  # it starts nothing: one that is no longer open, or not ready, leaves the line and says so

    # ---- one item: may it start, and where ----

    def _repo_at(self, item: Item) -> str | None:
        return (self.by.get(item["key"]) or {}).get("repo") or item.get("repo")

    def _parallel(self, repo: str | None) -> int:
        """How many tickets may run at once in `repo`."""
        if repo not in self.par:
            self.par[repo] = self.known[repo] if repo in self.known else (
                hub_git.parallel_of(repo) if repo and hub_providers.usable_project(repo) else 1)
        return self.par[repo]

    def _room(self, repo: str | None, paths: Iterable[str] | None) -> bool:
        """A repo is free, or runs worktree tickets none of whose paths meet these."""
        b = self.busy.get(repo) or []
        n = self._parallel(repo)  # one at a time may run in the checkout itself, where the fixed one lands: it waits
        return not b or (n > len(b) - (self.aside.get(repo, 0) if n > 1 else 0) and None not in b
                         and not any(hub_git.paths_overlap(hub_git.claim_paths(repo, paths), x) for x in b))

    def _goes(self, key: str | None) -> bool:
        """This queued retry can start in this pass."""
        q = self.q
        r = next((i for i in q["items"] if i["key"] == key and i["state"] == "queued"), None)
        t = self.by.get(str(key))
        if r is None or t is None or key not in self.free or hub_git.parked_hold(q["items"], str(key), t.get("paths")) \
                or hub_undo.undo_hold(q, t.get("repo"), str(key), t.get("paths")):
            return False
        return not self.sup._layer_hold(t, q["items"], self.by) if sbqueue.layer_of(t) else self._room(
            t.get("repo"), hub_git.bundle_paths(r, t, self.by))

    def _take(self, name: str, need: float) -> None:
        """What this pass started counts against its agent at once."""
        l = self.load.setdefault(name, [0, 0.0])
        l[0] += 1
        l[1] += need

    def _gate(self, item: Item) -> tuple[Row | None, str | None, str, dict[str, Any], float] | None:
        """(its row, its repo, its agent, the agent's entry, its need), or None while anything but its own row holds it."""
        q, by = self.q, self.by
        at = item.get("repo") or (by.get(item["key"]) or {}).get("repo")
        if self.holds and str(at) in self.holds:
            return None  # its repo is held (ticket 223): nothing new starts there until Retry or a restart
        if self.restarts and (item.get("integrate_only") or self.sup.runner.rebuild.mine(at or os.sep)):
            return None  # the hub restarts first
        if item["kind"] == "job":
            if self.busy.get(item.get("repo")) or hub_base.landing_left(q["items"], item):
                return None
            name, inst, need = self.sup._pick(q, item, None, self.load, self.now)
            if name is None:
                if item.get("resume"):  # its last try's work is in the tree: nothing else goes first
                    self.busy.setdefault(item.get("repo"), []).append(None)
                return None
            return None, item.get("repo"), name, inst or {}, need
        t = by.get(item["key"])
        repo = self._repo_at(item)
        if (why := self.project_error(repo)):
            self.changed |= _note(item, why)
            return None
        if t is not None and hub_git.parked_hold(q["items"], item["key"], t.get("paths")):
            return None  # its files meet a parked ticket's unlanded work: it waits for that one, and only it does
        if ((q.get("builds") or {}).get(str(repo)) or {}).get("held"):
            return None  # its repo's build is broken outside any ticket: nothing new starts on it
        if hub_undo.undo_hold(q, repo or "", item["key"], t.get("paths") if t is not None else None):
            return None  # its map's landing, or one its paths touch, could not be backed out: it waits for you
        if self.sup._pass_down(q, item, repo):
            return None  # a pass on main is an integrator: none starts while the repo's tool does not answer
        if self.sup._after_retry(self.first.get(repo), self._goes(self.first.get(repo)), item, by):
            return None  # a failed ticket its map waits on goes again before anything else of its repo
        if repo in self.full and item["key"] not in self.begun:
            return None  # enough of its repo is built and waits for its stage: nothing new is built there
        if t is not None and sbqueue.layer_of(t):
            if self.sup._layer_hold(t, q["items"], by):
                return None  # a lower layer first, another layer at work, or its layer's limit
        elif t is not None and not self._room(t.get("repo"), hub_git.bundle_paths(item, t, by)):
            return None  # its repo is busy: it is not about to start, so it is not judged yet
        name, inst, need = self.sup._pick(q, item, t, self.load, self.now)
        if name is None:
            if item.get("resume") and t is not None and not item.get("tree"):
                self.busy.setdefault(t.get("repo"), []).append(None)  # its last try's work is in the checkout
            return None  # no agent has room for it now (the first pass noted why)
        return t, repo, name, inst or {}, need

    def _unfit(self, item: Item, t: Row, repo: str | None) -> tuple[str, bool]:
        """(why its own row keeps it from running, whether that only makes it wait), or ("", False)."""
        state, reason = sbqueue.classify(self.mine[item["key"]], self.live, self.rows)
        if state != "ready":  # blocked while the map waits for its repo's tool: nothing is skipped
            return "{}: {}".format(state, reason), state == "blocked" and (
                self._paused_held(item["key"]) or self._tool_held(item["key"], repo))
        if not hub_providers.usable_project(t.get("repo")):
            return "its map's repo is not a folder here: {}".format(t.get("repo") or "none"), False
        if any(k not in self.landed or sbqueue.unlanded(self.held_at.get(k) or {}, item["key"])
               for k in (sbqueue._blocker_key(t, b, self.rows) for b in t["blocked_by_open"])):
            return "a blocker is queued ahead of it", True  # it waits for it (one that landed does not hold it)
        return "", False

    def _could(self, item: Item) -> bool:
        """It can start now; one that raises is counted when it is tried."""
        try:
            got = self._gate(item)
            return got is not None and (item["kind"] == "job" or got[0] is not None
                                        and not self._unfit(item, got[0], got[1])[0])
        except Exception:
            return False

    def _attempt(self, item: Item) -> bool:
        """One item that raises here never holds the others, nor another repo."""
        before = self.befores[item["key"]] = dict(item)
        try:
            return self._begin(item)
        except Exception as e:  # counted against its repo once the lock is free
            self.fails.append((before.get("repo") or (self.by.get(before["key"]) or {}).get("repo"), before["key"], e))
            return False

    def _begin(self, item: Item) -> bool:
        """Mark `item` running when nothing holds it, or skip it when its ticket can no longer run."""
        got = self._gate(item)
        if got is None:
            return False
        t, repo, name, inst, need = got
        if item["kind"] == "job":
            item.update(state="running", runner=name, started=self.now, ended=None, note="starting", **self.sup._fell_of(item))
            self._begun(item, None, item.get("repo"), None, name, inst, need)
            return True
        if t is None:
            gone, why = hub_run.closed_note(item["key"])
            item.update(state="skipped", note="no longer open: " + (why or "resolved or out of scope since it was queued"),
                        ended=self.now, **({"title": gone} if gone else {}))
            self.changed = True
            return False
        skip, waits = self._unfit(item, t, repo)
        if skip:
            if not waits:
                item.update(state="skipped", note=skip, ended=self.now, title=t["title"])
                self.changed = True
            return False
        members = self._members(item)
        model = item.get("model") or (max((m.get("tier") or "sonnet" for m in members), key=hub_usage._tier_rank)
                                      if members else t.get("tier")) or "sonnet"
        layer = sbqueue.layer_of(t)
        tree, branch, paths = self._place(item, t, members, inst)
        item.pop("failed_on", None)  # it kept this one try off that computer
        item.update(state="running", runner=name, machine=self.sup.places.get(item["key"]), repo=t["repo"], map=t["map"],
                    title=t["title"], model=model, started=self.now, ended=None, note="starting", **self.sup._fell_of(item),
                    tree=tree, branch=branch, paths=paths, layer=layer, **hub_run.frozen_of(t))
        self._begun(item, {**t, "members": members} if members else t, t["repo"],
                    hub_git.held_paths(t, paths) if tree and not layer else None, name, inst, need)
        return True

    def _begun(self, item: Item, t: Row | None, repo: str | None, holds: Any, name: str, inst: Mapping[str, Any],
               need: float) -> None:
        """`item` starts: its agent and its repo's files are taken for the rest of this pass."""
        self._take(name, need)
        self.busy.setdefault(repo, []).append(holds)
        self.picks.append((dict(item), t, name, dict(inst)))
        self.changed = True

    def _members(self, item: Item) -> list[Any] | None:
        """A bundle's tickets that run now: each mate is judged now, as the lead was, and one that cannot run goes alone.
        None when it is no bundle, or no longer one."""
        if not item.get("bundle"):
            return None
        members, apart = self.sup._bundle_ready(item, self.by, self.mine, self.live, self.landed, self.rows)
        self.split.extend((item, item["bundle"]["name"], k, why) for k, why in apart)
        if len(members) < 2:
            item.pop("bundle", None)
            return None
        item["bundle"] = {"name": item["bundle"]["name"], "keys": [sbqueue.key(m) for m in members]}
        return members

    def _place(self, item: Item, t: Row, members: list[Any] | None, inst: Mapping[str, Any]) -> Place:
        """Where it runs: a worktree with its branch and the paths it holds, or (None, None, None), the checkout itself."""
        if members:  # a bundle runs in a worktree of its own; each ticket lands from its own one (ticket 117)
            tree, branch = hub_git.bundle_tree(self.hub.home, t)
            return tree, branch, hub_git.bundle_paths(item, t, self.by)
        if not self._own_tree(item, t, inst):
            return None, None, None
        tree, branch = ((item["tree"], item["branch"]) if item.get("tree") and item.get("branch")
                        else hub_git.tree_of(self.hub.home, t["repo"], t["map"], t["num"]))
        prior = next((i for i in self.q["items"] if i["key"] == self.sup._wave_before(item) and i["state"] == "landed"
                      and i.get("wave_held") and i.get("tree")), None) if item.get("wave") else None
        if prior:  # a wave member's first try starts from the tip of the ticket before it
            item["wave_after"] = prior["tree"]
        return tree, branch, list(t.get("paths") or [])

    def _own_tree(self, item: Item, t: Row, inst: Mapping[str, Any]) -> bool:
        """Whether this ticket runs in a worktree of its own."""
        if sbqueue.layer_of(t) or item.get("wave") or self._parallel(t["repo"]) > 1 \
                or self.kinds.of(t["repo"]).stage(t["repo"]) or item.get("from_chat"):  # a chat's work: it goes on from it
            return True
        if item.get("branch") and Path(str(item.get("tree") or "/dev/null")).is_dir() and (
                item.get("finish") or item.get("resume") or item.get("tries") or item.get("asks")):
            return True  # sent on with Finish it, or a later try: its worktree holds the work so far (its other computer may be off by now)
        if item.get("from_bundle") and item.get("tree") and item.get("branch"):
            return True  # a bundle's ticket that failed goes on from its commit
        # a sandboxed agy worker's checkout .git is read-only, and another computer runs a worktree only (hub_relay)
        return bool(hub_agents.driver_for(inst).needs_worktree(inst) or self.sup.places.get(item["key"]))

    # ---- the launches, with the hub's lock free ----

    def launch(self) -> None:
        for item, t, name, inst in self.picks:
            if t is not None and item.get("integrate_only"):  # choosing its Unity takes minutes: never in the tick
                self.sup._off_tick(item["key"], item.get("repo"), "start", partial(self.sup._launch, item, t, name, inst),
                                   partial(self._crashed_aside, item, t, name), turn=False)
                continue
            try:
                if t is None:
                    self.sup._launch_job(item, name, inst)
                else:
                    self.sup._launch(item, t, name, inst)
            except Exception as e:  # one item that cannot start never holds the rest (the night of 2026-12-03)
                if self.sup._launch_crashed(item, t, name, e, self.befores.get(item["key"])):
                    self.fails.append((item.get("repo"), item["key"], e))

    def _crashed_aside(self, item: Item, t: Row, name: str, e: Exception) -> None:
        """A launch on its own thread raised: the pass that made it is over, so its repo is told here."""
        if self.sup._launch_crashed(item, t, name, e, self.befores.get(item["key"])):
            self.sup._repo_failed(item.get("repo"), "start", e, item["key"])


# Used only once the hub runs, never while this file loads (see hub_supervisor.py's foot).
import hub_agents  # noqa: E402
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import hub_providers  # noqa: E402
import hub_run  # noqa: E402
import hub_undo  # noqa: E402
import hub_usage  # noqa: E402
import sbqueue  # noqa: E402
