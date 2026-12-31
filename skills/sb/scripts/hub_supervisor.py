# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The queue's loop (class Supervisor): one pass starts, checks, lands and reviews. Its parts are the hub_sup_*.py files."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, TypedDict, cast

import sbhub_snapshot
import sbqueue
import hub_base
import hub_caches
import hub_runfiles
from hub_sup_base import Base
from hub_sup_accounts import Accounts
from hub_sup_landing import Landing
from hub_sup_mending import Mending
from hub_sup_bundles import Bundles
from hub_sup_reviews import Reviews
from hub_sup_starts import Starts
from hub_sup_base import Item, Run, StepError

CLEAR_QUIET_EVERY = 10 * 60  # s between the supervisor's own clears of the board's quiet rows (ticket 252)


class TickError(TypedDict):
    """queue["tick_error"] (_show_tick_error, ticket 224): the queue loop's last pass ended in this error, `passes` in a
    row, since `since`. Absent once a pass ends well."""
    error: str
    passes: int
    since: float


class FailingStep(TypedDict):
    """queue["failing_steps"][name] (_step_stuck): a step that failed the same way TICK_FAILS passes in a row, kept for
    the board's Run tab until it runs clean; `asked` is the owner's question (None when the hub restarted instead)."""
    error: str
    since: float
    asked: str | None


STUCK_BEHIND = re.compile(r"^blocked: after .*\(([^\s(),]+#\d+), [^()]*\): the map is stuck on it$")


def resolved_in_vault(key: str) -> bool:
    """Whether the ticket's note says it was resolved; a closed map is archived under <repo>/archive/<map>."""
    project, _, rest = key.partition("/")
    return any(hub_run.closed_note(k)[1].startswith("resolved") for k in (key, "{}/archive/{}".format(project, rest)))


TIME_NOTE = (
    "this run is stopped in {} minutes. Start no new long check and wait for none: the hub runs the full checks itself. "
    "If your Done when is met, commit now with the ticket line, write your report and end. If it is not, never commit half "
    "of it as if it were done: finish the smallest part that meets it, or bring your progress file up to date so the next "
    "try goes on from there. Work that is committed and reported, with nothing left unsaved, is judged even when time runs out.")


class Supervisor(Starts, Reviews, Bundles, Mending, Landing, Accounts, Base):
    """Runs tonight's queue, one pass per `tick()` (every TICK_EVERY s from `serve`; tests call it).

    It owns each item's state from its worker's process and the verdict checked in code: nothing waits on
    a worker reaching the hub. Every state change happens under the hub's lock; sbmap, git and the workers
    run outside it. The workers' Popen handles live here, in memory: a `running` item with none (the hub
    restarted) has its leftover process group killed, its claim released, and is queued again."""

    def restart_hold(self, root: str | Path) -> str | None:
        """What a hub restart would cut now, in words (Rebuild.held), or None: a ticket checking or landing in any repo
        (rechecks too), one the tick lands or hands now, a worker of the hub's own repo, a stage or a review in
        any repo. Chats that build a ticket are their own processes and are not cut."""
        root = os.path.realpath(str(root))
        with self.hub._lock:
            items = [dict(i) for i in self.hub._data["queue"]["items"]
                     if i["state"] in ("running", "integrate", *hub_base.CHECKING)
                     and i.get("runner") != hub_state.CHAT_RUNNER]
        judged = sorted(set(self.judging) | set(self.checkers) | {i["key"] for i in items
                                                                   if i["state"] in hub_base.CHECKING})
        if judged:  # its checks or landing run now, on a check thread or in the tick
            return ("the build check of " + Path(judged[0]).name if judged[0].startswith("build:") else
                    "the checks of " + judged[0])
        for item in items:
            key, run = item["key"], self.procs.get(item["key"]) or {}
            if item.get("integrate") or item["state"] == "integrate":
                return "the {} stage of {}".format(self.kinds.of(
                    (item.get("integrate") or {}).get("repo") or item.get("repo")).name, key)
            # a worker of the hub's repo, or its item still running once its worker ended (being judged)
            repo = item.get("repo") or (run.get("t") or {}).get("repo") or item.get("project")
            if repo and os.path.realpath(str(repo)) == root:
                return "the worker on " + key
        for m, rv in sorted(self.reviews.items()):
            if self.hub.now() < rv.get("read_again", 0) and self._all_said(rv):
                continue  # it ended and waits for the ticket list: the next hub judges it from its files as well
            return "the review of " + m
        return None

    def builds_in(self, root: str | Path) -> bool:
        """A worker the hub started runs in `root`: a restart that waits for it holds nothing else up (Rebuild.first)."""
        root = os.path.realpath(str(root))
        with self.hub._lock:
            return any(i["state"] == "running" and not i.get("integrate") and i.get("runner") != hub_state.CHAT_RUNNER
                       and os.path.realpath(str(i.get("repo") or i.get("project") or os.sep)) == root
                       for i in self.hub._data["queue"]["items"])

    def run(self, every: float = hub_base.TICK_EVERY) -> None:
        """The daemon thread `serve` starts: find the agents once if none are known, then tick forever."""
        with self.hub._lock:
            scan = not self.hub._data["installed"]
        if scan:
            self.hub.agents_scan()
        threading.Thread(target=self._look_loop, daemon=True).start()  # not in the tick: a check blocks the tick
        while not self.stopped:
            try:
                self.tick()
                self._tick_ok()
            except Exception as e:  # one bad pass never stops the queue
                self._tick_failed(e)
            self.hub.queue_kick.wait(every)  # or sooner, when the owner changes the queue (a resume)
            self.hub.queue_kick.clear()

    def _tick_ok(self) -> None:
        """A pass ended well: the loop's last error is forgotten and the board's line goes."""
        self.tick_error = [None, 0, None]
        with self.hub._lock:
            q = self.hub._data["queue"]
            if "tick_error" in q:
                del q["tick_error"]
                q["version"] += 1
                self.hub._save()

    def _show_tick_error(self, new: bool) -> None:
        """queue["tick_error"]: the error, the passes in a row and since when, for the board (ticket 224). Written from the
        first failed pass; the count moves the version each pass but is saved with the error's first pass only."""
        sig, n, since = self.tick_error
        try:
            with self.hub._lock:
                q = self.hub._data["queue"]
                q["tick_error"] = TickError(error=sig or "", passes=n, since=since or 0.0)
                q["version"] += 1
                if new:
                    self.hub._save()
        except Exception as e2:  # noting it must not end the loop it reports on
            print("sb hub queue: could not note the failing pass: {}: {}".format(type(e2).__name__, e2),
                  file=sys.stderr, flush=True)

    def _tick_failed(self, e: Exception) -> None:
        """A pass of the queue ended in an error. A new error is printed once, with where it came from. The same one
        TICK_FAILS passes in a row means nothing starts, ends or lands until something changes (the night of
        2026-12-02: 5,755 passes, 14 hours): when the checkout holds newer hub code than this process runs, the hub
        restarts onto it, once per error; otherwise, or when that restart did not clear it, the owner is told."""
        sig = "{}: {}".format(type(e).__name__, e)
        new = sig != self.tick_error[0]
        if new:
            self.tick_error = [sig, 0, self.hub.now()]
            print("sb hub queue: {}\n{}".format(sig, "".join(traceback.format_exception(e)).rstrip()),
                  file=sys.stderr, flush=True)
        self.tick_error[1] += 1
        n, since = self.tick_error[1], self.tick_error[2]
        self._show_tick_error(new)
        if n % 360 == 0:  # about every half hour: the log says it goes on, without a line per pass
            print("sb hub queue: {} ({} passes in a row)".format(sig, n), file=sys.stderr, flush=True)
        if n != hub_base.TICK_FAILS:
            return
        rb = self.runner.rebuild
        stale = rb.stale()
        if stale and self._restart_once("queue loop " + str(rb.root), sig):
            print("sb hub queue: {} passes failed the same way and the hub's code on disk is newer: restarting"
                  .format(n), file=sys.stderr, flush=True)
            rb.ask(rb.root, "restart", now=True)  # a stuck loop ends no worker: waiting for them would never end
            return
        rb._tell("The queue loop has failed the same way {} passes in a row since {}: {}. Nothing starts, ends or "
                 "lands until it is fixed.{}".format(n, time.strftime("%H:%M", time.localtime(since)), sig,
                 " A restart onto the hub's newer code did not clear it." if stale else ""))

    def _look_loop(self) -> None:
        """Each kind's look (a dialog in its tool) on a thread of its own: the tick is held for as long as a check runs
        (a compile is the case a dialog freezes), and a look in it would wait the whole check."""
        while not self.stopped:
            for kind in self.kinds.all():
                try:
                    kind.look(self)
                except Exception as e:
                    print("sb hub: {} look: {}: {}".format(kind.name, type(e).__name__, e), file=sys.stderr, flush=True)
            time.sleep(hub_kinds.LOOK_EVERY)

    def _kinds_watch(self) -> None:
        """Each kind's watch between ticks (a tool that does not answer, asked again; what it held, freed)."""
        for kind in self.kinds.all():
            kind.watch(self)

    def stop(self) -> None:
        """Kill every worker's process group; their items are queued again when the hub next starts."""
        self.stopped = True
        for th in self.probing:
            th.join(timeout=5)
        for run in list(self.procs.values()):
            if getattr(run["p"], "sure", True):  # an adopted pid ps could not confirm is never killed
                hub_agents._kill_group(run["p"], grace=1)
        self.procs.clear()
        for rv in list(self.reviews.values()):  # its items stay `review`: the next hub starts the review afresh
            if rv.get("ended_over") is None and getattr(rv["p"], "sure", True):  # an ended or unconfirmed pid: another's by now
                hub_agents._kill_group(rv["p"], grace=1)
            hub_git.drop_review_tree(rv)
        self.reviews.clear()

    def tick(self) -> None:
        """One pass: its steps in order, each under _step, so one that raises is logged and the steps after it still
        run (ticket 239: one step's KeyError stopped every pass for 8 hours). A step that needs an earlier one is
        skipped for this pass when that one failed; each such call says why."""
        self.passes += 1
        self.pass_steps = (set(), set())
        self.pass_repo_fails = set()
        step = self._step
        if not self.unlanded:
            step(self._unland)
        step(self.hub.tickets, name="tickets")  # keeps the page's ticket cache fresh and seeds the queue (both cached)
        step(self._watch)
        step(self._reap)
        step(self._timers)  # every TIMERS_EVERY seconds: a due timer adds one event; nothing starts here
        step(self.hub.next_turns, name="next turns")  # a dead asker's place in line, a next turn past its time
        step(self._stop_rechecks)  # before _rechecks, so a stopped ticket never lands again
        step(self._resume_checks)  # a check or landing an earlier hub left goes on, with no worker
        step(self._left_landings)  # a lock a failed landing kept is let go
        step(self._reviews)  # a review that ended is judged before the night's end is looked for
        step(self._final_review)
        step(self._close_off)
        step(self._settle_night, False)  # a night that stops starts nothing new
        if not self.stopped:
            step(self._held_builds)
            step(self._kinds_watch)
            step(self._undo_watch)
            step(self.copies.watch, name="editor copies")  # another computer's editor folder follows main's finished landings
            step(self._wave_release)
            step(self._rechecks)
            step(self.hub.orphans, name="orphans")  # a hand-off whose chat is gone goes on before anything waits on it
            step(self._handoffs)
            step(self._chat_dones)
            step(self._free_chains)  # a chain stuck on a ticket that has since landed or closed is queued again
            step(self._reviews)  # and one a recheck asked for starts at once
            step(self._probe)
            step(self._codex_usage)
            step(self._agy_list)
            step(self._sandbox_checks)
            # a redo or retry the steps above queued for a stopping night never starts. Skipped _start when this
            # settle failed: a stopping night's queued items would start, the one thing the settle is there to stop
            if step(self._settle_night, False):
                step(self._start)
        step(self._done_elsewhere)  # after _free_chains: what waited on a ticket closed by hand is queued first
        step(self._sample_usage)
        step(self._set_waits)
        step(self._stall)
        # the night ends only after the board and the digest have read its items. Skipped the ending settle when the
        # digest failed: a night ended now would clear the run boards the digest has not written yet
        if step(self._digest):
            step(self._final_review)  # a last ticket the late _reviews judged: its final review joins the night first
            step(self._settle_night)
        step(self._night_note)
        step(self._worker_rows)
        step(self._clear_quiet)
        step(self._tidy)
        self._steps_settled()
        self._repos_settled()

    def _free_chains(self) -> None:
        """A ticket skipped only because the ticket before it in its map failed (`blocked: after ...: the map is
        stuck on it`) goes back in the queue once that ticket is no longer open: landed by a later try, landed or
        closed by hand, or dropped. Each (ticket, blocker) pair is queued once; one the queue leaves out stays
        skipped with its reason, and one the owner took out has another note and is never touched."""
        with self.hub._lock:
            items = [dict(i) for i in self.hub._data["queue"]["items"] if i.get("kind") == "ticket"]
        stuck: dict[str, str] = {}
        for i in items:
            m = STUCK_BEHIND.match(str(i.get("note") or "").split("\n", 1)[0]) if i["state"] == "skipped" else None
            if m:
                stuck[i["key"]] = m.group(1)
        if not stuck:
            return
        rows = self.hub._open_tickets()
        if not rows:  # sbmap failed or read nothing: never judge a blocker gone on that
            return
        open_ = {sbqueue.key(t) for t in rows}
        other = {i["key"] for i in items if i["state"] != "skipped"}  # a newer item of the key: it is not stuck
        free = sorted(k for k, root in stuck.items()
                      if k in open_ and root not in open_ and k not in other and (k, root) not in self.freed)
        if not free:
            return
        self.freed.update((k, stuck[k]) for k in free)
        out = self.hub.queue_add(free)
        print("sb hub queue: queued again, their blocker no longer open: {}".format(
            ", ".join(out.get("added") or []) or "none (left out)"), file=sys.stderr, flush=True)

    def _done_elsewhere(self) -> None:
        """A skipped or failed item whose ticket was resolved since, by a chat or by hand, reads done: the board shows
        how the ticket stands, not that this queue once left it out. It keeps the time it ended, so an old one does
        not count as today's work. A dropped ticket's item stays as it is."""
        with self.hub._lock:
            left = [i["key"] for i in self.hub._data["queue"]["items"]
                    if i.get("kind") == "ticket" and i["state"] in ("skipped", "failed")]
        rows = self.hub._open_tickets() if left else None
        if not rows:  # nothing to look at, or sbmap failed or read nothing: never judge a ticket closed on that
            return
        open_ = {sbqueue.key(t) for t in rows}
        for key in left:
            if key not in open_ and resolved_in_vault(key):
                self._update(key, state="done", already=True, note="finished outside the queue: its ticket is resolved")

    def _worker_rows(self) -> None:
        """A queue worker's row follows its item (Hub.worker_rows): the pid of each key whose worker process lives."""
        self.hub.worker_rows({k: run["p"].pid for k, run in list(self.procs.items()) if run["p"].poll() is None})

    def _clear_quiet(self) -> None:
        """Every CLEAR_QUIET_EVERY, the quiet rows leave the board (Hub.agents_clear_quiet), as the page's button does;
        no session is ever stopped or told."""
        now = self.hub.now()
        if now - self.quiet_at < CLEAR_QUIET_EVERY:
            return
        self.quiet_at = now
        self.hub.agents_clear_quiet()

    def _step(self, fn: Callable[..., object], *args: Any, name: str | None = None) -> bool:
        """Run one step of the tick; True when it returned. One that raises is told to _step_failed and the tick goes
        on with the next step."""
        step = name or str(getattr(fn, "__name__", "step")).lstrip("_")
        try:
            fn(*args)
        except (Exception, hub_base.StopAsked) as e:  # one failing step never stops the others (ticket 239), nor the loop
            self.pass_steps[0].add(step)
            self._step_failed(step, e)
            return False
        self.pass_steps[1].add(step)
        return True

    def _step_failed(self, name: str, e: BaseException) -> None:
        """A step raised. A new error of the step prints once with its traceback; the same one TICK_FAILS passes in a
        row puts the step on the board and tells the owner once (_step_stuck). Never raises itself."""
        try:
            sig = "{}: {}".format(type(e).__name__, e)
            rec = self.step_errors.get(name)
            if rec is None or rec["error"] != sig:
                rec = self.step_errors[name] = StepError(error=sig, passes=0, since=self.hub.now(), seen=0)
                print("sb hub queue: step {} failed (the other steps go on): {}\n{}".format(
                    name, sig, "".join(traceback.format_exception(e)).rstrip()), file=sys.stderr, flush=True)
            if rec["seen"] == self.passes:
                return  # a step the tick calls twice counts once a pass
            rec["seen"] = self.passes
            rec["passes"] += 1
            n = rec["passes"]
            if n % 360 == 0:  # about every half hour: the log says it goes on, without a line per pass
                print("sb hub queue: step {}: {} ({} passes in a row)".format(name, sig, n), file=sys.stderr, flush=True)
            if n == hub_base.TICK_FAILS:
                self._step_stuck(name, rec)
        except Exception as e2:
            print("sb hub queue: step {} failed, and so did noting it: {}: {}".format(name, type(e2).__name__, e2),
                  file=sys.stderr, flush=True)

    def _step_stuck(self, name: str, rec: StepError) -> None:
        """A step failed the same way TICK_FAILS passes in a row: what it does waits until it is fixed. When the
        checkout holds newer hub code the hub restarts onto it, once per error (as _tick_failed); otherwise the
        owner is asked once, and queue["failing_steps"] names the step and its error on the Run tab until it runs
        clean. A hub restarted onto the same failure does not ask again."""
        sig, since = rec["error"], rec["since"]
        with self.hub._lock:
            shown = cast(dict[str, FailingStep], self.hub._data["queue"].get("failing_steps") or {}).get(name)
        asked = shown["asked"] if shown and shown["error"] == sig else None
        rb = self.runner.rebuild
        stale = rb.stale()
        if stale and self._restart_once("queue step {} {}".format(name, rb.root), sig):
            print("sb hub queue: step {} failed {} passes the same way and the hub's code on disk is newer: restarting"
                  .format(name, rec["passes"]), file=sys.stderr, flush=True)
            rb.ask(rb.root, "restart", now=True)
        elif asked is None:
            text = ("The queue's step {} has failed the same way {} passes in a row since {}: {}. The other steps go "
                    "on; what {} does waits until it is fixed.{}").format(
                name, rec["passes"], time.strftime("%H:%M", time.localtime(since)), sig, name,
                " A restart onto the hub's newer code did not clear it." if stale else "")
            asked = self.hub.ask("hub", text, ["Got it", "Dismiss"], "Got it", 10 * 365 * 86400)["id"]
        with self.hub._lock:
            q = self.hub._data["queue"]
            q.setdefault("failing_steps", {})[name] = FailingStep(error=sig, since=since, asked=asked)
            q["version"] += 1
            self.hub._save()

    def _steps_settled(self) -> None:
        """After a pass: a step that ran clean and did not fail in it is forgotten, and its board line goes."""
        failed, clean = self.pass_steps
        ok = [n for n in self.step_errors if n in clean and n not in failed]
        for n in ok:
            del self.step_errors[n]
        with self.hub._lock:
            q = self.hub._data["queue"]
            shown = q.get("failing_steps")
            gone = [n for n in shown or {} if n in clean and n not in failed]
            if not gone:
                return
            for n in gone:
                del shown[n]
            if not shown:
                del q["failing_steps"]
            q["version"] += 1
            self.hub._save()

    def _repos_settled(self) -> None:
        """After a pass: a repo's step that did not fail in it is forgotten (its count starts again). A hold stays."""
        still = self.pass_repo_fails | set(self.judging.values())  # one still running on its thread has not passed yet
        for at in [at for at in list(self.repo_errors) if at not in still]:
            self.repo_errors.pop(at, None)

    def _settle_night(self, ending: bool = True) -> None:
        """A stopping night drops what is queued; with `ending`, a night whose items are all judged ends. The tick
        ends it only after the board and the digest have read its items. A night that ends closes every map whose
        tickets have all ended (`sbmap close --finished`), with the morning close-off's housekeeping."""
        with self.hub._lock:
            live = self.hub._data["queue"].get("night")
            if self.hub._night_settle(ending):
                self.hub._save()
            ended = bool(live) and self.hub._data["queue"].get("night") is None
        if ended and self.close_off:
            rc, out, err = self.sbmap("close", "--finished")
            print("sb hub queue: closed the finished maps: {}".format(out or "none") if rc == 0 else
                  "sb hub queue: closing the finished maps failed: {}".format(err or out), file=sys.stderr, flush=True)

    def _night_note(self) -> None:
        """Keep the vault's hub-now.md current: on a start or an end, and every NOTE_EVERY s while something
        runs; written only when its text (not its time) changed. Never breaks a tick."""
        if self.note_path is None:
            return
        try:
            now = self.hub.now()
            with self.hub._lock:
                q = json.loads(json.dumps(self.hub._data["queue"]))
            waiting = tuple(sorted("{}#{}".format(t["map"], int(t["num"])) for t in self.hub._tcache[1] or []
                                   if t.get("state") == "waits for you"))
            shape = (q["paused"], tuple((i["key"], i["state"]) for i in q["items"]), waiting, time.strftime("%Y-%m-%d", time.localtime(now)))
            old, at, text = self.note_seen
            running = any(i["state"] in hub_base.BUSY for i in q["items"])
            if shape == old and not (running and now - at >= hub_state.NOTE_EVERY):
                return
            rows = self.hub._tcache[1] or []
            files, steps, reports = {}, {}, {}
            vault = hub_run._vault()
            rel = lambda p: Path(p).resolve().relative_to(vault.resolve()).with_suffix("").as_posix()
            for i in q["items"]:
                if i["kind"] != "ticket" or "#" not in i["key"]:
                    continue
                try:
                    _, _, row, path = self.hub._ticket_file(i["key"])
                    files[i["key"]] = rel(path) if path else None
                    if not files[i["key"]]:
                        del files[i["key"]]
                except (KeyError, ValueError):
                    pass
                if i.get("run"):
                    r = Path(i["run"]) / "{}.md".format(i["key"].rsplit("#", 1)[-1])
                    if r.is_file():
                        try:
                            reports[i["key"]] = rel(r)
                        except ValueError:
                            pass
                if i["state"] == "running":
                    try:
                        acts = self.hub.trail(i["key"])["actions"]
                        steps[i["key"]] = (acts[-1]["label"] or acts[-1]["tool"]) if acts else ""
                    except KeyError:
                        pass
            new = sbhub_snapshot.night_note(q, rows, now, files, steps, reports)
            self.note_seen = (shape, now, new)
            if not sbhub_snapshot.same_note(text or self._note_on_disk(), new):
                sbhub_snapshot.write_whole(self.note_path, new)
        except Exception as e:  # the phone note is a convenience: a tick goes on without it
            err = "{}: {}".format(type(e).__name__, e)
            if err != getattr(self, "note_err", None):  # once per error, not once per tick
                self.note_err = err
                print("sbhub: hub-now.md not written: " + err, file=sys.stderr)

    def _tidy(self) -> None:
        """With `tidy_on`: every SWEEP_EVERY s the sweep of resolved tickets' folders, and once every TIDY_EVERY s the
        tidy pass over the hub's old work folders, after it, on a thread of their own when `tidy_async` (a git status
        of a Unity copy must not hold the tick)."""
        now = self.hub.now()
        if not self.tidy_on or self.tidying or now - self.swept_at < hub_git.SWEEP_EVERY:
            return
        self.swept_at, self.tidying = now, True
        hourly = now - self.tidy_at >= hub_git.TIDY_EVERY
        if hourly:
            self.tidy_at = now

        def clean() -> None:
            try:
                self.sweep(now)  # first, so the tidy sees what it keeps
                if hourly:
                    self.tidy(now)
                    self.trim_inbox()
                    if self.caches_on:
                        self.clean_caches(now)
                    if self.run_files_on:
                        self.move_run_files(now)
            finally:
                self.tidying = False

        if self.tidy_async:
            threading.Thread(target=clean, daemon=True).start()
        else:
            clean()

    def sweep(self, now: float | None = None) -> None:
        """Remove the folders and branches of resolved tickets (hub_git.sweep_resolved); what stays is the hub's
        `kept_folders`, which api/state carries. Never raises."""
        at: float = self.hub.now() if now is None else now

        def held() -> set[str]:  # a landed, failed or ended item holds nothing of a resolved ticket
            with self.hub._lock:
                live = [i for i in self.hub._data["queue"]["items"]
                        if i["state"] not in ("done", "landed", "skipped", "failed")]
                texts = [i.get("tree") for i in live]
            texts += [run.get("tree") for run in list(self.procs.values())]
            return {os.path.realpath(t) for t in texts if t}

        try:
            self.hub.kept_folders = hub_git.sweep_resolved(
                self.hub.home, resolved_in_vault, held, self.folder_sizes, at,
                lambda line: print("sb hub sweep: " + line, file=sys.stderr, flush=True))
        except Exception as e:  # housekeeping, as the tidy: told, and the next pass tries again
            print("sb hub sweep: the pass failed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def _held_trees(self) -> set[str]:
        """The real paths of every work folder a queue item or a running worker names: any string an item holds (its
        tree, a bundle's tree, a note) that contains a folder's path counts, so a folder in use is never tidied. A
        name that is the start of a longer one (-25 in -251) keeps both: a kept folder costs nothing."""
        texts: list[str] = []

        def walk(v: object) -> None:
            if isinstance(v, str):
                if "worktrees" in v:
                    texts.append(v)
            elif isinstance(v, Mapping):
                for x in cast(Mapping[str, object], v).values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in cast("list[object]", v):
                    walk(x)

        with self.hub._lock:
            walk(self.hub._data["queue"]["items"])
        for run in list(self.procs.values()):
            walk(run.get("tree"))
        found: set[str] = set()
        for f in (self.hub.home / "worktrees").glob("*/*"):
            real = os.path.realpath(f)
            if any(str(f) in t or real in t for t in texts):
                found.add(real)
        # what the sweep keeps is listed on the board: the tidy leaves it where it is
        found.update(os.path.realpath(k["tree"]) for k in self.hub.kept_folders if k["tree"])
        return found

    def clean_caches(self, now: float) -> None:
        """Once a day, a restart included (the hub's home holds when): hub_caches.clean. Never raises."""
        stamp = self.hub.home / "caches-cleaned"
        try:
            if stamp.exists() and 0 <= now - stamp.stat().st_mtime < hub_caches.EVERY:
                return
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.touch()
            os.utime(stamp, (now, now))
            hub_caches.clean(now, True, lambda line: print("sb hub caches: " + line, file=sys.stderr, flush=True))
        except Exception as e:  # housekeeping, as the tidy: told, and tomorrow's pass tries again
            print("sb hub caches: the pass failed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def trim_inbox(self) -> None:
        """Old answers in the event inbox shrink (sbinbox.trim). Never raises."""
        try:
            _, freed = self.hub.inbox.trim()
            if freed:
                print("sb hub: the event inbox gave back {:.0f} MB".format(freed / 1e6), file=sys.stderr, flush=True)
        except Exception as e:  # housekeeping: told, and the next hour tries again
            print("sb hub: the event inbox was not trimmed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def move_run_files(self, now: float) -> None:
        """Once a day: old runs' logs and pictures go beside the vault (hub_runfiles), in a process of its own at low
        priority: it reads every note of the vault. Never raises."""
        stamp = self.hub.home / "run-files-moved"
        try:
            if not hub_runfiles.on(hub_run._vault()) or stamp.exists() and 0 <= now - stamp.stat().st_mtime < hub_runfiles.EVERY:
                return
            stamp.touch()
            os.utime(stamp, (now, now))
            r = subprocess.run(["nice", "-n", "10", sys.executable, str(Path(hub_runfiles.__file__)), "--move"], capture_output=True,
                               text=True, timeout=1800, env={**os.environ, "SB_HUB_HOME": str(self.hub.home),
                                                                    "SB_VAULT": str(hub_run._vault())})
            said = hub_base.firstline(r.stdout) if r.returncode == 0 else "failed: " + (r.stderr.strip().splitlines() or ["no reason"])[-1]
            print("sb hub run files: " + said, file=sys.stderr, flush=True)
        except Exception as e:  # housekeeping: told, and tomorrow's pass tries again
            print("sb hub run files: the pass failed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)

    def tidy(self, now: float | None = None) -> list[str]:
        """One tidy pass now (hub_git.tidy_trees): a patch of unsaved files and a loose patch go to the vault's
        wayfinder/runs/hub-cleanup-<date>/ (the hub's home when there is no vault). Never raises."""
        at: float = self.hub.now() if now is None else now
        try:
            vault = hub_run._vault() / "wayfinder"
            day = time.strftime("%Y-%m-%d", time.localtime(at))
            dest = (vault / "runs" if vault.is_dir() else self.hub.home) / "hub-cleanup-{}".format(day)
            return hub_git.tidy_trees(self.hub.home, self._held_trees, at, dest,
                                      lambda line: print("sb hub tidy: " + line, file=sys.stderr, flush=True))
        except Exception as e:  # the tidy is housekeeping: a pass that fails is told and the next hour tries again
            print("sb hub tidy: the pass failed: {}: {}".format(type(e).__name__, e), file=sys.stderr, flush=True)
            return []

    def _note_on_disk(self) -> str | None:
        try:
            return Path(self.note_path).read_text(encoding="utf-8")  # pyright: ignore[reportArgumentType]  # _night_note returns first while note_path is None
        except OSError:
            return None

    def _reap(self) -> None:
        """Each running item whose worker ended or ran over is judged. One whose judging raises is caught there: the
        others, in every repo, go on in this pass, and the error counts against its repo (ticket 223)."""
        with self.hub._lock:
            running = [dict(i) for i in self.hub._data["queue"]["items"]
                       if i["state"] == "running"]
        for item in running:
            if item["key"] in self.judging:  # it is checked, landed or started on its thread, which deals with a Stop
                continue
            try:
                if item.get("runner") == hub_state.CHAT_RUNNER:  # a chat builds it (ticket 173): no worker to watch or recover
                    if item.get("stop_asked"):  # the owner's Stop: it ends as stopped by you, its work left where it is
                        self._release(item["key"])
                        self._end(item["key"], "skipped", note="stopped by you: {}. {}".format(
                            item["stop_asked"]["reason"], self._work_left(item)))
                        hub_base._STOP_ASKED.discard(item["key"])
                    continue
                if item.get("stop_asked"):  # the owner's Stop, before a restart's recovery could queue it again
                    if not self._wrapping_up(item):
                        self._stop_asked(item)
                    continue
                run = self.procs.get(item["key"])
                if run is None:
                    self._recover(item)
                    continue
                ended = run["p"].poll() is not None
                over = not ended and self.hub.now() - (item.get("started") or self.hub.now()) > self._limit_of(item)
                if not (ended or over) and self._silent(run) and not self.hub.worker_waits(item["key"]):
                    over, run["over_why"] = True, "wrote nothing for {} minutes, so it was hung".format(hub_base.WORKER_SILENT // 60)
                told = not (ended or over) and self._worker_told(item, run)
                if not (ended or over or told):
                    self._warn_time(item, run)
                    continue
                if not run.get("adopted") or (over or told) and run["p"].sure:  # an ended adopted pid may be reused: left alone
                    hub_agents._kill_group(run["p"], grace=3 if over or told else 0)  # also whatever it left running
                if over and self.runner.work_done(item, run):  # out of time, its work finished: judged, not thrown away
                    over = False
                del self.procs[item["key"]]
                self._unsay(item["key"])
                self._consume(run, final=True)
                if item["kind"] == "job":
                    hub_base._CHECKING.key = item["key"]
                    try:
                        self.hub.keep_session([item["key"]], self._session_of(item, run))
                        self._finish_job(item, run, over)
                    except hub_base.StopAsked:  # Stop ended its checks: it ends as stopped by you
                        self._stopped_in_checks(item["key"])
                        continue
                    except Exception as e:  # the item still ends
                        self._end(item["key"], "failed", note="the hub could not check it: {}: {}".format(
                            type(e).__name__, e))
                    finally:
                        hub_base._CHECKING.key = None
                    with self.hub._lock:
                        now_item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == item["key"]), {})
                    if now_item.get("state") == "done":  # only finished work says what an item costs
                        self._learn(run, item.get("model") or "sonnet")
                    continue
                self._check(item, run, over)  # saved as `checking` first: a restart from here runs no worker again
            except Exception as e:  # it is looked at again at the next pass (a `checking` one by _resume_checks)
                self._repo_failed(item.get("repo"), "finish", e, item["key"])

    def _worker_told(self, item: Item, run: Run) -> bool:
        """True once a worker finished its work (TicketRun.work_done) and said its last word WORKER_GRACE ago, its
        process still open for a command it left in the background. One that goes on by itself starts the wait afresh."""
        if item["kind"] != "ticket" or not hub_agents.turn_over(hub_run._tail(run["log"], run.get("start") or 0)):
            run.pop("told_at", None)
            return False
        now = self.hub.now()
        if "told_at" in run and now - run["told_at"] < hub_base.WORKER_GRACE:
            return False
        if not self.runner.work_done(item, run):  # its report or its commit still waits for that command
            run.pop("told_at", None)
            return False
        return now - run.setdefault("told_at", now) >= hub_base.WORKER_GRACE

    def _warn_time(self, item: Item, run: Run) -> None:
        """Tell a ticket's worker once, WORKER_WARN before its limit, to save and report what it has. Its hook hands it
        the message after its next command; a worker without the hook has the limit from its brief."""
        limit, started = self._limit_of(item), item.get("started")
        if (run.get("warned") or item["kind"] != "ticket" or item.get("integrate") or not started
                or limit < 2 * hub_base.WORKER_WARN or self.hub.now() - started < limit - hub_base.WORKER_WARN):
            return
        run["warned"] = True
        with self.hub._lock:  # a restarted hub asks what the one before it sent
            if any(m["to"] == item["key"] and m["at"] >= started and m["text"].startswith(hub_base.HUB_SAYS)
                   for m in self.hub._data["messages"].values()):
                return
        try:
            self.hub.send(item["key"], hub_base.HUB_SAYS + TIME_NOTE.format(int(hub_base.WORKER_WARN // 60)))
        except ValueError:  # it reports nothing to the hub, so nothing would hand it over
            pass

    def _wrapping_up(self, item: Item) -> bool:
        """True while a stopped worker still has its minute: the first tick sends it STOP_MESSAGE through its hook
        (the same way the owner's messages reach it) and notes the time; the kill comes once STOP_WRAPUP seconds
        passed or the worker ended by itself. A worker the hub cannot message is killed at once."""
        asked = item["stop_asked"]
        if asked.get("wrap_up") is None:
            sent = False
            if item["kind"] == "ticket":
                try:
                    self.hub.send(item["key"], hub_agents.STOP_MESSAGE.format(hub_agents.STOP_WRAPUP))
                    sent = True
                except ValueError:
                    pass
            asked = {**asked, "wrap_up": self.hub.now() if sent else False}
            self._update(item["key"], stop_asked=asked)
        if not asked["wrap_up"]:
            return False
        run = self.procs.get(item["key"])
        if run is None or run["p"].poll() is not None:
            return False
        return self.hub.now() - asked["wrap_up"] < hub_agents.STOP_WRAPUP

    def _finish_job(self, item: Item, run: Run, over: bool) -> None:
        """A job has no claim, verdict or retry: exit 0 is done, anything else failed, except a usage limit,
        which queues it again for the agent's reset. Its result text is saved in its run folder."""
        key, code = item["key"], run["p"].returncode
        text = hub_run._tail(run["log"], run.get("start", 0))
        if run.get("adopted"):  # not this hub's child: its exit code is lost, its result line says how it went
            code = 0 if hub_agents._result_ok(text) else 1
        if not over and code != 0 and self._job_stopped(item, run):
            return
        result = Path(run["log"]).parent / "result.md"
        result.write_text(hub_run._job_result(text) + "\n", encoding="utf-8")
        if over:
            self._end(key, "failed", result=str(result), note=hub_usage.ran_past(self.limit))
        elif code == 0:
            self._end(key, "done", result=str(result), note="done; result in " + str(result.parent))
        else:
            self._end(key, "failed", result=str(result), note="the worker exited {}".format(code))
        if item.get("fix_build"):
            self._fix_ended(item, run, result, code == 0 and not over)

    # ---- the night's digest ----

    def _digest(self) -> None:
        """When the last ticket item has ended, append what happened to each touched map's run board."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            tickets = [i for i in q["items"] if i["kind"] == "ticket"]
            if any(i["state"] in ("queued", "asks", "landed", "review", "handed") + hub_base.BUSY
                   and not sbqueue.flagged(i) for i in tickets):
                return
            ended = [i for i in tickets if (i["state"] in ("done", "failed", "skipped") or sbqueue.flagged(i))
                     and not i.get("digested")]
            if not ended:
                return
            ended = [dict(i) for i in ended]
            runs = dict(q.get("runs") or {})
        by_map = {}
        for i in ended:
            by_map.setdefault(i.get("map") or i["key"].rsplit("#", 1)[0], []).append(i)
        stamp = datetime.fromtimestamp(self.hub.now()).strftime("%Y-%m-%d %H:%M")
        for m, items in by_map.items():
            board = runs.get(m) or self._board(m, remember=False)
            if not board:
                continue
            lines = ["", "## The night's digest, {}".format(stamp), ""]
            for state in ("done", "landed", "failed", "skipped"):
                for i in items:
                    if i["state"] != state:
                        continue
                    why = ("commit " + (i.get("commit") or "")[:9] if state == "done" else
                           (i.get("note") or "").splitlines()[0] if i.get("note") else "no reason recorded")
                    lines.append("- {}: {}, {}".format(i.get("title") or i["key"], state, why))
            try:
                with open(board, "a", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
            except OSError as e:
                print("sb hub queue: digest for {}: {}".format(m, e), file=sys.stderr, flush=True)
        with self.hub._lock:  # after the boards: a hub that stops in between writes one twice rather than never
            q = self.hub._data["queue"]  # read again: a refused write put a copy in its place (Hub._queue_write)
            told = {i["key"]: i["state"] for i in ended}
            for i in q["items"]:
                if told.get(i["key"]) == i["state"]:
                    i["digested"] = True
            q["runs"] = {m: b for m, b in (q.get("runs") or {}).items() if m not in runs}
            q["version"] += 1
            self.hub._save()


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_kinds  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_usage  # noqa: E402
