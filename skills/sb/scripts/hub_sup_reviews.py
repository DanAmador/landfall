# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The second pass over landed tickets: when it is due, who runs it, its plays, and what its verdict does.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection, Iterable, Mapping, NotRequired, Sequence, TypedDict


if TYPE_CHECKING:
    from hub_sup_bundles import Bundles as Below  # the parts under this one, for the type check only
else:
    Below = object  # Supervisor puts the parts together


class PlayLock(TypedDict):
    """The Unity lock of a review that plays In Play lines (_play_plan, ticket 255): never held for the review; each
    of its plays takes it as `by` for that one command through `hold`. `held` only on a review an older hub adopted
    while it held the lock for the whole review."""
    lock: str
    by: str  # the holder's name: hub_run.PLAY_BY + the map (an older hub's: REVIEW_BY + the map)
    hold: NotRequired[str]  # the `sbhub.py hold` line each Editor command of the review goes after
    held: NotRequired[bool]


class ReviewFailure(TypedDict):
    """The result a review that could not run puts on its item (_review_failed): a recheck."""
    state: str
    commit: str | None
    checked: str
    review: None
    note: str


class TicketsUnread(OSError):
    """An ended review cannot be judged yet: the open tickets could not be read, or one's landing is being undone."""

    def __init__(self, why: str = "the tickets could not be read") -> None:
        super().__init__(why)


class Reviews(Below):
    """The second pass over landed tickets: when it is due, who runs it, its plays, and what its verdict does."""

    def _reviews(self) -> None:
        """A map's second pass: one per map at a time, started when the map's run has ended, once enough landed
        tickets wait or have waited long enough, or on the owner's Review now, judging the landed tickets no review
        holds (`_start_reviews`); once it ended or ran past its limit, each ticket is judged: resolved, left open with
        the findings, or `recheck` when its review could not run (`_review_end`). A review is a process like a worker:
        the tick never waits for it, and it holds no repo and no agent slot, so other tickets start meanwhile."""
        for m, rv in list(self.reviews.items()):
            try:
                over = rv.get("ended_over")  # set once it ended: only its tickets are left to be judged
                if over is None:
                    ended = rv["p"].poll() is not None
                    over = not ended and self._review_over(rv)
                    told = not (ended or over) and self._review_told(rv)
                    if not (ended or over or told):
                        self._play_note(rv)
                        continue
                    if not rv.get("adopted") or (over or told) and rv["p"].sure:  # an ended adopted pid may be reused: left alone
                        hub_agents._kill_group(rv["p"], grace=3 if over or told else 0)
                    hub_git.drop_review_tree(rv)
                    self._play_free(rv)
                    self._consume(rv, final=True)  # its usage readings pace its account like a worker's
                    self.hub.keep_session(rv["keys"], hub_usage.session_record(
                        "review", rv, rv.get("at") or self.hub.now(), self.hub.now(), rv.get("agent"), rv.get("model") or "opus"))
                    if not over and not self._judged(rv):
                        rv["stop"] = hub_run.stop_of(rv, self.hub.now())
                    rv["ended_over"], rv["ended_at"] = over, self.hub.now()
                elif self.hub.now() < rv.get("read_again", 0):
                    continue
                try:
                    self._review_end(rv, over)
                except TicketsUnread:  # what it found is in its files: judged once the list can be read, never run again for this
                    if self.hub.now() - rv["ended_at"] >= hub_base.REVIEW_UNREAD:
                        raise
                    for kept in self.reviews.values():  # the others would each wait for the same list in this pass
                        if kept.get("ended_over") is not None:
                            kept["read_again"] = self.hub.now() + hub_base.REVIEW_REREAD
                    continue
                self.reviews.pop(m, None)  # until here it holds a restart, and no second review of the map starts
                with self.hub._lock:
                    again = [i["key"] for i in self.hub._data["queue"]["items"]
                             if i["key"] in rv["keys"] and i["state"] == "review"]
                for key in again:  # no state changed, so no `review` line: this session gets its own
                    self.hub.session_line("review", key, "review", outcome="failed", reason="its review runs again")
            except Exception as e:  # the commits and the claims stay: the review runs again later
                self.reviews.pop(m, None)
                hub_git.drop_review_tree(rv)
                self._play_free(rv)
                for key in rv["keys"]:
                    with self.hub._lock:
                        item = next((dict(i) for i in self.hub._data["queue"]["items"]
                                     if i["key"] == key and i["state"] == "review"), None)
                    if item:
                        self._apply(item, self._review_failed(item, "{}: {}".format(type(e).__name__, e)))
                self._repo_failed(rv.get("repo"), "review", e, m)
        if not self.stopped:
            try:
                self._start_reviews()
            except Exception as e:  # tried again at the next look
                print("sb hub queue: reviews: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def _all_said(self, rv: Mapping[str, Any]) -> bool:
        """An ended review left all it was asked for: each ticket's verdict, and how they fit together, written last."""
        return self._judged(rv) and (not rv.get("fit") or Path(rv["fit"]).is_file())

    @staticmethod
    def _judged(rv: Mapping[str, Any]) -> bool:
        """Every ticket the review holds has a verdict in its review file."""
        def verdict(path: str | None) -> str | None:
            try:
                return sbqueue.review_verdict(Path(path or "").read_text(encoding="utf-8", errors="replace"))
            except OSError:
                return None
        return bool(rv["files"]) and all(verdict(p) for p in rv["files"].values())

    def _review_told(self, rv: dict[str, Any]) -> bool:
        """True once a review has judged every ticket and said its last message REVIEW_GRACE ago, its process still
        open for a command it left in the background (2026-12-28: a hung `git status` held a hub restart, and with it
        every landing). One that goes on by itself, a command of its having ended, starts the wait afresh."""
        if not (self._judged(rv) and hub_agents.turn_over(hub_run._tail(rv["log"], rv["start"]))):
            rv.pop("told_at", None)
            return False
        now = self.hub.now()
        return now - rv.setdefault("told_at", now) >= hub_base.REVIEW_GRACE

    def _review_over(self, rv: Mapping[str, Any]) -> bool:
        """True once a review ran past its limit. Waiting for the Editor (its refused lock tries, Hub.lock_waited) is
        not its own time and is left out, up to REVIEW_WAIT_MAX."""
        by = (rv.get("unity") or {}).get("by")
        waited = min(self.hub.lock_waited.get(by, 0.0), hub_base.REVIEW_WAIT_MAX) if by else 0.0
        return self.hub.now() - rv["at"] - waited > rv["limit"]

    def _play_free(self, rv: Mapping[str, Any]) -> None:
        """Let go of the Unity lock a review's play still holds once the review ended (a play cut off mid-way): only
        when its own holder name holds it, so a landing's or a chat's lock is never touched (hub.unlock)."""
        play = rv.get("unity") or {}
        if play.get("by"):
            self.hub.unlock(play["lock"], play["by"])

    @staticmethod
    def _play_plan(m: str, entries: Sequence[tuple[Item, Run, str | None]]) -> PlayLock | None:
        """How a map's review plays its In Play lines (ticket 255): None when no ticket has one. Else the repo's Unity
        lock and the review's holder name for it, with the `sbhub.py hold` line each Editor command goes after: the
        review starts at once, holding nothing, and each play takes the lock for its own duration, through the same
        hub lock tools/play and tools/compile take, so landings and play checks get the Editor between two plays."""
        if not any(sbqueue.play_lines(run["t"].get("done_when")) for _, run, _ in entries):
            return None
        repo = entries[0][1]["t"]["repo"]
        key, by = hub_kinds.of(repo).lock(repo), hub_run.PLAY_BY + m
        hold = "{} {} hold {} --by {} --wait {} --review {} --".format(
            shlex.quote(sys.executable), shlex.quote(str(Path(hub_run.__file__).resolve().with_name("sbhub.py"))),
            shlex.quote(key), shlex.quote(by), hub_run.REVIEW_LOCK_WAIT, uuid.uuid4().hex)
        return {"lock": key, "by": by, "hold": hold}

    def _play_note(self, rv: Mapping[str, Any]) -> None:
        """A running review's tickets say what its play is doing: waiting for the Editor (naming who holds it, from
        the hub's last refused try of the review's holder), playing, or back to reading the code."""
        play = rv.get("unity") or {}
        if not play.get("by"):
            return
        with self.hub._lock:
            locks = self.hub._data["locks"]
            holder = (locks.get(play["lock"]) or {}).get("by")
            remote = next((key for key, held in locks.items() if key.startswith(play["lock"] + "@")
                           and str(held.get("by") or "").startswith(hub_editors.REMOTE_HOLDER + play["by"] + " ")), None)
            refused = self.hub.lock_refused.get(play["by"])
        runs = rv.get("note") or "the review runs on {}".format(rv.get("agent"))
        if remote:
            note = "{}, playing its In Play lines in Unity ({})".format(runs, remote)
        elif holder == play["by"]:
            note = "{}, playing its In Play lines in Unity ({})".format(runs, play["lock"])
        elif refused and refused[0] == play["lock"] and holder:
            note = "{}, waits for Unity to play its In Play lines: {} is held by {}".format(runs, play["lock"], holder)
        else:
            note = runs
        for key in rv["keys"]:
            with self.hub._lock:
                item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key and i["state"] == "review"), None)
                old = item.get("note") if item else None
            if item and old != note and (old or "").startswith(("the review runs on", "the Opus review runs on")) and (
                    note != runs or "Unity" in (old or "")):  # nothing to say on Unity: an older note stays
                self._update(key, note=note)

    def _play_locks_left(self) -> None:
        """Free the Unity locks the hub's own reviews left with no review running for their map (a restarted hub, a
        review that could not start, a play cut off): held by REVIEW_BY (an older hub's whole-review lock) or
        PLAY_BY + a map. A lock any other holder has (a landing, a chat, tools/play) is never touched."""
        mine = (hub_run.REVIEW_BY, hub_run.PLAY_BY)
        with self.hub._lock:
            left = [(k, v["by"]) for k, v in self.hub._data["locks"].items()
                    for pre in mine if str(v.get("by") or "").startswith(pre) and v["by"][len(pre):] not in self.reviews]
        for k, by in left:
            self.hub.unlock(k, by)

    @staticmethod
    def _review_failed(item: Item, why: str) -> ReviewFailure:
        return {"state": "recheck", "commit": item.get("commit"), "checked": item.get("checked") or "",
                "review": None, "note": "review could not run: " + why}

    def _review_unstarted(self, item: Item, why: str) -> Result:
        """A review that could not even start (the same fault would meet every retry): the ticket's commit stays
        where it landed, nothing reverts it, but it ends as `failed` and `unreviewed`, never as a routine recheck:
        the night counts it, the ticket says so and reopens, and Recheck (recheck_now) starts the review again."""
        note = hub_run.UNREVIEWED + " review could not start: " + why
        name, _, num = item["key"].rpartition("#")
        self.runner.sbmap("comment", name, "{:03d}".format(int(num)), "--text",
                          "The sb hub landed commit {} for this ticket but its Opus review could not start ({}). "
                          "The commit stays on the landing branch, unreviewed; Recheck in the hub runs the review "
                          "again.".format((item.get("commit") or "none")[:9], why))
        self._release(item["key"])
        return {"state": "failed", "commit": item.get("commit"), "review": None, "verdict": None, "note": note,
                "unreviewed": note, "checked": item.get("checked") or ""}

    def review_now(self, only: str | None = None) -> list[str]:
        """POST /api/review/now and `sbhub review-now`: start, at once, the review a map's end would start for every
        map with landed tickets no review holds (`only`: that map alone), busy or not. The maps started, sorted."""
        if self.stopped:
            return []
        return self._start_reviews(now=True, only=only)

    @staticmethod
    def _holds_review(i: Item, paused: bool) -> str | None:
        """What this item is, when it holds its map's review back (ticket 096: until the map's run has ended): the
        word its landed tickets count it under (`review_hold`, ticket 297), else None."""
        st = i["state"]
        if st in ("running", "asks", "handed"):
            return st
        if st in hub_base.CHECKING:
            return "checking"
        if st == "queued" and not paused and i.get("night"):
            return "queued"
        # a recheck parked for the owner holds no review (ticket 209)
        if st == "recheck" and i.get("checked") is None and not i.get("done_when_changed"):
            return "recheck"
        return None

    def _say_holds(self, holds: Mapping[str, Mapping[str, Any]]) -> None:
        """Write what each landed ticket's review waits for onto it (ticket 297), only when it changed."""
        for key, hold in holds.items():
            with self.hub._lock:
                item = next((i for i in self.hub._data["queue"]["items"]
                             if i["key"] == key and i["state"] == "landed"), None)
                if item is None or (item.get("review_hold") or {}) == hold:
                    continue
            if hold:
                self._update(key, review_hold=dict(hold))
            else:
                self._update(key, drop=("review_hold",))

    def _start_reviews(self, now: bool = False, only: str | None = None) -> list[str]:
        """Start ONE second pass per map over its landed tickets: those in state `landed`, and any in state `review`
        that no running second pass holds (a hub that restarted, or one that saved the old state). A map gets it when
        its run has ended (no item of it queued, running or in checks; a paused queue's queued items do not count),
        or at once with `now` (the owner's Review now), or when one of them is left in `review` by a hub that
        stopped while that review ran. A busy map does not wait for its run to end either (ticket 295): it gets one
        once REVIEW_AFTER_TICKETS landed tickets wait, or REVIEW_AFTER after the first of them landed (an unclosed
        ticket, or one marked down, judged already, counts toward neither). One review at a time per map: a map with one running waits
        for it, and a running review's tickets are never taken again, so each ticket is judged once and a later
        review takes only the leftovers. A map set `gate=feature` has its own rules (_due_features). Returns the maps
        started."""
        with self.review_lock:
            return self._start_reviews_locked(now, only)

    def _adopt_reviews(self) -> None:
        """A review an earlier hub started that still runs (its pid and start time are on its items, ticket 141) is
        held again as this hub's, like an adopted worker: waited for and judged when it ends, never started twice.
        One whose process is gone is judged from its files, as one that ended, when they are all there (_all_said; they
        are removed when a review starts) or its fix ticket is written already (ticket 376: they hold what that ticket was
        made from); else _start_reviews starts it afresh."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            covered = {k for rv in self.reviews.values() for k in rv["keys"]}
            runs = {}
            for i in q["items"]:
                r = i.get("review_run") or {}
                if i["kind"] == "ticket" and i["state"] == "review" and i["key"] not in covered and r.get("pid"):
                    runs.setdefault((r["pid"], r.get("pid_start")), []).append(dict(i))
            installed = dict(self.hub._data["installed"])
            locks = dict(self.hub._data["locks"])
        for (pid, started), items in runs.items():
            m = items[0]["review_run"].get("unit") or (
                items[0]["key"] if items[0].get("wave_held") else sbqueue.map_of(items[0]["key"]))
            if m in self.reviews or not started or hub_agents._proc_start(pid) != started and not self._all_said(
                    {"files": {i["key"]: i.get("review") for i in items}, "fit": items[0]["review_run"].get("fit")}) and not self._fix_of(
                    [i["key"] for i in items], self.hub._fresh_tickets() or []):
                continue  # never adopt a pid ps cannot tie to the review: it may be another process by now
            r = items[0]["review_run"]
            lock = next(((k, v["by"]) for k, v in locks.items() if v.get("by") == hub_run.REVIEW_BY + m), None)
            repo = r.get("repo")
            self.reviews[m] = {"p": hub_agents._Adopted(pid, started), "adopted": True, "agent": r.get("agent"),
                               "inst": dict(installed.get(r.get("agent")) or {}), "log": r.get("log"),
                               "start": r.get("start") or 0, "files": {i["key"]: i.get("review") for i in items},
                               "keys": [i["key"] for i in items], "limit": r.get("limit") or hub_base.review_limit(len(items)),
                               "fit": r.get("fit"), "at": r.get("at") or self.hub.now(),
                               "tree": r.get("tree"), "repo": r.get("repo"),
                               # an older hub's whole-review lock stays its; else its plays' holder, freed if left
                               "unity": {"lock": lock[0], "by": lock[1], "held": True} if lock else
                               {"lock": self.kinds.of(repo).lock(repo), "by": hub_run.PLAY_BY + m} if repo else None}
            was = str(items[0].get("note") or "")  # it names who built the work and who reviews it (ticket 290)
            was = was.split(", started before the hub restarted")[0] if was.startswith("the review runs on") else \
                "the review runs on {}".format(r.get("agent"))
            self.reviews[m]["note"] = was
            for i in items:
                self._update(i["key"], note=was + ", started before the hub restarted")

    def _due_features(self, m: str, items: Sequence[Item], rows: Mapping[str, Row], covered: Collection[str],
                      paused: bool, now: bool) -> tuple[dict[str, list[Item]], dict[str, str], dict[str, dict[str, Any]]]:
        """The reviews due on map `m`, set `gate=feature` (ticket 375), from its queue `items`: ({review -> its
        tickets}, {landed ticket -> its feature}, {landed ticket -> what its review waits for}). A ticket judged alone
        (sbqueue.feature_of) has a review of its own at once, under its own key. The map's one other review at a time,
        under the map's key, holds one feature, oldest landing first, FEATURE_TICKETS tickets at most: due when none of
        its tickets is queued or at work, when that many landed, FEATURE_AFTER after its first landed, when a stopped
        hub left one in `review`, or when the owner asked (`now`; a feature that waits for another's review keeps the
        asking). `items` are copies."""
        t = self.hub.now()
        groups: dict[str, list[Item]] = {}
        ready: dict[str, list[Item]] = {}
        busy: dict[str, dict[str, int]] = {}
        judged: list[Item] = []  # unclosed or marked down: they go along to be ended once closed, and make nothing due
        for i in items:
            name = sbqueue.feature_of(rows.get(i["key"]))
            if i["state"] in ("landed", "review"):
                if i["key"] in covered or i.get("done_when_changed"):
                    continue
                if sbqueue.judged(i):
                    judged.append(i)
                elif name is None:
                    groups[i["key"]] = [i]
                else:
                    ready.setdefault(name, []).append(i)
            elif name is not None:
                word = self._holds_review(i, paused)
                if word:
                    count = busy.setdefault(name, {})
                    count[word] = count.get(word, 0) + 1
        features = {i["key"]: name for name, g in ready.items() for i in g}
        asked = (set(features) if now else self.review_asked.get(m, set())) & set(features)
        self.review_asked.pop(m, None)
        if asked:
            self.review_asked[m] = asked

        def since(g: Sequence[Item]) -> float:
            return min(i.get("landed_at") or t for i in g)

        def left(i: Item) -> bool:  # not in `review`: one a stopped hub left there goes first
            return i["state"] != "review"
        due = [sorted(g, key=lambda i: (left(i), i.get("landed_at") or t))[:hub_base.FEATURE_TICKETS]
               for name, g in ready.items()
               if name not in busy or len(g) >= hub_base.FEATURE_TICKETS or t - since(g) >= hub_base.FEATURE_AFTER
               or any(not left(i) or i["key"] in asked for i in g)]
        running = m in self.reviews
        if not running and due:
            groups[m] = min(due, key=lambda g: (left(g[0]), since(g))) + judged
        elif not running and judged and not busy:
            groups[m] = judged
        taken = {i["key"] for i in groups.get(m, ())}
        holds = {i["key"]: {"feature": name, **({"reviewing": True} if running else busy.get(name, {}))}
                 for name, g in ready.items() for i in g if i["state"] == "landed" and i["key"] not in taken}
        return groups, features, holds

    def _start_reviews_locked(self, now: bool, only: str | None = None) -> list[str]:
        self._adopt_reviews()
        self._play_locks_left()
        with self.hub._lock:
            unread = self.hub._tcache[1] is None and any(
                i["kind"] == "ticket" and i["state"] in ("landed", "review") for i in self.hub._data["queue"]["items"])
        if unread and self.hub._fresh_tickets() is None:  # a new hub: the rows say how a map is reviewed
            return []
        with self.hub._lock:
            types = {sbqueue.key(t): t for t in self.hub._tcache[1] or []}
            by_feature: dict[str, list[Item]] = {t["map"]: [] for t in types.values() if t.get("gate")}
            q = self.hub._data["queue"]
            covered = {k for rv in self.reviews.values() for k in rv["keys"]}
            groups, busy = {}, {}
            landed: dict[str, list[str]] = {}  # map -> its landed tickets no review holds
            for i in q["items"]:
                if i["kind"] != "ticket":
                    continue
                m, st = sbqueue.map_of(i["key"]), i["state"]
                if st in ("landed", "review") and i.get("wave_held"):
                    # a wave member has its own review, started when its own work is done, not the map's (ticket 275)
                    if i["key"] not in covered and not i.get("wave_clean") and not i.get("done_when_changed"):
                        groups[i["key"]] = [dict(i)]
                elif m in by_feature:
                    by_feature[m].append(dict(i))
                elif st in ("landed", "review") and i["key"] not in covered and not i.get("done_when_changed"):
                    groups.setdefault(m, []).append(dict(i))
                    if st == "landed" and not sbqueue.flagged(i):
                        landed.setdefault(m, []).append(i["key"])
                else:
                    word = self._holds_review(i, q["paused"])
                    if word:
                        count = busy.setdefault(m, {})
                        count[word] = count.get(word, 0) + 1
            # a ticket left in `review` (its review was running when the hub stopped) has its review started again;
            # a landed research or gate ticket is judged at once: what waits on it starts only after its verdict
            t = self.hub.now()
            # an unclosed ticket is judged already (only its close is left): it stays in its map's group, which ends it
            # once it is closed, but it never makes the group due
            # (so is one the review marked down: only the owner's close is left)
            new = {m: [i for i in g if not sbqueue.judged(i)] for m, g in groups.items()}
            groups = {m: g for m, g in groups.items() if m not in self.reviews and (
                now or m not in busy or len(new[m]) >= hub_base.REVIEW_AFTER_TICKETS
                or t - min((i.get("landed_at") or t for i in new[m]), default=t) >= hub_base.REVIEW_AFTER
                or any(i["state"] == "review" or i["state"] == "landed"
                       and not sbqueue.frees_on_landing(types.get(i["key"])) for i in new[m]))}
        # why each landed ticket still waits: its map's running review, or the tickets its map's run has yet to end
        holds: dict[str, Mapping[str, Any]] = {
            key: {"reviewing": True} if m in self.reviews else busy.get(m, {})
            for m, keys in landed.items() if m not in groups for key in keys}
        alone: dict[str, str] = {}  # the key of a review a feature map's ticket has to itself -> its map
        features: dict[str, dict[str, Any]] = {}  # landed ticket -> {"feature": its feature}, on a feature map
        self.review_asked = {m: keys for m, keys in self.review_asked.items() if m in by_feature}
        for m, items in by_feature.items():
            got, names, waits = self._due_features(m, items, types, covered, q["paused"], now and only in (None, m))
            groups.update(got)
            alone.update({k: m for k in got if k != m})
            features.update({k: {"feature": name} for k, name in names.items()})
            landed[m] = [i["key"] for i in items if i["key"] in names and i["state"] == "landed"]
            holds.update(waits)
        for m in [m for m in self.counter_waits if m not in groups]:  # its review started, or its map is busy again
            del self.counter_waits[m]
        # a group of judged tickets alone only waits for their close: the cached list, read again every pass, shows it
        groups = {m: g for m, g in groups.items() if not all(sbqueue.judged(i) and i["key"] in types for i in g)}
        started = []
        rows = self.hub._fresh_tickets() if groups else None
        if rows is None:
            self._say_holds(holds)
            return started  # nothing is due, or the tickets could not be read: tried again at the next look
        by = {sbqueue.key(t): t for t in rows}
        for m, group in groups.items():
            if only is not None and alone.get(m, m) != only:
                continue
            if any(by.get(i["key"]) and self.runner.rebuild.busy(by[i["key"]]["repo"]) for i in group):
                continue  # the hub is about to restart on new code: no review starts on code it has not loaded
            entries = []
            for item in group:
                row = by.get(item["key"])
                if row is None:
                    if sbqueue.judged(item):  # closed since: by hand, or by the late resolve
                        self._end(item["key"], "done", note="landed, and its ticket is closed now")
                    else:
                        self._end(item["key"], "skipped", note="no longer open: it was resolved or dropped before its review")
                    continue
                if sbqueue.judged(item):  # judged already: it waits for its close alone
                    continue
                change = hub_base.done_when_change(item.get("done_when_lock"), row.get("done_when"), self.hub.now())
                if change:  # ticket 268: the review never reads a list its run was not handed; it waits for the owner
                    self._update(item["key"], done_when_changed=change, note=hub_base.done_when_note(change, landed=True),
                                 drop=("review_hold",))
                    continue
                entries.append((item, self._review_run(item, row), item.get("commit")))
            if not entries:
                continue
            pick = self._review_pick(m, entries, now or any(
                i["key"] in self.review_asked.get(m, ()) for i, _, _ in entries))
            if pick is None:
                until = self.counter_waits[m] + hub_agents.COUNTER_WAIT
                holds.update({i["key"]: {**features.get(i["key"], {}), "counter_until": until} for i, _, _ in entries})
                continue  # it waits for another program than the one that built the work (ticket 290)
            play = self._play_plan(m, entries)  # takes no lock: each of its plays does, for that play alone
            if play and pick["kind"] != "claude":  # ruling on 290: only the reading moves; Claude plays the build
                play = {"lock": play["lock"], "why": "this review runs on {}, which reads and judges the code; Claude "
                         "plays the build in the Editor (the integrator's report under each ticket says what it "
                         "played)".format(hub_agents.PROGRAM_NAMES.get(pick["kind"], pick["kind"]))}
            try:
                rv = self.runner.review_start(entries, **({"play": play} if play else {}), agent=pick)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
                self._play_free({"unity": play})
                repo = entries[0][1]["t"]["repo"]
                if (isinstance(e, KeyError) and "cannot fill" in str(e) and self.runner.rebuild.mine(repo)
                        and self._restart_once(repo, str(e))):
                    # the template names a field this running code lacks: restart once, then try again, no 10-minute wait
                    self.runner.rebuild.ask(repo, "restart")
                    continue
                for item, _, _ in entries:
                    self._apply(item, self._review_unstarted(item, "{}: {}".format(type(e).__name__, e)))
                continue
            rv["at"] = self.hub.now()
            rv["unity"] = play
            self.hub.lock_waited.pop((play or {}).get("by") or "", None)  # its map's earlier review's waits
            rv["note"] = pick["note"]
            self.counter_waits.pop(m, None)
            self.reviews[m] = rv
            started.append(alone.get(m, m))
            # its process on record, as a worker's: a hub that restarts while it runs adopts it (_adopt_reviews)
            pid = getattr(rv["p"], "pid", None)
            record = {"pid": pid, "pid_start": hub_agents._proc_start(pid) if pid else None, "agent": rv["agent"],
                      "log": rv["log"], "start": rv["start"], "limit": rv["limit"], "fit": rv.get("fit"),
                      "at": rv["at"], "tree": rv.get("tree"), "repo": rv.get("repo"),
                      **({"unit": m} if m in alone else {})}
            for item, _, _ in entries:
                self._update(item["key"], state="review", review=rv["files"][item["key"]], review_run=record,
                             note=pick["note"], drop=("review_hold",))
            # tickets of the map that landed after this look wait for this review
            holds.update({key: {**features.get(key, {}), "reviewing": True} for key in landed.get(m, ())
                          if key not in rv["keys"]})
        self._say_holds(holds)
        return sorted(set(started))

    def _review_pick(self, m: str, entries: Sequence[tuple[Item, Run, str | None]], now: bool) -> dict[str, Any] | None:
        """The agent a map's review starts on (ticket 290): an installed agent of another program than the one that
        built its tickets (each item's runner, read through the installed agents' kinds), with room for it as the
        queue measures room. Claude's work goes to Codex on its Opus model first, then agy on its Neon; Codex's or
        agy's to Claude on Opus; a run built by more than one program to the program that built fewest of them.
        None while no such agent has room: the review waits up to COUNTER_WAIT, then (or at once on the owner's
        Review now, or when none of them can have room before that wait ends) it runs where it can, its note saying it is not a counter-review. Returns {name, inst, kind,
        model (a tier or a model id), counter, built, note}."""
        with self.hub._lock:
            installed = {k: dict(v) for k, v in (self.hub._data.get("installed") or {}).items()}
            q = self.hub._data["queue"]
            load = self._load([i for i in q["items"] if i["state"] == "running"])
            pool = hub_usage.pool(q)
        for rv in self._reviewing():  # a running review takes a worker's place on its agent
            load.setdefault(str(rv.get("agent") or ""), [0, 0.0])[0] += 1
        built: dict[str, int] = {}
        for item, _, _ in entries:
            k = hub_agents.program_of(item.get("runner"), installed)
            built[k] = built.get(k, 0) + 1
        made = hub_agents.program_names(built)
        clock = self.hub.now()
        names = pool + [n for n in sorted(installed) if n not in pool]
        whys: list[str] = []

        def room(kind: str) -> tuple[str, dict[str, Any]] | None:
            best = None
            for n in names:
                inst = installed.get(n)
                if not inst or hub_agents.driver_for(inst).kind != kind or not hub_agents.driver_for(inst).can_review:
                    continue
                score, _, why = self._fit(n, inst, hub_agents.REVIEW_TIER.get(kind, "opus"), load, clock)
                if score is not None and (best is None or score > best[0]):
                    best = (score, n, inst)
                elif score is None:
                    whys.append(str(why) if why else "{} is busy".format(n))
            return (best[1], best[2]) if best else None

        def chosen(name: str, inst: dict[str, Any], counter: bool, why: str = "") -> dict[str, Any]:
            kind = hub_agents.driver_for(inst).kind
            model = hub_usage.model_for(inst, hub_agents.REVIEW_TIER.get(kind, "opus"))
            by = hub_agents.PROGRAM_NAMES.get(kind, kind)
            note = "the review runs on {} ({}, {}): {} built the work, {} reviews it".format(name, by, model, made, by)
            if not counter:
                note += "; not a counter-review: " + (why or "{} built every ticket".format(by))
            return {"name": name, "inst": inst, "kind": kind, "model": model, "counter": counter, "built": built,
                    "note": note}

        wanted = [k for k in hub_agents.counter_order(built) if any(
            hub_agents.driver_for(e).kind == k for e in installed.values())]
        for kind in wanted:
            got = room(kind)
            if got:
                return chosen(*got, counter=True)
        since = self.counter_waits.setdefault(m, clock)
        others = ", ".join(hub_agents.PROGRAM_NAMES.get(k, k) for k in wanted)
        why = ("no other program than {} is installed".format(made) if not wanted else
               "{} had no room{}".format(others, ": " + "; ".join(dict.fromkeys(whys)) if whys else ""))
        # each of them out past the wait's end (at its limit, signed out, no sandbox): waiting would change nothing
        out = bool(wanted) and all((e.get("limited_until") or 0) > since + hub_agents.COUNTER_WAIT
                                   or e.get("login") == "expired" or e.get("no_sandbox")
                                   for e in installed.values() if hub_agents.driver_for(e).kind in wanted)
        if not now and not out and clock - since < hub_agents.COUNTER_WAIT:
            note = "the review waits for another program than {}, which built the work: {}; from {} it runs where it " \
                   "can, not a counter-review".format(made, why, hub_usage._hm(since + hub_agents.COUNTER_WAIT))
            for item, _, _ in entries:
                if item.get("note") != note:
                    self._update(item["key"], note=note)
            return None
        if now and clock - since < hub_agents.COUNTER_WAIT:
            why += "; the owner asked for the review now" if now else "; none of them can within {} minutes".format(
                hub_agents.COUNTER_WAIT // 60)
        else:
            why += "; it waited {} minutes".format(hub_agents.COUNTER_WAIT // 60)
        name, inst = self.runner._review_agent({"agent": entries[0][0].get("runner")})
        return chosen(name, inst, counter=hub_agents.driver_for(inst).kind in hub_agents.counter_order(built), why=why)

    def _restart_once(self, repo: str, error: str) -> bool:
        """True the first time `error` (a template naming a field the hub cannot fill) is seen for `repo`, and noted
        in the hub's home so the restarted hub, meeting the same error, falls back to the recheck instead of looping."""
        path = self.hub.home / "restart-asked.json"
        try:
            seen = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        if not isinstance(seen, dict) or seen.get(repo) == error:
            return False
        seen[repo] = error
        try:
            self.hub.home.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(seen), encoding="utf-8")
        except OSError:
            return False  # it could not be noted: no restart that might repeat
        return True

    def _review_end(self, rv: Review, over: bool) -> None:
        """Each ticket the ended second pass held is judged from its own review file; then how they fit together
        goes on the run board and on each ticket it names (`_fit_end`). A feature's review first writes what it found
        as one fix ticket (`_fix_ticket`), so nothing closes before its open lines are in the queue."""
        try:
            moved = self._fix_ticket(rv, over)
        except TicketsUnread:
            raise
        except Exception as e:  # not written or not queued: each short ticket lands flagged, for the owner
            moved = {}
            print("sb hub queue: fix ticket for {}: {}: {}".format(sbqueue.map_of(rv["keys"][0]), type(e).__name__, e),
                  file=sys.stderr, flush=True)
        unread = False
        try:
            self._judge_reviewed(rv, over, moved)
        except TicketsUnread:  # those judged so far have ended; the rest, and how they fit, come with the next try
            unread = True
            raise
        finally:
            if not over and not unread:
                self._fit_end(rv)

    @staticmethod
    def _fix_of(keys: Collection[str], rows: Iterable[Row]) -> Row | None:
        """The open fix ticket a review of any of these tickets left (its row's `fixes`), or None."""
        nums = {int(k.rsplit("#", 1)[1]) for k in keys}
        return next((t for t in rows if t["map"] in {sbqueue.map_of(k) for k in keys}
                     and nums & set(t.get("fixes") or ())), None)

    def _fix_ticket(self, rv: Review, over: bool) -> dict[str, int]:
        """What the ended review of a feature found (a `gate=feature` map, ticket 376), written as ONE ticket on the
        map and put first in the queue: {short ticket's key -> the fix ticket's number} for each whose open lines it
        holds. {} when nothing is to be fixed; one that could not be written or queued raises, and those land flagged. The
        fix ticket is `gate=ticket`, so its own review never comes here. It names the tickets its review is finished
        with (`fixes`): a restart in the middle finds it by them and writes no second one. A ticket with no verdict (its review
        runs again), one sent to a pass on main (its code needs no edit) and one with no line to move stay out."""
        rows = self.hub._fresh_tickets()
        if rows is None:
            raise TicketsUnread
        by = {sbqueue.key(t): t for t in rows}
        with self.hub._lock:
            items = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"]
                     if i["key"] in rv["keys"] and i["state"] == "review" and not i.get("wave_held")}
        reviewed: list[Row] = []
        short: list[tuple[Row, str | None, list[str], str]] = []
        for key in rv["keys"]:
            t, item, path = by.get(key), items.get(key), rv["files"].get(key)
            if not (t and item and path) or t.get("gate") != "feature" or sbqueue.feature_of(t) is None:
                continue
            try:
                text = Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lines = sbqueue.short_lines(text, t.get("done_when"))
            if sbqueue.review_verdict(text) is None or lines is not None and (
                    not lines or self.kinds.of(t["repo"]).review_pass(t["repo"], text)):
                continue
            reviewed.append(t)
            if lines:
                short.append((t, item.get("commit"), lines, path))
        try:
            fit = [] if over or not rv.get("fit") else sbqueue.fit_changes(
                Path(rv["fit"]).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            fit = []
        if not reviewed or not (short or fit):
            return {}
        m = reviewed[0]["map"]
        keys = [sbqueue.key(t) for t in reviewed]
        fix = self._fix_of(keys, rows)
        if fix is None:
            new = sbqueue.fix_ticket(sbqueue.feature_of(reviewed[0]), reviewed, short, fit)
            said = self.sbmap("new", m, "--title", new["title"], "--why", new["why"], "--question", new["question"],
                              "--done-when", new["done_when"], "--paths", ",".join(new["paths"]), "--tier", "smart",
                              "--gate", "ticket", "--fixes", ",".join(str(int(t["num"])) for t in reviewed),
                              *(x for s in new["start"] for x in ("--start", s)),
                              *(("--layer", new["layer"]) if new["layer"] else ()), "--literal", "--not-a-duplicate",
                              "--no-sync")
            rows = self.hub._fresh_tickets()  # read back: a slow sbmap may have written it
            if rows is None:
                raise TicketsUnread  # the next try finds what was written by its `fixes`
            fix = self._fix_of(keys, rows)
            try:
                if fix is None:
                    raise OSError("the fix ticket could not be read back: " + hub_base.firstline(said[2] or said[1]))
                self._queue_first(sbqueue.key(fix))
            except Exception:  # left open it would be built beside the second tries of the same lines
                file = re.match(r"\d+", Path(said[1].strip()).name) if said[0] == 0 else None  # `new` prints its file
                num = fix["num"] if fix else file and file.group()
                if num:
                    self.sbmap("set", m, "{:03d}".format(int(num)), "status=out-of-scope")
                raise
        else:
            self._queue_first(sbqueue.key(fix))
        return {sbqueue.key(t): int(fix["num"]) for t, _, lines, _ in short
                if all(l in fix["done_when"] for l in lines)}

    def _fit_end(self, rv: Review) -> None:
        """A map review's fit file (sbqueue.FIT): its lines go on the map's run board under one heading, and each
        line naming a ticket the review held goes on that ticket as one comment. Changes no ticket's status."""
        try:
            text = Path(rv["fit"]).read_text(encoding="utf-8", errors="replace") if rv.get("fit") else ""
        except OSError:
            text = ""
        found = sbqueue.fit_findings(text)
        if not found:
            return
        m = sbqueue.map_of(rv["keys"][0])
        stamp = datetime.fromtimestamp(self.hub.now()).strftime("%Y-%m-%d %H:%M")
        board = self._board(m)
        if board:
            try:
                with open(board, "a", encoding="utf-8") as f:
                    f.write("\n## How the tickets fit together, {}\n\n{}\n\nReview: {}\n".format(
                        stamp, "\n".join(l for l, _ in found), rv["fit"]))
            except OSError as e:
                print("sb hub queue: fit for {}: {}".format(m, e), file=sys.stderr, flush=True)
        held = {int(k.rsplit("#", 1)[1]) for k in rv["keys"]}
        for num in sorted(held):
            lines = [l for l, nums in found if num in nums]
            if lines:
                self.sbmap("comment", m, "{:03d}".format(num), "--text",
                           "The Opus review of the map's tickets together found:\n  {}\n  Review: {}".format(
                               "\n  ".join(lines), rv["fit"]))

    def _judge_reviewed(self, rv: Review, over: bool, moved: Mapping[str, int]) -> None:
        for key in rv["keys"]:
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"]
                             if i["key"] == key and i["state"] == "review"), None)
                if item is not None:
                    if key in self.undoing:  # its landing is being backed out: judged later, if it stays
                        raise TicketsUnread("its landing is being backed out for a later one")
                    self.closing.add(key)
            if item is None:
                continue
            try:
                self._judge_one(item, rv, over, moved.get(key))
            finally:
                with self.hub._lock:
                    self.closing.discard(key)

    def _judge_one(self, item: Item, rv: Review, over: bool, moved: int | None) -> None:
        """Put the ended review's verdict on one of its tickets."""
        key = item["key"]
        found, row = self._row(key)
        if not found:
            raise TicketsUnread
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while its review ran")
            return
        run = self._review_run(item, row)
        res = self.runner.review_end(item, run, item.get("commit"), item.get("checked") or "",
                                     item.get("checks") or [], rv, over, moved)
        self._apply(item, res)
        if (res["state"] == "done" or res.get("flagged")) and res["commit"]:  # after a second try, both tries' changes count
            self.runner.rebuild_after(row["repo"], (item.get("redo") or {}).get("base") or item.get("base_sha"),
                                      res["commit"])

    def _close_off(self) -> None:
        """Once a day, while the queue holds anything besides close-off jobs, queue the morning close-off for
        the next CLOSE_OFF_AT: a job (the pool's agent, sonnet) that writes the morning note into the shared
        run folder <date>-close-off, checks and summarises each map that had items, then clears finished
        items. Its prompt is templates/close-off.md."""
        if not self.close_off:
            return
        now = self.hub.now()
        at = hub_base.next_clock("{:02d}:{:02d}".format(*hub_base.CLOSE_OFF_AT), now)
        day = datetime.fromtimestamp(at).strftime("%Y-%m-%d")
        with self.hub._lock:
            q = self.hub._data["queue"]
            if any(not i.get("close_off") for i in q["items"]) and not self.hub.inbox.timer_seen("close_off", day):
                self.hub.inbox.timer_set("close_off", day, now)  # one row a day: the row is also the record of the day
                self.hub.timers_kick = True
            day = q.get("close_off_due")  # a fired row's day
            if not day:
                return
            q.pop("close_off_due", None)  # marked before the template is read, as the day was
            others = [i for i in q["items"] if not i.get("close_off")]
            if not others:
                self.hub.inbox.timer_clear("close_off", day)  # nothing to close off: asked again when something is queued
                self.hub._save()
                return
            maps = sorted({i.get("map") or i["key"].rsplit("#", 1)[0] for i in others if i["kind"] == "ticket"})
            self.hub._save()
        try:
            template = sbqueue.template_text(hub_base.CLOSE_OFF)
        except OSError as e:
            print("sb hub queue: close-off template: {}".format(e), file=sys.stderr, flush=True)
            return
        prompt = (template.replace("{date}", day).replace("{port}", str(self.port))
                  .replace("{hub_script}", str(hub_base.SBHUB))
                  .replace("{maps}", "\n".join("- " + m for m in maps) or "- (none: only jobs ran)"))
        folder = self.hub.home / "close-off"  # its working folder: it changes no repo
        folder.mkdir(parents=True, exist_ok=True)
        try:
            self.hub._queue_job(str(folder), str(folder), prompt, None, "sonnet", "close-off", not_before=at,
                                close_off=True)
        except ValueError:
            pass  # already queued

    def _final_review(self) -> None:
        """When the last ticket item has ended: with `final_review` on, one review job per touched repo."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            if any(i["kind"] == "ticket" and i["state"] in ("queued", "asks", "landed", "review", "handed") + hub_base.BUSY
                   and not sbqueue.flagged(i) for i in q["items"]):
                return
            bases, q["bases"] = q.get("bases") or {}, {}
            if not bases:
                return
            # with a pool the review goes where it fits; with one agent, on it
            on, agent = q.get("final_review"), q["agent"] if len(hub_usage.pool(q)) <= 1 else None
            q["version"] += 1
            self.hub._save()
        for repo, b in bases.items():
            if not on:
                break
            try:
                self.hub._queue_job(b["project"], repo, hub_run.REVIEW_PROMPT.format(b["sha"]), agent, "opus",
                                    "final-review-" + Path(repo).name, hub=True)
            except ValueError:
                pass  # already queued


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_editors  # noqa: E402
import sbqueue  # noqa: E402
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_kinds  # noqa: E402
import hub_run  # noqa: E402
import hub_usage  # noqa: E402
from hub_sup_base import Item, Row, Run, Review, Result  # noqa: E402
