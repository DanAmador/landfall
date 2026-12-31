# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Starting the next tickets: what may start now, on which account and computer, and why the rest wait.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import traceback
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping, NotRequired, Sequence, TypedDict


if TYPE_CHECKING:
    from hub_sup_reviews import Reviews as Below  # the parts under this one, for the type check only
else:
    Below = object  # Supervisor puts the parts together

# item["waits"] (_set_waits): what a queued item waits for
Waits = TypedDict("Waits", {"kind": str, "with": str | None, "text": str})


class RepoRoom(TypedDict):
    """queue["repos"][repo] (_set_waits): how many run at once there, run now, and could run side by side. `auto`: the
    repo sets no number (hub_git.PARALLEL_AUTO), and `at_once` is what its tickets' files let run at once now."""
    auto: NotRequired[bool]
    at_once: int
    running: int
    side_by_side: int


def _ran_on(name: str, model: str | None, item: Mapping[str, Any]) -> str:
    """An item's note while it runs; one that fell back from its pinned account says why."""
    if item.get("fell"):
        return "on {} ({}): {} (pinned)".format(name, model, item["fell"])
    return "running on {} ({})".format(name, model)


def _reason(waits: Mapping[str, Any] | None) -> tuple[Any, ...] | None:
    """What a queued item waits on, for the record: a usage share creeping up is the same reason."""
    return None if not waits else (waits.get("kind"), waits.get("with"), re.sub(r"\d+%", "%", str(waits.get("text"))))


STAGE_WAITING = 2  # this many built tickets or bundles of a repo waiting for its stage hold back new work there


class Starts(Below):
    """Starting the next tickets: what may start now, on which account and computer, and why the rest wait."""

    def _skips(self, name: str, there: Mapping[str, Any] | None, off: Iterable[str]) -> str:
        """Why an account set for a repo is not among those a ticket of it can go to now."""
        inst = self.hub._data["installed"].get(name)
        if inst is None:
            return "{} is not an installed agent".format(name)
        if inst.get("hidden"):
            return "{} is hidden".format(name)
        if name in off:
            return "its last try on {} left its work unsaved".format(name)
        if there and name not in (there.get("accounts") or ()):
            return "{} is not signed in on {}".format(name, there["name"])
        if there and (why := hub_relay.held(there["name"], name)):
            return why
        return "{} is not one of the run's accounts".format(name)

    def _pick(self, q: Mapping[str, Any], item: Item, t: Row | None, load: Mapping[str, Sequence[float]],
              now: float) -> tuple[str | None, dict[str, Any] | None, Any]:  # Any: the need (float) with an agent, else why (str)
        """(agent, its entry, need) for the agent the item fits on with the most 5-hour usage remaining (ties:
        soonest 5-hour reset, then soonest weekly reset, then pool order),
        or (None, None, why): why is a note naming each agent's use and reset when usage alone stops it,
        empty when an agent is only busy. An item's pinned account is tried first and always: it waits while that
        account is only busy or short of room for the item, and falls back to the rest of the pool (the reason is
        kept in self.fell for the start note) only when the account is gone, signed out, at a limit or past a usage gate.
        A repo's own accounts (queue["repo_agents"], ticket 371) narrow the pool for its tickets, never a pin, a job or
        a pass on main; when none of them can take the ticket, why names them.
        Which computer it runs on is chosen here too, kept in self.places until its start puts it on the item (`machine`)."""
        model = item.get("model") if item.get("tries") or item["kind"] == "job" else item.get("model") or (t or {}).get("tier")
        names = hub_usage.pool(q)
        pin = item.get("agent")
        repo = item.get("repo") or (t or {}).get("repo")
        own = [] if item["kind"] == "job" or item.get("integrate_only") else (q.get("repo_agents") or {}).get(str(repo)) or []
        self.fell.pop(item["key"], None)
        self.places[item["key"]] = None
        if item.get("integrate_only"):  # a pass on main is an integrator: only an agent that can run one (ticket 257)
            names = [n for n in names if hub_agents.can_integrate(self.hub._data["installed"].get(n))]
            if pin and pin not in names:
                pin = None
            if not names:
                name = self.kinds.of(repo).name
                return None, None, "not played in {} ({}): it waits for an integrator, and no agent here can run " \
                    "one".format(name, item.get("unplayed") or "a {} pass".format(name))
        there = None if item["kind"] == "job" or item.get("integrate_only") else hub_relay.machine_for(
            self.hub.home, repo)
        if there:  # its project runs on another computer: only the accounts signed in on it, and only while it answers
            if not hub_relay.answers(there):
                return None, None, "waits: {} does not answer (is it on, awake and on this network?)".format(there["name"])
            why = hub_relay.held(there["name"])
            if why:
                return None, None, "waits: {} failed its last run and is tried again within 10 minutes: {}".format(there["name"], why)
            its = [n for n in there.get("accounts") or () if n in self.hub._data["installed"]]
            if not its:
                return None, None, "waits: Claude on {} is not signed in to an account of the hub's; the page's Devices says " \
                    "what to do".format(there["name"])
            pin, names = pin if pin in its else None, [n for n in names if n in its]
            if not names and not pin and not own:
                return None, None, "waits: the queue's accounts leave out {}, which {} is signed in to".format(
                    ", ".join(its), there["name"])
            out = {n: why for n in its if (why := hub_relay.held(there["name"], n))}  # signed out there: only these rest
            if out:
                was, pin, names = [pin, *names], None if pin in out else pin, [n for n in names if n not in out]
                if not names and not pin and not own:
                    return None, None, "waits: " + next(out[n] for n in was if n in out)
            self.places[item["key"]] = there["name"]
        elif first := self._first_there(q, item, repo):  # there when it can take it now, else here at once
            can = [n for n in first.get("accounts") or () if not hub_relay.held(first["name"], n)]
            its = [n for n in names if n in can]
            if not pin or pin in can:
                got = self._pick_of(item, model, its, pin, own, repo, first, load, now)
                if got[0] and hub_relay.answers(first):
                    self.places[item["key"]] = first["name"]
                    return got
                self.fell.pop(item["key"], None)
                if got[0] and hub_relay.asking(first):  # seconds, after a start of the hub or a quiet time
                    return None, None, "waits: the hub asks {} whether it is on".format(first["name"])
        return self._pick_of(item, model, names, pin, own, repo, there, load, now)

    def _first_there(self, q: Mapping[str, Any], item: Item, repo: str | None) -> dict[str, Any] | None:
        """The computer a ticket of a `first` project (hub_relay.given) may start on now, before its accounts and whether
        it answers are looked at; None: it starts here."""
        if item["kind"] == "job" or item.get("integrate_only") or item.get("failed_on"):  # that computer failed its last run
            return None
        if (item.get("resume") or item.get("asks")) and not item.get("tree"):
            return None  # its last try's work is in the checkout here
        m = hub_relay.machine_for(self.hub.home, repo, "first")
        if m is None or hub_relay.held(m["name"]):
            return None
        there = [i for i in q["items"] if i["state"] == "running" and not i.get("integrate")
                 and i.get("runner") != hub_state.CHAT_RUNNER and hub_relay.runs_on(i) == m["name"]]
        return m if len(there) < hub_relay.FIRST_MAX else None

    def _pick_of(self, item: Item, model: str | None, names: list[str], pin: str | None, own: Sequence[str], repo: str | None,
                 there: Mapping[str, Any] | None, load: Mapping[str, Sequence[float]],
                 now: float) -> tuple[str | None, dict[str, Any] | None, Any]:
        """_pick's answer once the computer is known (`there`, None: this one): the best of `names`, the pin first."""
        whys, busy = [], False
        off = set(item.get("not_on") or ())  # accounts that left its work unsaved: never given it again (ticket 270)
        left_on = pin if pin in off else None
        if off:
            names = [n for n in names if n not in off]
            pin = None if left_on else pin
            if not names and not own:
                return None, None, "waits: its last try left its work unsaved on {}; it waits for another account " \
                                   "of the pool".format(", ".join(sorted(off)))
        skipped = [self._skips(n, there, off) for n in own if n not in names]
        if own:
            names = [n for n in names if n in own]
        if pin:
            inst = self.hub._data["installed"].get(pin)
            score, need, why = self._fit(pin, inst, hub_usage.size_of(inst, model), load, now)
            if score is not None:
                return pin, inst, need
            if not isinstance(why, hub_usage._Hard):  # busy, or short of room only by the item's own estimate: it waits
                return None, None, "waits: " + why if why else ""
            names, whys = [n for n in names if n != pin], [str(why)]
            if (inst or {}).get("kind") not in ("agy", "codex"):  # a Claude pin falls back to Claude only: its
                names = [n for n in names  # brief may need Claude's tools (a plugin, a skill)
                         if (self.hub._data["installed"].get(n) or {}).get("kind") not in ("agy", "codex")]
        best = None
        for name in names:
            inst = self.hub._data["installed"].get(name)
            score, need, why = self._fit(name, inst, hub_usage.size_of(inst, model), load, now)
            if score is not None:
                if best is None or score > best[0]:
                    best = (score, name, inst, need)
            elif why:
                whys.append(why)
            elif own:
                whys.append("{} is busy with other work".format(name))
            else:
                busy = True
        if best:
            if pin:
                self.fell[item["key"]] = whys[0]
            elif left_on:
                self.fell[item["key"]] = "its last try on {} left its work unsaved".format(left_on)
            return best[1], best[2], best[3]
        if own:
            return None, None, "waits: no account set for {} ({}) can take it: {}".format(
                Path(str(repo)).name, ", ".join(own), " · ".join(whys + skipped))
        return None, None, "waits: " + " · ".join(whys) if whys and not busy else ""

    @staticmethod
    def _layer_hold(t: Row, items: Sequence[Item], by: Mapping[str, Row]) -> tuple[str, str | None, str] | None:
        """(kind, with, text) of what keeps a layer ticket from starting now (ticket 194), or None: a ticket of a lower
        layer of its stack that has not landed yet; a ticket outside the stack or of another layer running in its
        repo; a running ticket of its layer whose named paths meet its own; or its layer's limit at once
        (layer_parallel). Tickets of one layer naming no path, or paths apart, run side by side."""
        low = sbqueue.lower_layer_first(t, items, by)
        if low:
            return "after", low[0], "comes after {} on the lower layer {}, which has not landed".format(*low)
        layer, repo = sbqueue.layer_of(t), t.get("repo")
        here = [i for i in items if i["state"] in hub_base.BUSY and i["key"] != sbqueue.key(t)
                and ((by.get(i["key"]) or {}).get("repo") or i.get("repo")) == repo]
        for r in here:
            other = r.get("layer") if r["kind"] == "ticket" else None
            if not other:
                return "limit", r["key"], "{} runs {}, which is not on a stack layer".format(
                    Path(repo or "").name or "the repo", r["key"])
            if other != layer:
                return "after", r["key"], "the layer {} runs now ({})".format(other, r["key"])
            mine, theirs = hub_git.claim_paths(repo, t.get("paths")), hub_git.claim_paths(repo, r.get("paths"))
            if theirs and mine and hub_git.paths_overlap(theirs, mine):
                return "files", r["key"], "shares {} with {}, which is running".format(
                    hub_git.shared_path(theirs, mine), r["key"])
        if len(here) >= hub_git.layer_parallel(repo):  # pyright: ignore[reportArgumentType]  # every ticket row names its repo
            return "limit", None, "{} tickets of the layer {} already run at once".format(len(here), layer)
        return None

    @staticmethod
    def _retry_first(items: Sequence[Item], by: Mapping[str, Row]) -> dict[str | None, str]:
        """{repo: key} of the first queued ticket on a later try that a queued ticket of its map waits on: nothing
        else of its repo starts before it goes again, while it can go (_after_retry). One that itself waits on an open ticket is not first: it cannot
        start, so holding its repo for it would hold the ticket it waits on too."""
        waited = {sbqueue._blocker_key(by[i["key"]], b, list(by.values())) for i in items if i["state"] == "queued" and i["key"] in by
                  for b in by[i["key"]]["blocked_by_open"]}
        out: dict[str | None, str] = {}
        for i in items:
            if (i["kind"] == "ticket" and i["state"] == "queued" and i.get("tries") and i["key"] in waited
                    and not (by.get(str(i["key"])) or {}).get("blocked_by_open")):
                out.setdefault((by.get(i["key"]) or {}).get("repo") or i.get("repo"), i["key"])  # pyright: ignore[reportArgumentType]  # pyright infers the `{}` fallback from setdefault; both are plain lookups
        return out

    @staticmethod
    def _after_retry(retry: str | None, goes: bool, item: Item, by: Mapping[str, Row]) -> bool:
        """`item` waits for its repo's `retry` (_retry_first). While that one can start now (`goes`), it does, before
        anything else of its repo. While something else holds it (a file, an account, its time), only what shares its
        files waits, so it finds them free: on 2026-12-25 one held a whole repo for six hours."""
        if not retry or retry == item["key"]:
            return False
        a, b = by.get(retry), by.get(item["key"])
        if goes or a is None or b is None:
            return goes
        repo = a.get("repo")
        return hub_git.paths_overlap(hub_git.claim_paths(repo, hub_git.held_paths(a, a.get("paths"))),
                                     hub_git.claim_paths(repo, hub_git.held_paths(b, b.get("paths"))))

    def _stage_full(self, items: Sequence[Item], by: Mapping[str, Row]) -> dict[str | None, str]:
        """{repo: why} of each repo where STAGE_WAITING tickets or bundles are built and wait for their turn in its stage
        (the game's, in Unity): nothing new is built there, what is begun goes on (ticket 377)."""
        waiting: dict[str | None, list[str]] = {}
        for i in items:
            repo = (by.get(i["key"]) or {}).get("repo") or i.get("repo")
            if i["kind"] == "ticket" and repo and self.kinds.of(repo).waits_turn(i):
                waiting.setdefault(repo, []).append(i["key"])
        return {r: "{} built tickets wait for their turn in {} ({}): nothing new is built here until one has it".format(
            len(ks), self.kinds.of(r).name.capitalize(), ", ".join(ks)) for r, ks in waiting.items() if len(ks) >= STAGE_WAITING}

    def _built(self) -> tuple[dict[str, float], float]:
        """({repo: minutes its builders worked in the last SHARE_DAYS days}, the minutes one of them takes). A builder is
        a ticket's or a job's worker: no review, integrator or fixer, and no chat. One at work now counts what it has
        worked, and at least what one takes. A bundle's session, kept on each of its tickets, counts once. history.db is
        read again when something was added to it."""
        now = self.hub.now()
        since = now - sbqueue.SHARE_DAYS * 86400
        items: list[Any] = []
        if self.built_as_of != self.hub.history.writes:
            self.built_as_of = self.hub.history.writes  # before the read: a write during it is read at the next pass
            items = self.hub.history.ended_since(since)
        with self.hub._lock:
            queue = self.hub._data["queue"]["items"]
            for i in [*items, *self.hub._past_live(), *queue]:
                for s in i.get("sessions") or ():
                    if s.get("kind") == "worker" and i.get("repo") and s.get("ended") and s.get("at"):
                        self.built[(s["at"], s["ended"], s.get("account"))] = str(i["repo"])
            working = [(str(i["repo"]), now - (i.get("started") or now)) for i in queue
                       if i["state"] == "running" and i.get("repo") and not i.get("integrate") and not i.get("integrate_only")
                       and i.get("runner") != hub_state.CHAT_RUNNER]
        self.built = {k: r for k, r in self.built.items() if k[1] > since}
        spans = [(r, (end - max(at, since)) / 60) for (at, end, _), r in self.built.items()]
        typical = sum(m for _, m in spans) / len(spans) if spans else 0.0
        typical = typical or float(sbqueue.BUILD_MINUTES)
        out: dict[str, float] = {}
        for repo, m in spans + [(r, max(secs / 60, typical)) for r, secs in working]:
            out[repo] = out.get(repo, 0.0) + m
        return out, typical

    @staticmethod
    def _wave_before(item: Item) -> str | None:
        """The key of the ticket before `item` in its wave, or None for the first."""
        wave = item.get("wave") or []
        return wave[wave.index(item["key"]) - 1] if item["key"] in wave and wave.index(item["key"]) > 0 else None

    def _wave_pass(self, items: list[Item], by: Mapping[str, Row], rows: Sequence[Row]) -> None:
        """Name each wave (ticket 275) among the queued tickets not started yet: the tickets of one map linked by
        blocked-by into one chain get `wave`, their keys in order, and land together. A ticket with no link to another
        queued one gets nothing and runs as it always did; so does a bundle, a stack layer, a Unity ticket, a research
        ticket, a retry or a chat's, which have landings of their own, and every ticket of a map set `gate=feature`
        (ticket 375). A wave named before that setting ends as one. Called with the hub's lock held."""
        fresh = {i["key"] for i in items if i["kind"] == "ticket" and i["state"] == "queued" and not i.get("wave")
                 and not any(i.get(f) for f in ("bundle", "tree", "from_chat", "from_bundle", "integrate_only", "redo",
                                                "resume", "retry", "tries"))}
        queued = {i["key"] for i in items if i["kind"] == "ticket" and i["state"] == "queued"}

        def ok(t: Row) -> bool:
            return (not sbqueue.layer_of(t) and not t.get("bundle") and not t.get("gate") and t.get("type") not in sbqueue.WAVE_NOT + sbqueue.JUDGED_FIRST
                    and not self.kinds.of(t.get("repo")).stage(t.get("repo")) and sbqueue.key(t) in by)  # pyright: ignore[reportArgumentType]  # a ticket row the queue can start has its repo
        for chain in sbqueue.waves(list(rows), fresh & set(by), ok):
            if all(k in queued for k in chain):
                for i in items:
                    if i["key"] in chain:
                        i["wave"] = list(chain)

    def _start(self) -> None:
        """Start what can start now. One item whose planning or launch raises is caught there and the others, in every
        repo, go on in the same pass; each such error counts against its repo once the hub's lock is free
        (_repo_failed), and a held repo starts nothing (ticket 223)."""
        self._retry_holds()
        fails: list[tuple[str | None, str, Exception]] = []
        try:
            self._start_pass(self._holds(), fails)
        finally:
            for repo, key, e in fails:
                self._repo_failed(repo, "start", e, key)

    @staticmethod
    def _project_error(repo: str | None) -> str:
        """Why no ticket of `repo` can start: its project file cannot be read; "" when it can, or there is none."""
        if not repo or not hub_providers.usable_project(repo):
            return ""
        try:
            hub_project.load_project(repo)
        except hub_project.ProjectError as error:
            return "waits: " + str(error)
        return ""

    def _start_pass(self, holds: Mapping[str, RepoHold], fails: list[tuple[str | None, str, Exception]]) -> None:
        now = self.hub.now()
        with self.hub._lock:
            rows_now = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            wanted = {(rows_now.get(i["key"]) or {}).get("repo") or i.get("repo")
                      for i in self.hub._data["queue"]["items"] if i["state"] == "queued" and i["kind"] == "ticket"}
        # a project file is read by a git command, and none runs under the lock api/state needs (ticket 241)
        project_errors: dict[str | None, str] = {r: self._project_error(r) for r in wanted}
        with self.hub._lock:
            q = self.hub._data["queue"]
            if q.get("stop_due"):  # the stop timer fired; also what waits for an agent's reset
                waiting = [i for i in q["items"] if i["state"] == "queued"]
                for i in waiting:
                    i.update(state="skipped", note="past the stop time", ended=now)
                night = self.hub._night_live()
                if waiting and night:
                    night["stop_time"] = True
                ended = not any(i["state"] in hub_base.BUSY for i in q["items"])
                if ended:  # the night is over: tomorrow's items are not skipped at once
                    q.pop("stop_due", None)
                if waiting or ended:
                    q["version"] += 1
                    self.hub._save()
                return
            cached = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            load = self._load([i for i in q["items"] if i["state"] == "running"])
            startable, noted = [], False

            def project_error(repo: str | None) -> str:
                if repo not in project_errors:  # queued since the lock was let go
                    project_errors[repo] = self._project_error(repo)
                return project_errors[repo]
            repo_of = lambda i: (cached.get(i["key"]) or {}).get("repo") or i.get("repo")
            for i in q["items"]:
                if i["state"] != "queued":
                    continue
                if holds and str(repo_of(i)) in holds:  # its repo is held: it says why and does not start
                    why = "waits: " + self.hold_words(holds[str(repo_of(i))])
                    if i.get("note") != why:
                        i["note"], noted = why, True
                    continue
                try:  # one item that raises here never holds the others
                    if i["kind"] == "ticket" and (why := project_error(repo_of(i))):
                        if i.get("note") != why:
                            i["note"], noted = why, True
                        continue
                    if self.hub._waits_start(i):  # no run is live: it waits for Start
                        continue
                    if (i.get("not_before") or 0) > now:  # a timed job: never before its time
                        why = "waits until {}".format(hub_usage._hm(i["not_before"]))
                        if i.get("note") != why:
                            i["note"], noted = why, True
                        continue
                    left = hub_base.landing_left(q["items"], i)
                    if left:
                        why = "waits: until the landing of {} has ended".format(", ".join(left))
                        if i.get("note") != why:
                            i["note"], noted = why, True
                        continue
                    name, inst, why = self._pick(q, i, cached.get(i["key"]), load, now)
                    if name:
                        startable.append(i)
                        if str(i.get("note") or "").startswith("waits: "):  # what it waited for went
                            i["note"], noted = "", True
                    elif why and i.get("note") != why:  # the owner reads why it waits
                        i["note"], noted = why, True
                    elif not why and str(i.get("note") or "").startswith("waits: "):  # only busy now: the reason went
                        i["note"], noted = "", True
                except Exception as e:  # counted against its repo once the lock is free
                    fails.append((repo_of(i), i["key"], e))
            if noted:
                q["version"] += 1
                self.hub._save()
            if q["paused"] or not startable:
                return  # nothing could start: no need to read the tickets
            tickets = any(i["kind"] == "ticket" for i in startable)
            free = {i["key"] for i in startable}  # their time has come and an account has room for them
        rows = self.hub._fresh_tickets() if tickets else []  # re-read just before starting: the vault may have changed
        if rows is None:
            return
        by = {sbqueue.key(t): t for t in rows}
        minutes, typical = self._built()
        # the hub's own claim left by a release that failed is no claim against its own queued item
        mine = {k: ({**t, "status": "open", "claimed_by": None} if hub_run._hub_holds(t) else t) for k, t in by.items()}
        picks, changed = [], False
        known = self._parallel_now([t.get("repo") for t in rows])
        for r in {by[k].get("repo") for k in free if k in by} - project_errors.keys():  # its map moved to another repo
            project_errors[r] = self._project_error(r)
        rebuild = self.runner.rebuild
        restarts = rebuild.first()  # nothing starts that a waiting restart of the hub would then wait for
        with self.hub._lock:
            q = self.hub._data["queue"]
            if q["paused"]:
                return
            live = self.hub._live_keys()
            self.hub._sync_maps(q)
            self._wave_pass(q["items"], mine, rows)
            # no map waits for another (ticket 209): the list is in map order, so of two tickets that could start the
            # earlier map's goes first. A map with no work and nothing to start is stuck, and what is left of it is
            # skipped naming the ticket it is stuck on. A map whose landing could not be backed out waits whole and
            # is not judged (ticket 192)
            stuck = sbqueue.stuck_maps(hub_undo.undo_free(q, q["items"]), mine, live)

            def tool_held(k: str, repo: str | None) -> bool:  # its repo's tool does not answer and the ticket it waits on did not really fail
                if not self.kinds.down(q, repo):
                    return False
                root, why = sbqueue.stuck_on(k, mine, live, q["items"])
                return why != "failed" or self.kinds.unreached(next((i.get("note") for i in q["items"] if i["key"] == root), ""))
            def paused_held(k: str) -> bool:  # it waits on a ticket of a paused map: it waits until the map is reopened
                return bool((mine.get(sbqueue.stuck_on(k, mine, live, q["items"])[0]) or {}).get("map_paused"))
            for m, ks in stuck.items():
                for k in ks:
                    root, why = sbqueue.stuck_on(k, mine, live, q["items"])
                    if paused_held(k) or tool_held(k, repo_of(next(i for i in q["items"] if i["key"] == k))):
                        continue  # its repo's tool does not answer, or its blocker is paused: it waits, it is not stuck
                    title = (by.get(root) or {}).get("title") or next(
                        (i.get("title") for i in q["items"] if i["key"] == root and i.get("title")), "")
                    item = next(i for i in q["items"] if i["key"] == k)
                    note = ("blocked: after {} ({}, {}): the map is stuck on it".format(title or root, root, why)
                            if root != k else "the map is stuck on {}{} ({})".format(root, " " + title if title else "", why))
                    item.update(state="skipped", ended=now, note=note, **({"title": by[k]["title"]} if k in by else {}))
                    changed = True
            if stuck:
                self.hub._sync_maps(q)
            running = [i for i in q["items"] if i["state"] == "running"]
            # not judged yet: no longer holds anything, but a research or gate ticket holds until judged
            landed = {i["key"] for i in q["items"] if sbqueue.frees_next(i, by.get(i["key"]))}  # a wave member waits for its own review first (ticket 275)
            held_at = {i["key"]: i for i in q["items"] if i.get("wave_held")}
            load, par = self._load(running), {}
            busy = {}  # repo -> the paths of each worktree ticket running in it; None for one in the checkout itself
            aside = {}  # repo -> those a merge fixer has now: their files stay taken, their place is free (ticket 344)
            first = self._retry_first(q["items"], by)
            # one being checked or landed still holds its repo: its checks may run in the checkout itself
            for i in [i for i in q["items"] if i["state"] in hub_base.BUSY]:  # a layer ticket holds its repo against every ticket outside the stack (None)
                busy.setdefault(i.get("repo"), []).append(
                    hub_git.claim_paths(i.get("repo"), hub_git.held_paths(by.get(i["key"]), i.get("paths")))
                    if i.get("tree") and not i.get("layer") else None)
                if i["key"] in self.fixing:
                    aside[i.get("repo")] = aside.get(i.get("repo"), 0) + 1

            def parallel(repo: str | None) -> int:
                if repo not in par:
                    par[repo] = known[repo] if repo in known else (
                        hub_git.parallel_of(repo) if repo and hub_providers.usable_project(repo) else 1)
                return par[repo]

            def room(repo: str | None, paths: Iterable[str] | None) -> bool:  # a repo is free, or runs worktree tickets none of whose paths meet these
                b = busy.get(repo) or []
                n = parallel(repo)  # one at a time may run in the checkout itself, where the fixed one lands: it waits
                return not b or (n > len(b) - (aside.get(repo, 0) if n > 1 else 0) and None not in b
                                 and not any(hub_git.paths_overlap(hub_git.claim_paths(repo, paths), x) for x in b))

            def goes(key: str | None) -> bool:  # this queued retry can start in this pass
                r = next((i for i in q["items"] if i["key"] == key and i["state"] == "queued"), None)
                t = by.get(str(key))
                if r is None or t is None or key not in free or hub_git.parked_hold(q["items"], str(key), t.get("paths")) \
                        or hub_undo.undo_hold(q, t.get("repo"), str(key), t.get("paths")):
                    return False
                return not self._layer_hold(t, q["items"], by) if sbqueue.layer_of(t) else room(
                    t.get("repo"), hub_git.bundle_paths(r, t, by))

            def take(name: str, need: float) -> None:  # what this pass started counts against its agent at once
                l = load.setdefault(name, [0, 0.0])
                l[0] += 1
                l[1] += need
            split = []  # (bundle item, key, why): a bundle's ticket that cannot run with it goes back alone
            befores: dict[str, Item] = {}
            begun = {i["key"] for i in q["items"] if i["state"] == "queued" and sbqueue.begun(i, by.get(i["key"]), q["items"], by)}
            full = self._stage_full(q["items"], by)

            def repo_at(item: Item) -> str | None:
                return (by.get(item["key"]) or {}).get("repo") or item.get("repo")

            def gate(item: Item) -> tuple[Row | None, str | None, str, dict[str, Any], float] | None:
                """(its row, its repo, its agent, the agent's entry, its need), or None while anything but its own row holds it."""
                nonlocal changed
                if holds and str(item.get("repo") or (by.get(item["key"]) or {}).get("repo")) in holds:
                    return None  # its repo is held (ticket 223): nothing new starts there until Retry or a restart
                if restarts and (item.get("integrate_only") or rebuild.mine(
                        item.get("repo") or (by.get(item["key"]) or {}).get("repo") or os.sep)):
                    return None  # the hub restarts first
                if item["kind"] == "job":
                    if busy.get(item.get("repo")) or hub_base.landing_left(q["items"], item):
                        return None
                    name, inst, need = self._pick(q, item, None, load, now)
                    if name is None:
                        if item.get("resume"):  # its last try's work is in the tree: nothing else goes first
                            busy.setdefault(item.get("repo"), []).append(None)
                        return None
                    return None, item.get("repo"), name, inst or {}, need
                t = by.get(item["key"])
                repo = repo_at(item)
                if (why := project_error(repo)):
                    if item.get("note") != why:
                        item["note"] = why
                        changed = True
                    return None
                if t is not None and hub_git.parked_hold(q["items"], item["key"], t.get("paths")):
                    return None  # its files meet a parked ticket's unlanded work: it waits for that one, and only it does
                if ((q.get("builds") or {}).get(str(repo)) or {}).get("held"):
                    return None  # its repo's build is broken outside any ticket: nothing new starts on it
                if hub_undo.undo_hold(q, repo or "", item["key"], t.get("paths") if t is not None else None):
                    return None  # its map's landing, or one its paths touch, could not be backed out: it waits for you
                if self._pass_down(q, item, repo):
                    return None  # a pass on main is an integrator: none starts while the repo's tool does not answer
                if self._after_retry(first.get(repo), goes(first.get(repo)), item, by):
                    return None  # a failed ticket its map waits on goes again before anything else of its repo
                if repo in full and item["key"] not in begun:
                    return None  # enough of its repo is built and waits for its stage: nothing new is built there
                if t is not None and sbqueue.layer_of(t):
                    if self._layer_hold(t, q["items"], by):
                        return None  # a lower layer first, another layer at work, or its layer's limit
                elif t is not None and not room(t.get("repo"), hub_git.bundle_paths(item, t, by)):
                    return None  # its repo is busy: it is not about to start, so it is not judged yet
                name, inst, need = self._pick(q, item, t, load, now)
                if name is None:
                    if item.get("resume") and t is not None and not item.get("tree"):
                        busy.setdefault(t.get("repo"), []).append(None)  # its last try's work is in the checkout
                    return None  # no agent has room for it now (the first pass noted why)
                return t, repo, name, inst or {}, need

            def unfit(item: Item, t: Row, repo: str | None) -> tuple[str, bool]:
                """(why its own row keeps it from running, whether that only makes it wait), or ("", False)."""
                state, reason = sbqueue.classify(mine[item["key"]], live, rows)
                if state != "ready":  # blocked while the map waits for its repo's tool: nothing is skipped
                    return "{}: {}".format(state, reason), state == "blocked" and (
                        paused_held(item["key"]) or tool_held(item["key"], repo))
                if not hub_providers.usable_project(t.get("repo")):
                    return "its map's repo is not a folder here: {}".format(t.get("repo") or "none"), False
                if any(k not in landed or sbqueue.unlanded(held_at.get(k) or {}, item["key"])
                       for k in (sbqueue._blocker_key(t, b, rows) for b in t["blocked_by_open"])):
                    return "a blocker is queued ahead of it", True  # it waits for it (one that landed does not hold it)
                return "", False

            def could(item: Item) -> bool:  # it can start now; one that raises is counted when it is tried
                try:
                    got = gate(item)
                    return got is not None and (item["kind"] == "job" or got[0] is not None and not unfit(item, got[0], got[1])[0])
                except Exception:
                    return False

            def start(item: Item) -> bool:
                nonlocal changed
                got = gate(item)
                if got is None:
                    return False
                t, repo, name, inst, need = got
                if item["kind"] == "job":
                    item.update(state="running", runner=name, started=now, ended=None, note="starting", **self._fell_of(item))
                    take(name, need)
                    busy.setdefault(item.get("repo"), []).append(None)
                    picks.append((dict(item), None, name, dict(inst)))
                    changed = True
                    return True
                if t is None:
                    gone, why = hub_run.closed_note(item["key"])
                    item.update(state="skipped", note="no longer open: " + (why or "resolved or out of scope since it was queued"),
                                ended=now, **({"title": gone} if gone else {}))
                    changed = True
                    return False
                skip, waits = unfit(item, t, repo)
                if skip:
                    if not waits:
                        item.update(state="skipped", note=skip, ended=now, title=t["title"])
                        changed = True
                    return False
                members = None
                if item.get("bundle"):  # each mate is judged now, as the lead was: one that cannot run goes alone
                    members, apart = self._bundle_ready(item, by, mine, live, landed, rows)
                    split.extend((item, item["bundle"]["name"], k, why) for k, why in apart)
                    if len(members) < 2:
                        item.pop("bundle", None)
                        members = None
                    else:
                        item["bundle"] = {"name": item["bundle"]["name"], "keys": [sbqueue.key(m) for m in members]}
                model = item.get("model") or (max((m.get("tier") or "sonnet" for m in members), key=hub_usage._tier_rank)
                                              if members else t.get("tier")) or "sonnet"  # pyright: ignore[reportOptionalMemberAccess]  # t is set here: a ticket with no row was skipped above
                layer = sbqueue.layer_of(t)
                if members:  # a bundle runs in a worktree of its own; each ticket lands from its own one (ticket 117)
                    tree, branch = hub_git.bundle_tree(self.hub.home, t)  # pyright: ignore[reportArgumentType]  # t is non-None when members is set
                    paths = hub_git.bundle_paths(item, t, by)  # pyright: ignore[reportArgumentType]  # t is non-None when members is set
                elif layer or item.get("wave") or parallel(t["repo"]) > 1 or self.kinds.of(t["repo"]).stage(t["repo"]) or item.get("from_chat") or (  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                        item.get("finish") and item.get("branch") and Path(str(item.get("tree") or "/dev/null")).is_dir()) or (
                        item.get("from_bundle") and item.get("tree") and item.get("branch")) or (
                        (item.get("resume") or item.get("tries") or item.get("asks")) and item.get("branch") and Path(
                            str(item.get("tree") or "/dev/null")).is_dir()) or (
                        hub_agents.driver_for(inst).needs_worktree(inst or {})) or self.places.get(item["key"]):  # its own worktree; a later
                    # try keeps it, and so does one a chat left, which goes on from the chat's work, and a bundle's
                    # ticket that failed, which goes on from its commit, and one the owner sent on
                    # with Finish it from its kept worktree, and any later try whose worktree is there (it holds the
                    # work so far: its other computer may be switched off by now); a sandboxed agy worker's checkout .git is
                    # read-only, so its ticket always gets one, and so does one another computer runs (hub_relay)
                    tree, branch = ((item["tree"], item["branch"]) if item.get("tree") and item.get("branch")
                                    else hub_git.tree_of(self.hub.home, t["repo"], t["map"], t["num"]))  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                    paths = list(t.get("paths") or [])  # pyright: ignore[reportOptionalMemberAccess]  # t is set here: a ticket with no row was skipped above
                    prior = next((i for i in q["items"] if i["key"] == self._wave_before(item) and i["state"] == "landed"
                                  and i.get("wave_held") and i.get("tree")), None) if item.get("wave") else None
                    if prior:  # a wave member's first try starts from the tip of the ticket before it
                        item["wave_after"] = prior["tree"]
                else:
                    tree, branch, paths = None, None, None
                item.pop("failed_on", None)  # it kept this one try off that computer
                item.update(state="running", runner=name, machine=self.places.get(item["key"]), repo=t["repo"], map=t["map"], title=t["title"],  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                            model=model, started=now, ended=None, note="starting", **self._fell_of(item), tree=tree, branch=branch,
                            paths=paths, layer=layer, **hub_run.frozen_of(t))
                take(name, need)
                busy.setdefault(t["repo"], []).append(hub_git.held_paths(t, paths) if tree and not layer else None)  # pyright: ignore[reportOptionalSubscript]  # t is set here: a ticket with no row was skipped above
                picks.append((dict(item), {**t, "members": members} if members else t, name, dict(inst)))  # pyright: ignore[reportArgumentType, reportCallIssue, reportGeneralTypeIssues]  # t is set (skipped above when None); _pick returns an entry with a name
                changed = True
                return True

            def attempt(item: Item) -> bool:  # one item that raises here never holds the others, nor another repo
                before = befores[item["key"]] = dict(item)  # what goes back in the queue when its launch raises
                try:
                    return start(item)
                except Exception as e:  # counted against its repo once the lock is free
                    fails.append((before.get("repo") or (by.get(before["key"]) or {}).get("repo"), before["key"], e))
                    return False
            line = [i for i in q["items"] if i["state"] == "queued" and (i.get("not_before") or 0) <= now
                    and not self.hub._waits_start(i)]
            # who goes first (ticket 377): what is begun already; then, for each free builder, the repo furthest below its
            # share of the building time, of those with something that can start; inside a repo the list's own order
            lanes: dict[str | None, list[Item]] = {}
            for item in line:
                if item["key"] in begun:
                    if attempt(item) and not item.get("integrate_only"):
                        minutes[str(repo_at(item))] = minutes.get(str(repo_at(item)), 0.0) + typical
                else:
                    lanes.setdefault(repo_at(item), []).append(item)
            rest: list[Item] = []  # what cannot start in this pass: a start only takes room, so none is asked twice
            while True:
                for repo, lane in list(lanes.items()):
                    while lane and not could(lane[0]):
                        rest.append(lane.pop(0))
                    if not lane:
                        del lanes[repo]
                if not lanes:
                    break
                shares = sbqueue.shares_of([str(r) for r in lanes], q.get("shares"), lambda r: self.kinds.of(r).stage(r))
                behind = sbqueue.furthest_behind(shares, minutes)
                if attempt(next(lane for r, lane in lanes.items() if str(r) == behind).pop(0)):
                    minutes[behind] = minutes.get(behind, 0.0) + typical  # so one pass does not give it every builder
            place = {i["key"]: n for n, i in enumerate(line)}
            for item in sorted(rest, key=lambda i: place[i["key"]]):
                attempt(item)  # it starts nothing: one that is no longer open, or not ready, leaves the line and says so
            for bundled, name, k, why in split:  # after its bundle, each as a single item, judged at the next pass
                q["items"].insert(q["items"].index(bundled) + 1, self._single(bundled, k, "queued", why, name=name))
                changed = True
            if changed:
                q["version"] += 1
                self.hub._save()
        for item, t, name, inst in picks:
            if t is not None and item.get("integrate_only"):  # choosing its Unity takes minutes: never in the tick
                def failed(e: Exception, item: Item = item, t: Row = t, name: str = name) -> None:
                    if self._launch_crashed(item, t, name, e, befores.get(item["key"])):
                        self._repo_failed(item.get("repo"), "start", e, item["key"])
                self._off_tick(item["key"], item.get("repo"), "start", partial(self._launch, item, t, name, inst), failed,
                               turn=False)
                continue
            try:
                if t is None:
                    self._launch_job(item, name, inst)
                else:
                    self._launch(item, t, name, inst)
            except Exception as e:  # one item that cannot start never holds the rest (the night of 2026-12-03)
                if self._launch_crashed(item, t, name, e, befores.get(item["key"])):
                    fails.append((item.get("repo"), item["key"], e))

    def _launch_crashed(self, item: Item, t: Row | None, name: str, e: Exception, before: Item | None = None) -> bool:
        """Starting one item raised: the claims it took are given back and the items after it start in this same pass
        (2026-12-03: the start step raised on one item every pass and nothing behind it started, 5,040 passes). An
        item of a repo goes back in the queue as it was before this pass (`before`), its note naming the error, and
        True is returned: the error counts against its repo, which is held once it keeps failing (ticket 223; on
        2026-12-08 one hub error reading the session brief failed five tickets in a row). An item of no repo fails
        with the error on its note. A worker that did start is left running. Never raises itself."""
        key = item["key"]
        try:
            print("sb hub queue: {} could not start (the rest go on): {}: {}\n{}".format(
                key, type(e).__name__, e, "".join(traceback.format_exception(e)).rstrip()), file=sys.stderr, flush=True)
            if key in self.procs:
                return False
            if t is not None:
                for k in [sbqueue.key(m) for m in t.get("members") or []] or [key]:
                    self.runner.release(k)
            if before is not None and item.get("repo"):
                with self.hub._lock:
                    q = self.hub._data["queue"]
                    cur = next((i for i in q["items"] if i["key"] == key and i["state"] == "running"), None)
                    if cur is not None:
                        cur.clear()
                        cur.update(before, note="waits: the hub could not start it: {}: {}".format(type(e).__name__, e))
                        q["version"] += 1
                        self.hub._save()
                return True
            note = "could not start: the hub hit an error, written to its log: {}: {}".format(type(e).__name__, e)
            if t is None:
                self._end(key, "failed", note=note)
                return False
            self._apply(item, self.runner.result(item, "failed", note, {"t": t, "agent": name, "tree": item.get("tree"),
                                                                        "branch": item.get("branch")}), judged=False)
        except Exception as e2:
            print("sb hub queue: {} could not start, and failing it raised too: {}: {}".format(
                key, type(e2).__name__, e2), file=sys.stderr, flush=True)
        return False

    def _parallel_now(self, repos: Iterable[str | None]) -> dict[str, int]:
        """{repo: parallel_of} for these repos and the queue's, read before the hub's lock is taken: git config is a
        git command, and none runs under the lock api/state needs (ticket 241)."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            wanted = set(repos) | {i.get("repo") for i in q["items"]} | set(q.get("limits") or {})  # a picked one stays
        return {r: hub_git.parallel_of(r) if hub_providers.usable_project(r) else 1 for r in wanted if r}

    def _fell_of(self, item: Item) -> dict[str, str]:
        """{"fell": why} for an item that starts off its pinned account; the field is gone from one that does not."""
        why = self.fell.pop(item["key"], None)
        item.pop("fell", None)
        return {"fell": why} if why else {}

    def _set_waits(self) -> None:
        """Say on each queued item what it waits for (item["waits"] = {kind, with, text}, gone once it does not), keep
        queue["limits"] (every known project's own number, None: automatic; an idle one too, and one only
        a device names) and keep queue["repos"]: per repo with anything queued or running, how many run at once, run now, and the most
        queued tickets that could run side by side. Read from the cached ticket list; never starts anything."""
        now = self.hub.now()
        named = [p for p in hub_devices.named_projects(self.hub.home) if (Path(p) / ".git").exists()]  # as the list shows them
        known = self._parallel_now([*(t.get("repo") for t in self.hub._tcache[1] or []), *named])
        autos = {r for r, n in known.items() if n == hub_git.PARALLEL_MAX and hub_git.parallel_auto(r)}
        holds = self._holds()
        rebuild = self.runner.rebuild
        restarts = rebuild.first()
        with self.hub._lock:
            q = self.hub._data["queue"]
            by = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            items = q["items"]
            running = [i for i in items if i["state"] == "running"]
            held = [i for i in items if i["state"] in hub_base.BUSY]  # a repo is held while its tickets are checked or land too
            landed = {i["key"] for i in items if sbqueue.frees_next(i, by.get(i["key"]))}
            held_at = {i["key"]: i for i in items if i.get("wave_held")}
            load, par, repos = self._load(running), {}, {}

            def at_once(repo: str | None) -> int:
                if repo not in par:
                    par[repo] = known[repo] if repo in known else (
                        hub_git.parallel_of(repo) if repo and hub_providers.usable_project(repo) else 1)
                return par[repo]
            queued_paths = {}
            idle: dict[str, int] = {}  # queued with nothing running and no reason, and in how many calls in a row
            changed = False
            keys = {x["key"] for x in items}

            full = self._stage_full(items, by)
            first = self._retry_first(items, by)
            # a retry that waits for a place (or for nothing) goes next; one held by anything else holds its files alone
            goes = {k: ((next(i for i in items if i["key"] == k).get("waits") or {}).get("kind") or "limit") == "limit"
                    for k in first.values()}

            def paused_ahead(t: Row, queued: set[str]) -> Row | None:  # a blocker of a paused map the queue lacks
                before = (by.get(sbqueue._blocker_key(t, b, list(by.values())) or "") for b in t["blocked_by_open"])
                return next((o for o in before if o and o.get("map_paused") and sbqueue.key(o) not in queued), None)

            def ahead(t: Row) -> str | None:  # a blocker still in the queue that has not landed
                return next((k for k in (sbqueue._blocker_key(t, b, list(by.values())) for b in t["blocked_by_open"])
                             if k in keys and (k not in landed or sbqueue.unlanded(held_at.get(k) or {}, sbqueue.key(t)))), None)
            for i in items:
                if i["state"] != "queued":
                    if i.pop("waits", None) is not None:
                        changed = True
                    continue
                t = by.get(i["key"])
                repo = (t or {}).get("repo") or i.get("repo")
                if i["kind"] == "ticket" and t is not None:
                    queued_paths.setdefault(repo, []).append(hub_git.held_paths(t, t.get("paths")))
                w = None
                here = [r for r in held if r.get("repo") == repo]
                if self.hub._waits_start(i):
                    w = ("start", None, "no run is live: it starts when you press Start")
                elif q["paused"]:
                    w = ("paused", None, "the queue is paused: nothing new starts")
                elif (i.get("not_before") or 0) > now:
                    w = ("time", None, "starts at {}".format(hub_usage._hm(i["not_before"])))
                elif left := hub_base.landing_left(items, i):
                    w = ("after", left[0], "waits until the landing of {} has ended".format(", ".join(left)))
                elif repo and str(i.get("note") or "").startswith(f"waits: {Path(repo) / hub_project.PROJECT_FILE}:"):
                    w = ("hub", None, str(i["note"])[len("waits: "):])
                elif str(repo) in holds:  # one of its repo's steps keeps failing (ticket 223)
                    w = ("hub", None, self.hold_words(holds[str(repo)]))
                elif ((q.get("builds") or {}).get(str(repo)) or {}).get("held"):
                    h = q["builds"][str(repo)]["held"]
                    w = ("build", None, "{}'s build is broken in {}: nothing new starts until it builds again".format(
                        Path(repo or "").name, ", ".join(Path(f).name for f in h.get("files") or []) or "files"))
                elif restarts and (i.get("integrate_only") or rebuild.mine(repo or os.sep)):
                    w = ("hub", None, hub_rebuild.RESTART_FIRST)
                elif i["kind"] == "ticket" and hub_undo.undo_hold(q, repo, i["key"], t.get("paths") if t is not None else None):
                    w = ("build", None, hub_undo.undo_hold(q, repo, i["key"], t.get("paths") if t is not None else None)[1])  # pyright: ignore[reportOptionalSubscript]  # undo_hold is truthy on the test just above
                elif (down := self._pass_down(q, i, repo)):
                    w = ("unity", None, down)  # "unity": the board's name for this wait
                elif t is not None and (o := paused_ahead(t, keys)) is not None:
                    w = ("after", sbqueue.key(o), "comes after {}, whose map {} is paused".format(sbqueue.key(o), o["map"]))
                elif t is not None and ahead(t):
                    w = ("after", ahead(t), "comes after {}, which has not landed".format(ahead(t)))
                elif t is not None and hub_git.parked_hold(items, i["key"], t.get("paths")):
                    pk, shared = hub_git.parked_hold(items, i["key"], t.get("paths"))  # pyright: ignore[reportGeneralTypeIssues]  # parked_hold is truthy on the test just above
                    w = ("files", pk, "shares {} with {}, which is parked: its work has not landed".format(shared, pk))
                elif i["kind"] == "ticket" and self._after_retry(first.get(repo), goes.get(first.get(repo) or "", False), i, by):
                    w = ("after", first[repo], "comes after the next try of {}, which its map waits on".format(first[repo]))
                elif i["kind"] == "ticket" and repo in full and not sbqueue.begun(i, t, items, by):
                    w = ("unity", None, full[repo])
                elif t is not None and sbqueue.layer_of(t):
                    w = self._layer_hold(t, items, by)
                elif here and i["kind"] == "ticket" and any(r.get("layer") for r in here):
                    w = ("limit", None, "{} runs tickets of a stack layer".format(Path(repo or "").name or "the repo"))
                elif here and i["kind"] == "ticket":
                    for r in here:
                        shared = hub_git.shared_path(hub_git.held_paths(by.get(r["key"]), r.get("paths")), hub_git.held_paths(
                            t, (t or {}).get("paths"))) if r.get("tree") else None
                        if shared:
                            w = ("files", r["key"], "shares {} with {}, which is running".format(shared, r["key"]))
                            break
                    if w is None and (None in [r.get("paths") if r.get("tree") else None for r in here]
                                      or len(here) >= at_once(repo)):
                        w = ("limit", None, "{} already runs its {} at once".format(Path(repo or "").name or "the repo",
                                                                                   at_once(repo)))
                elif here:  # a job waits for its repo to be empty
                    w = ("limit", None, "{} already runs {} at once".format(Path(repo or "").name or "the repo", len(here)))
                if w is None:
                    name, _, why = self._pick(q, i, t, load, now)
                    if name is None:
                        w = ("account", None, why[len("waits: "):] if why.startswith("waits: ") else
                             "no account has room right now")
                new: Waits | None = {"kind": w[0], "with": w[1], "text": w[2]} if w else None
                old = i.get("waits")
                if _reason(old) != _reason(new):  # the record says each change of what it waits on (ticket 203)
                    self.hub.event("waiting", key=i["key"], try_=(i.get("tries") or 0) + 1,
                                   reason="{}: {}".format(new["kind"], new["text"]) if new else "nothing any more")
                if new is None and not held and not self.stopped:  # seen twice in a row: the start pass had its turn
                    idle[i["key"]] = self.idle_unsaid.get(i["key"], 0) + 1
                    if idle[i["key"]] == 2:
                        self.hub.event("error", key=i["key"], try_=(i.get("tries") or 0) + 1,
                                       reason="queued, nothing is running and nothing says why it does not start")
                if old != new:
                    if new:
                        i["waits"] = new
                    else:
                        i.pop("waits", None)
                    changed = True
            for i in held:
                if i.get("repo"):
                    repos.setdefault(i["repo"], 0)
            for repo in queued_paths:
                repos.setdefault(repo, 0)
            out: dict[str, RepoRoom] = {}
            for repo in repos:
                here = [r for r in held if r.get("repo") == repo]
                out[repo] = {"at_once": at_once(repo), "running": len(here),
                             "side_by_side": hub_git.side_by_side(queued_paths.get(repo, []))}
                if repo in autos:  # the page's time left and lanes go by at_once: the ceiling would promise too much
                    fits = hub_git.side_by_side([hub_git.held_paths(by.get(r["key"]), r.get("paths")) for r in here]
                                                + queued_paths.get(repo, []))
                    out[repo].update(auto=True, at_once=max(1, len(here), min(fits, at_once(repo))))
            self.idle_unsaid = idle
            if q.get("repos") != out:
                q["repos"], changed = out, True
            limits = {os.path.realpath(r): None if r in autos else n for r, n in known.items()}
            if q.get("limits") != limits:
                q["limits"], changed = limits, True
            if changed:
                self.hub._save()

    def _launch(self, item: Item, t: Row, name: str, inst: dict[str, Any]) -> None:
        if item.get("integrate_only"):  # a pass on main: its kind runs it, no worker
            self.kinds.of(t["repo"]).start_pass(self.whole, item, t, name)
            return
        run, res = self.runner.start(item, t, name, inst, board=self._board(t["map"]))
        if res is not None and item.get("bundle"):  # each of its tickets goes back alone, no try spent
            self._unbundle(item, "its bundle could not start: " + hub_base.firstline(res["note"]))
            return
        if res is not None:
            self._apply(item, res, judged=False)
            return
        key, base = item["key"], run["base"]
        self._track(key, run)  # first: a worker that runs is watched, whatever raises below
        with self.hub._lock:  # the night's first base of each repo, for the final review
            self.hub._data["queue"].setdefault("bases", {}).setdefault(
                t["repo"], {"sha": base, "project": hub_run._project_of(t["map"])})
            self.hub._save()
        p = run["p"]
        sess = {"session": run["session"], "session_dir": run["session_dir"]} if run.get("session") else {}
        gone = ("asks",) if (item.get("asks") or {}).get("answer") is not None else ()
        self._update(key, drop=gone + (() if sess else ("session", "session_dir")), base_sha=base,
                     tree=run.get("tree"), branch=run.get("branch"),  # place_tree may have chosen another folder
                     first_base=run.get("first_base") or base, log=run["log"], log_start=run["start"], run=run["folder"],
                     pid=p.pid, pid_start=hub_agents._proc_start(p.pid), note=_ran_on(
                         "{} at {}".format(name, run["machine"]) if run.get("machine") else name,
                         hub_usage.model_for(inst, item["model"]), item),
                     **({"done_when_lock": run["done_when_lock"]} if run.get("done_when_lock") else {}), **sess)

    def _launch_job(self, item: Item, name: str, inst: dict[str, Any]) -> None:
        key = item["key"]
        folder = item.get("run")
        if not folder:  # a job queued again after a limit keeps its folder
            shared = os.path.isabs(item["project"])  # a checkout outside the wayfinder projects
            rc, out, err = self.sbmap("run", *(("--shared", item["name"]) if shared else (item["project"], item["name"])))
            if rc != 0 or not out:
                self._end(key, "failed", note="could not start: sbmap run failed: " + (err or out))
                return
            folder = str((hub_run._vault() / out.splitlines()[-1]).parent)
        log = str(Path(folder) / "job.log")
        brief = "{}\n\nWrite any file this job produces to this folder: {}\n".format(item["prompt"], folder)
        if item.get("resume"):
            r = item["resume"]
            brief += ("\nAn earlier try on {} stopped {}. What it wrote may already be in that folder; its log: {}. "
                      "Continue from there, do not redo finished work.\n").format(r["agent"], r["why"], log)
        model = item.get("model") or "sonnet"
        env = {"SB_HUB_AGENT": key, "SB_HUB_PARENT": "queue", "SB_HUB_PORT": str(self.port),
               "SB_HUB_RUN": str(folder)}
        try:
            start = os.path.getsize(log)  # launch appends: this try's output begins here
        except OSError:
            start = 0
        try:
            if self.stopped:
                raise OSError("the hub is stopping")
            p = self.hub.launcher(inst, brief, item["repo"], model, env, log)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self._end(key, "failed", note="could not start the worker: {}".format(e))
            return
        self._track(key, {"p": p, "agent": name, "inst": inst, "log": log, "start": start})
        self._update(key, log=log, log_start=start, run=folder, pid=p.pid, pid_start=hub_agents._proc_start(p.pid),
                     note=_ran_on(name, model, item))


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_devices  # noqa: E402
import hub_project  # noqa: E402
import hub_relay  # noqa: E402
import sbqueue  # noqa: E402
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_providers  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_undo  # noqa: E402
import hub_usage  # noqa: E402
from hub_sup_base import Item, Row, RepoHold  # noqa: E402
