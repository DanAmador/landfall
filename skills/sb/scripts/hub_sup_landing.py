# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""From a worker's end to its landing: checks, tries, rechecks, a chat's landing, Stop, and a hub that restarted.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import sys
import threading
import uuid
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Mapping, NotRequired, TypedDict, cast


if TYPE_CHECKING:
    from hub_sup_accounts import Accounts as Below  # the parts under this one, for the type check only
else:
    Below = object  # Supervisor puts the parts together

# An item's `check` (_check): the try of its checks under way, so a stale write from an older one is refused (_update)
CheckMark = TypedDict("CheckMark", {
    "id": str,
    "at": float,
    "over": bool,
    "recheck": bool,
    "from": str | None,  # the state it was in before its checks: a resumed check starts from it
    "sha": NotRequired[str],  # set once it lands (_landing_begun)
})

UNREAD_EVERY = 60  # seconds until an ended worker whose ticket could not be read is judged again


class Landing(Below):
    """From a worker's end to its landing: checks, tries, rechecks, a chat's landing, Stop, and a hub that restarted."""

    def _stop_rechecks(self) -> None:
        """The owner's Stop on a ticket waiting to recheck: no worker runs, so it ends at once as stopped by you, its
        claim released and its work left on its branch (_stop_asked)."""
        with self.hub._lock:
            asked = [dict(i) for i in self.hub._data["queue"]["items"]
                     if i["state"] == "recheck" and i.get("stop_asked")]
        for item in asked:
            self._stop_asked({**item, "pid": None})

    # ---- checking and landing: saved states, on a thread of their own ----

    def _check(self, item: Item, run: Run, over: bool, recheck: bool = False, resumed: bool = False) -> threading.Thread | None:
        """Judge a worker's commit (its checks, its landing): the item is saved `checking`, with a new check id
        and what the check needs to start again, before anything runs; then the checks run on a thread of their
        own (inline when `check_async` is off). A hub that stops meanwhile finds it `checking` or `landing` at
        its start and goes on from there (_resume_checks): never with a worker. `recheck`: only the checks run
        again (Supervisor._recheck)."""
        key = item["key"]
        check: CheckMark = {"id": uuid.uuid4().hex[:12], "at": self.hub.now(), "over": bool(over), "recheck": bool(recheck),
                 "from": item["state"] if item["state"] not in hub_base.CHECKING else (item.get("check") or {}).get("from")}
        note = ("its checks run again: the hub restarted while they ran" if resumed else
                "its checks run again" if recheck else "its worker ended; its checks run")
        if not (recheck or resumed):  # before the state turns, so its `worker ended` line carries the cost
            self._keep_session(item, run)
        if not self._update(key, state="checking", check=check, pid=None, pid_start=None, note=note):
            return None
        th = threading.Thread(target=self._checked, args=(item, run, over, recheck, check["id"]), daemon=True,
                              name="sb-hub check " + key)
        self.checkers[key] = th
        if self.check_async:
            th.start()
        else:
            th.run()
        return th

    def _checked(self, item: Item, run: Run, over: bool, recheck: bool, cid: str) -> None:
        """The check's thread: one repo's checks and landings one at a time; every write to its own item carries
        the check id (_update), so an item the owner or a restart changed meanwhile is never overwritten. Stop
        (Hub.queue_stop) ends its check processes at once (stop_checks), wherever they are: it ends as stopped."""
        key = item["key"]
        repo = str((run.get("t") or {}).get("repo") or item.get("repo") or "")
        self._mine.check = (key, cid)
        try:
            with self._turn(repo, key):
                hub_base._CHECKING.key = key
                try:
                    if recheck:
                        self._recheck_run(item, run)
                    else:
                        self._finish(item, run, over)
                except hub_base.StopAsked:  # Stop ended its checks: it ends as stopped by you, its work where it is
                    self._stopped_in_checks(key)
                    return
                except Exception as e:  # the item still ends, never resolved; a recheck is tried again later
                    why = "{}: {}".format(type(e).__name__, e)
                    if recheck:
                        self._update(key, state="recheck", recheck_at=self.hub.now() + hub_base.RECHECK_EVERY,
                                     note="the recheck did not run: " + why)
                    elif item.get("bundle"):  # what was judged stays; the rest go back as single runs
                        self._finish_bundle(item, run, over, cut="the hub could not check it: " + why, broke=True)
                    elif run.get("t") is None:
                        self._end(key, "failed", note="the hub could not check it: " + why)
                    else:
                        self._apply(item, self.runner.fail(item, run, "the hub could not check it: " + why, None))
                finally:
                    hub_base._CHECKING.key = None
            with self.hub._lock:
                now_item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key), {})
            # only finished work says what an item costs: a worker whose checks passed (it landed, or waits to) counts;
            # a bundle's worker did several tickets, so its cost teaches nothing about one
            if (not recheck and run.get("agent") and not item.get("bundle")
                    and now_item.get("state") in ("done", "landed")):
                self._learn(run, item.get("model") or "sonnet")
        except hub_base.StopAsked:  # Stop came while it waited for its repo's turn
            self._stopped_in_checks(key)
        except Exception as e:  # never kills the hub: the item stays `checking` and the next hub goes on with it
            print("sb hub queue: check of {}: {}: {}".format(key, type(e).__name__, e), file=sys.stderr, flush=True)
        finally:
            self._mine.check = None
            if self.checkers.get(key) is threading.current_thread() or not self.check_async:
                self.checkers.pop(key, None)
            self.hub.queue_kick.set()  # what waited on it may start now

    @contextmanager
    def _aside(self, ticket: str, agent: str, note: str | None = None) -> Iterator[None]:
        """TicketRun.aside (ticket 344): while the merge fixer of `ticket` runs on `agent`, its repo's lock is free, so
        other tickets are checked and land; it is taken again before anything goes on. The owner's Stop ends the wait
        for it (StopAsked), and then it stays free. With a `note` no fixer runs: the ticket plays on another computer."""
        mine = getattr(self._mine, "check", None)
        key, lock = mine[0] if mine else ticket, getattr(self._mine, "turn", None)
        if note is None:
            with self.hub._lock:
                self.fixing[key] = agent
        self._update(key, note=note or "its commits conflict with main; the merge fixer settles that on {}".format(agent))
        if lock is not None:
            self._mine.turn = None
            lock.release()
        self.hub.queue_kick.set()  # what waited on its repo may start now
        try:
            yield
        finally:
            with self.hub._lock:  # from here it waits for its repo as any check does
                self.fixing.pop(key, None)
            while lock is not None and not lock.acquire(timeout=0.5):
                if key in hub_base._STOP_ASKED:
                    raise hub_base.StopAsked(key)
            self._mine.turn = lock
            self._update(key, note="it played on the other computer; it lands next" if note else "the merge fixer ended; its checks run")

    def _asked(self, key: str, field: str) -> Item | None:
        """The item of `key` as it is now, while a chat's ask (`field`) on it still stands: it may have left meanwhile."""
        with self.hub._lock:
            return next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key and i.get(field)), None)

    def _landing_begun(self, key: str, sha: str) -> None:
        """TicketRun.on_landing: its checks passed and its work goes into the checkout now. Saved as `landing` with
        the commit, so a hub that stops from here knows whether that landing happened (_resume_checks)."""
        mine = getattr(self._mine, "check", None)
        if not mine or mine[0] != key:
            return
        with self.hub._lock:
            item = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
            check = dict((item or {}).get("check") or {})
        self._update(key, state="landing", check={**check, "sha": sha}, note="its checks passed; it lands")

    def _resume_checks(self) -> None:
        """Each item left `checking` or `landing` with no check of this hub on it (the hub restarted mid-check):
        its checks run again from its worker's commit; a landing that already reached the checkout (or its layer)
        is landed as it is. No worker starts for any of them. Half-done landings that held a lock were backed out
        and queued as a recheck at the first tick (_unland)."""
        with self.hub._lock:
            left = [dict(i) for i in self.hub._data["queue"]["items"]
                    if i["kind"] == "ticket" and i["state"] in hub_base.CHECKING and i["key"] not in self.checkers]
        for item in left:
            try:
                self._resume_check(item)
            except Exception as e:  # tried again at the next tick
                print("sb hub queue: resume the check of {}: {}: {}".format(item["key"], type(e).__name__, e),
                      file=sys.stderr, flush=True)
                self._repo_failed(item.get("repo"), "check", e, item["key"])

    def _resume_check(self, item: Item) -> None:
        key, check = item["key"], dict(item.get("check") or {})
        if key in self.unread:  # this hub could not read its ticket (_finish): judged once it can
            was, run, over, at = self.unread[key]
            if item.get("stop_asked"):
                del self.unread[key]
                self._stopped_in_checks(key)
            elif self.hub.now() >= at:
                del self.unread[key]
                self._check(was, run, over)
            return
        if item.get("integrate"):
            if (item.get("check") or {}).get("from") == "recheck":
                # Hub restarted while a landed stage waited/retried for a free Editor: stay landed and retry.
                self._update(key, state="recheck", recheck_at=self.hub.now(), pid=None, pid_start=None,
                             note="waits for a free Editor: retrying after hub restart")
                return
            name = self.kinds.of(item["integrate"].get("repo")).name
            self._end(key, "failed", note="the hub stopped during its {} stage and could not back it out: "
                                          "the checkout keeps its work and the {} lock stays held".format(name, name))
            return
        if item.get("bundle"):  # its tickets are judged again from the bundle's commits, one by one (_finish_bundle)
            was = {**item, "state": check.get("from") or "running"}
            self._check(was, self._bundle_run(item), bool(check.get("over")), resumed=True)
            return
        found, row = self._row(key)
        if not found:
            return  # the tickets could not be read: at the next tick
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while the hub was down")
            return
        repo, sha = row["repo"], check.get("sha")
        layer = sbqueue.layer_of(row)
        target = hub_git.layer_tip(repo, layer) if layer else "HEAD"
        if item["state"] == "landing" and sha and target and \
                hub_git._git_run(repo, "merge-base", "--is-ancestor", sha, target)[0] == 0:
            if item.get("tree"):
                hub_git.drop_tree(repo, item["tree"], item.get("branch") or "")
            self._apply(item, {"state": "landed", "commit": sha, "checked": "its checks passed and it landed before "
                               "the hub restarted", "note": "landed before the hub restarted, not judged yet: the "
                               "Opus review judges it with its map's next batch"})
            return
        if not item.get("base_sha") or not item.get("log"):
            self._end(key, "failed", note="the hub restarted during its checks, and its base commit or log is not "
                                          "recorded to run them again")
            return
        with self.hub._lock:
            inst = dict(self.hub._data["installed"].get(item.get("runner")) or {})
        run = {"t": row, "agent": item.get("runner"), "inst": inst, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "start": item.get("log_start") or 0,
               "folder": item.get("run"), "tree": item.get("tree"), "branch": item.get("branch"), "alone": False,
               "adopted": True}
        if item.get("session"):
            run["session"], run["session_dir"] = item["session"], item.get("session_dir")
        was = {**item, "state": check.get("from") or "running"}  # a recheck's count goes on from where it was
        self._check(was, run, bool(check.get("over")), recheck=bool(check.get("recheck")), resumed=True)

    def _stop_asked(self, item: Item) -> None:
        """The owner's Stop (Hub.queue_stop): kill the worker's whole process group, its helpers included (one an
        earlier hub started too, known by the pid and start time on the item), then end the item as stopped by you:
        never tried again, never sent to Opus, not a usage stop and not a failure. A ticket's claim is released and
        a comment names the reason and where the work is; that work is left exactly where it is."""
        key, asked = item["key"], item["stop_asked"]
        run = self.procs.pop(key, None)
        if run is None and item.get("pid"):  # this hub did not start it (it restarted): the item knows the worker
            pid, started = item["pid"], item.get("pid_start")
            sure = bool(started) and hub_agents._proc_start(pid) == started
            run = {"p": hub_agents._Adopted(pid, started if sure else None), "adopted": True, "agent": hub_usage.agent_of(item),
                   "log": item.get("log"), "start": item.get("log_start") or 0}
        left = False
        if run is not None:
            if getattr(run["p"], "sure", True):  # a pid ps could not tie to the worker is never killed
                hub_agents._kill_group(run["p"], grace=3)
                left = run["p"].poll() is None
            else:
                left = hub_agents._pid_exists(run["p"].pid)
            if run.get("log") and run.get("agent"):
                try:
                    self._consume(run, final=True)  # its usage readings still pace its account
                except Exception:
                    pass
        if item.get("bundle") and item.get("base_sha"):  # what it finished lands, the rest go back as single runs
            if run is not None and run.get("log"):
                self._keep_session(item, run)
                self.hub.session_line("worker ended", key, "worker", reason="stopped by you")
            self._finish_bundle(item, self._bundle_run(item, run), False, cut="stopped by you: " + asked["reason"])
            return
        if run is not None and run.get("log"):
            self._add_spend(item, run)
        if item.get("integrate"):
            kind = self.kinds.of(item["integrate"]["repo"])
            kind.undo_stage(self.whole, item, "stopped by you during its {} stage".format(kind.name), None, requeue=False)
        where = self._work_left(item)
        note = "stopped by you: " + asked["reason"]
        if left:
            note += "; its process {} could not be confirmed as the worker, so it was left alone".format(
                run["p"].pid)  # pyright: ignore[reportOptionalSubscript]  # `left` is True only when run was set
        if item["kind"] == "ticket":
            num = "{:03d}".format(int(key.rsplit("#", 1)[1]))
            self.sbmap("comment", sbqueue.map_of(key), num, "--text",
                       "Stopped by you from the hub page: {}. {}".format(asked["reason"].rstrip("."), where))
            self._release(key)
        self._end(key, "skipped", note=note + ". " + where)
        hub_base._STOP_ASKED.discard(key)

    def _job_stopped(self, item: Item, run: Run) -> bool:
        """True when a job's own output shows a logout or a usage limit: its agent waits and the job goes back to
        the front (after STOPS_MAX stops it fails)."""
        stop = hub_run.stop_of(run, self.hub.now())
        if stop is None:
            return False
        run["stopped"] = True
        stops = (item.get("stops") or 0) + 1
        if stops >= hub_usage.STOPS_MAX:
            self._agent_stopped(stop)
            self._end(item["key"], "failed", note="stopped {} times at a usage limit or a logout (the last on {}, {}); "
                      "not tried again".format(stops, run["agent"], hub_run.STOP_WHY[stop["kind"]]))
            return True
        self._apply(item, {"state": "stopped", "stop": stop, "stops": stops, "log": run["log"],
                           "note": "{} stopped {}{}; queued again at the front".format(
                               run["agent"], hub_run.STOP_WHY[stop["kind"]],
                               "" if stop["kind"] == "auth" else " (until {})".format(hub_usage._hm(stop["until"])))})
        return True

    def _apply(self, item: Item, res: Result, judged: bool = True) -> None:
        """Put a TicketRun result (or a job's stop) on the queue: the item ends, or goes back to the front of the
        queue (a retry on another model, or a stop at a limit or a logout); three failures of one class in a row
        pause the queue."""
        key, state = item["key"], res["state"]
        if res.get("stop"):
            self._agent_stopped(res["stop"])
        if res.get("done_when_changed"):  # ticket 268: nothing landed; it waits, unrechecked, for the owner's ruling
            self._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=None, checked=None,
                         done_when_changed=res["done_when_changed"], note=res["note"])
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {}".format(
                key, hub_base.DONE_WHEN_CHANGED))).start()
            return
        if state == "stopped":  # a stop keeps its session to go on with; a resume that failed (`fresh`) drops it
            stop = res.get("stop")
            more = {"resume": {"agent": stop["agent"], "log": res["log"], "why": hub_run.STOP_WHY[stop["kind"]]},
                    **self._failed_on(stop)} if stop else {}
            self._update(key, front=True, drop=("session", "session_dir") if res.get("fresh") else (), state="queued",
                         pid=None, pid_start=None, started=None, stops=res["stops"], note=res["note"], **more)
            return
        if state == "integrate":
            self.kinds.of(res["integrate"]["repo"]).start_stage(self.whole, item, res)
            return
        if state == "recheck" and res.get("integrate"):  # stayed landed (exit 75 / remote editor lost): retries stage
            self._update(key, state="recheck", integrate=res["integrate"], ended=None,
                         commit=res["commit"] or item.get("commit"), pid=None, pid_start=None, started=None,
                         recheck_at=res.get("recheck_at") or self.hub.now() + hub_base.RECHECK_EVERY,
                         checked=None, note=res["note"])
            return
        repo = item.get("repo") or (res.get("t") or {}).get("repo")
        if any(kind.applied(self.whole, item, res, repo) for kind in self.kinds.all()):  # a kind put it on the queue itself
            return
        if state == "recheck" and hub_git.CHECKOUT_LOCKED in (res.get("note") or ""):  # a git in the checkout holds its index
            first = hub_git.CHECKOUT_LOCKED not in (item.get("note") or "")
            self._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=self.hub.now() + hub_git.LOCK_POLL,
                         checked=None, note=res["note"] + "; it lands once the lock is gone, with no try spent")
            if first:  # one alert, not one a minute
                threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {}".format(
                    key, hub_base.firstline(res["note"])))).start()
            return
        if state == "recheck" and hub_git.MERGE_WAITS in (res.get("note") or ""):  # its conflict, no account free (ticket 344)
            now = self.hub.now()  # from a chat's landing it only needs a check's thread, which may start at once
            at = now if item.get("state") == "handed" else now + hub_base.RECHECK_EVERY
            self._update(key, state="recheck", ended=None, commit=res["commit"] or item.get("commit"), pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=at, checked=None,
                         note=res["note"] + "; no try spent")
            return
        if state == "handed":  # the checks passed: it waits, rebased on its branch, for the chat that lands it
            self._update(key, state="handed", ended=None, commit=res["commit"], checked=res.get("checked"), pid=None,
                         pid_start=None, rechecks=None, recheck_at=None, handed={"to": res["to"], "at": self.hub.now()},
                         note=res["note"])
            return
        if state == "landed" and res.get("unplayed"):  # compiled, not played: it waits for an integrator (ticket 257)
            self._update(key, state="queued", integrate_only=True, unplayed=res["unplayed"], ended=None, pid=None,
                         pid_start=None, started=None, rechecks=None, recheck_at=None, commit=res["commit"],
                         compiled=res.get("compiled"), drop=("played", "land_n"), checked=None, note=res["note"],
                         **({"mac_only": True} if res.get("mac_only") else {}))
            return
        if state == "landed" and res.get("unclosed"):  # judged, only its close timed out: no second review, nothing asked
            self._update(key, state="landed", unclosed=True, ended=None, landed_at=item.get("landed_at") or self.hub.now(),
                         commit=res["commit"], checked=None, verdict=res["verdict"], review=res["review"], pid=None,
                         pid_start=None, rechecks=None, recheck_at=None, note=res["note"],
                         **({"look": res["look"]} if res.get("look") else {}))
            return
        if state == "landed" and res.get("wave_held"):  # passed its checks, landed nothing: its own review, then the rest of its wave
            more = {"wave_clean": True, "verdict": res.get("verdict"), "review": res.get("review"),
                    "wave_look": res.get("wave_look"), "wave_flag": res.get("wave_flag")} if res.get("wave_clean") else {
                "wave_clean": None, "verdict": None, "review": None}
            self._update(key, state="landed", wave_held=True, ended=None, landed_at=self.hub.now(), commit=res["commit"],
                         checked=res["checked"], pid=None, pid_start=None, rechecks=None, recheck_at=None, note=res["note"],
                         **more)  # pyright: ignore[reportArgumentType]  # `more` holds item fields, never `front` or `drop`
            return
        if state == "landed" and res.get("flagged"):  # the review marked it down: it waits for the owner's close
            self._update(key, state="landed", flagged=True, ended=self.hub.now(), commit=res["commit"],
                         landed_at=item.get("landed_at") or self.hub.now(), checked=None, verdict=res["verdict"],
                         review=res["review"], pid=None, pid_start=None, rechecks=None, recheck_at=None,
                         drop=("review_hold", "unclosed", "wave_held", "wave_clean", "wave_look", "wave_flag"), note=res["note"])
            return
        if state == "landed":  # the checks passed and the work landed: its map's second pass judges it (_reviews)
            # its compile and its play, each kept only when this landing had one: an earlier landing's never lingers
            got = cast("Mapping[str, Any]", res)  # cast: two optional keys read by name
            kept = {k: got[k] for k in ("compiled", "played") if got.get(k)}
            self._update(key, drop=("unplayed", "unity_hangs", "unclosed", "flagged", "land_n") + tuple(k for k in ("compiled", "played") if k not in kept),
                         state="landed", ended=None, landed_at=self.hub.now(), commit=res["commit"], **kept,
                         checked=res["checked"], pid=None,
                         pid_start=None, rechecks=None, recheck_at=None, verdict=None, review=None, note=res["note"])
            if res.get("wave_landed"):  # its wave's earlier tickets landed with it, in one landing: they end now, in order
                self._wave_resolve(key, cast("Mapping[str, str]", res["wave_landed"]))
            return
        if state == "recheck" and hub_git.HELD in (res.get("note") or ""):  # not its try: it waits for a green build
            self._update(key, state="recheck", ended=None, commit=res["commit"], pid=None, pid_start=None, started=None,
                         rechecks=None, recheck_at=None, checked=None, held=item.get("repo"),
                         note=res["note"] + "; it lands once the build is green again, with no try spent")
            return
        stops = (item.get("stops") or 0) + 1
        if state == "recheck" and res.get("stop") and stops < hub_usage.STOPS_MAX:
            # a review cut off by its account's limit or logout: no recheck spent, and the account waits (above)
            at = self._review_free_at()
            self._update(key, state="recheck", ended=None, commit=res["commit"], pid=None, pid_start=None, started=None,
                         stops=stops, recheck_at=at, checked=res.get("checked"), review=res.get("review"), verdict=None,
                         note=res["note"] + "; the review runs again " + (
                             "now" if at <= self.hub.now() else "at " + hub_usage._hm(at)))
            return
        if state == "recheck":
            again = item.get("state") == "recheck" or item.get("state") == "review" and item.get("rechecks") is not None
            n = (item.get("rechecks") or 0) + 1 if again else 0
            more = n < hub_base.RECHECKS_MAX
            what = "the review runs" if res.get("checked") is not None else "the checks run"
            if not more:  # its rechecks are used: it fails and waits for the owner, so its map and repo go on (ticket 103)
                self._release(key)
                self._end(key, "failed", commit=res["commit"], rechecks=n, recheck_at=None, checked=res.get("checked"),
                          review=res.get("review"), verdict=None,
                          note=res["note"] + "; rechecked {} times, it waits for you: press Recheck to try again".format(
                              hub_base.RECHECKS_MAX))
                threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: rechecked {} times "
                                 "and still could not be judged; it waits for you".format(key, hub_base.RECHECKS_MAX))).start()
                return
            self._update(key, state="recheck", ended=None, commit=res["commit"], pid=None, pid_start=None, started=None,
                         rechecks=n, recheck_at=self.hub.now() + hub_base.RECHECK_EVERY,
                         checked=res.get("checked"), review=res.get("review"), verdict=None,
                         note=res["note"] + "; {} again at {}".format(what, hub_usage._hm(self.hub.now() + hub_base.RECHECK_EVERY)))
            return
        if state == "retry":  # its next try: first in the queue, from its kept work (its worktree, or the checkout)
            fails = res["retry"]["fails"]
            self._update(key, front=True, state="queued", tries=len(fails), fails=fails, model=res["retry"]["model"],
                         retry=res["retry"]["reason"], commit=res["commit"], pid=None, pid_start=None, started=None,
                         rechecks=None, recheck_at=None, note=res["note"],
                         **({"not_on": res["retry"]["not_on"]} if res["retry"].get("not_on") else {}))
            return
        # a worker that never started leaves the item's commit (an earlier try's) as it was
        fields = {"commit": res["commit"]} if judged or res["commit"] else {}
        if res.get("media"):
            fields["media"] = res["media"]
        if res.get("fails"):
            fields.update(fails=res["fails"], tries=len(res["fails"]))
        if res.get("verdict") or res.get("review"):
            fields.update(verdict=res.get("verdict"), review=res.get("review"), checked=None)
        if res.get("compiled"):  # a stage's compile, kept apart from any play (ticket 257)
            fields["compiled"] = res["compiled"]
        if res.get("unreviewed"):  # landed, its review never started: named on the item and counted on the night
            fields["unreviewed"] = res["unreviewed"]
        if res.get("look"):  # landed, waits for the owner's look: its unplayed lines and the night's checklist note
            fields["look"] = res["look"]
        self._end(key, state, note=res["note"], **fields)
        if state == "done":
            self.streak = (None, 0)
        elif state == "failed" and judged:
            self._count_failure(res["note"])

    def _wave_release(self) -> None:
        """A held wave member (ticket 275) with no ticket left behind it (each was removed from the queue, or resolved
        or dropped) lands now, with those held before it: its checks run again and it lands as a wave's last ticket
        does. One behind it that failed or was skipped and is still open keeps the wave waiting for the owner."""
        with self.hub._lock:
            items = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"] if i["kind"] == "ticket"}
        for key, item in items.items():
            wave = item.get("wave") or []
            if not (item["state"] == "landed" and item.get("wave_held") and item.get("wave_clean") and key in wave):
                continue
            for k in wave[wave.index(key) + 1:]:
                if k in items:
                    if items[k]["state"] in sbqueue.LIVE:
                        break  # asked first: _row reads every ticket, and this is looked at each pass
                    found, row = self._row(k)
                    if not found or row is not None:
                        break
            else:
                self._update(key, drop=("wave_held", "wave_clean", "wave_look", "wave_flag"), state="recheck", checked=None,
                             verdict=None, review=None, recheck_at=self.hub.now(),
                             note="nothing is left behind it in its wave: it lands now")

    def _wave_resolve(self, last: str, landed: Mapping[str, str]) -> None:
        """The wave landed in one landing (ticket 275): each earlier ticket, in wave order, passed its checks and its own
        review before, so each is resolved now with its commit as it stands on the checkout, and its worktree goes."""
        for key, sha in landed.items():
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
            if item is None or item["state"] != "landed":
                continue
            found, row = self._row(key)
            if not found:
                continue
            if row is None:
                self._end(key, "skipped", note="no longer open: it was resolved or dropped while its wave waited")
                continue
            run = self._review_run(item, row)
            if item.get("wave_flag"):  # its review marked it down: landed now, and it waits for the owner's close
                res = self.runner.marked_down(item, run, sha or item.get("commit"), None, item.get("checks") or [],
                                              item.get("verdict"), item.get("review"), item["wave_flag"])
            else:
                res = self.runner.resolve(item, run, sha or None, "its checks passed and its wave landed with {} in one "
                                          "landing".format(last), item.get("checks") or [], review=item.get("review"),
                                          look=(item.get("wave_look") or {}).get("look"),
                                          look_lines=(item.get("wave_look") or {}).get("lines"))
            self._apply(item, res)
            if res["state"] == "done" or res.get("flagged"):
                if item.get("tree"):
                    hub_git.drop_tree(row["repo"], item["tree"], item.get("branch") or "")
                if sha:
                    self.runner.rebuild_after(row["repo"], item.get("base_sha"), sha)

    def _count_failure(self, reason: str) -> None:
        cls = hub_run._fail_class(reason)
        n = self.streak[1] + 1 if cls is not None and self.streak[0] == cls else 1
        self.streak = (cls, n if cls is not None else 0)
        if cls is not None and n >= 3:
            with self.hub._lock:
                q = self.hub._data["queue"]
                q["paused"] = True
                q["note"] = "paused: three tickets in a row failed with {}".format(cls)
                q["version"] += 1
                self.hub._save()
            self.streak = (None, 0)

    def _paused(self, item: Item, run: Run, asks: Mapping[str, Any]) -> None:
        """A worker that asked the owner (sb_ask, ticket 134) ended its turn: it is not judged and spends no try. Its
        item goes to `asks`, which holds no worker slot, its claim, worktree and session kept, until the answer
        queues it again (Hub._answered); an answer that came while it still ran queues it at once."""
        self._add_spend(item, run, None, False)
        sess = {"session": run["session"], "session_dir": run["session_dir"]} if run.get("session") else {}
        if asks.get("answer") is not None:
            self._update(item["key"], front=True, state="queued", pid=None, pid_start=None, started=None,
                         note="answered: resumes its session with your answer", **sess)
            return
        self._update(item["key"], state="asks", pid=None, pid_start=None, started=None,
                     note="waits for you: " + hub_base.firstline(asks.get("q") or "its question"), **sess)

    def _recover(self, item: Item) -> None:
        """A `running` item this hub did not start (it restarted). When its worker still runs, it is waited for
        and judged when it ends, never started twice; otherwise its claim is released and it is queued again.
        The same worker is known by its pid and start time; when ps cannot tell, a live pid is waited for too,
        but never killed (it might be another process by now)."""
        pid, started = item.get("pid"), item.get("pid_start")
        now_start = hub_agents._proc_start(pid) if pid else None
        sure = bool(started) and now_start == started
        if pid and (sure or (not started or now_start is None) and hub_agents._pid_exists(pid)):
            with self.hub._lock:
                inst = dict(self.hub._data["installed"].get(hub_usage.agent_of(item)) or {})
            self.procs[item["key"]] = {"p": hub_agents._Adopted(pid, started if sure else None), "t": None, "adopted": True,
                                       "agent": hub_usage.agent_of(item), "inst": inst, "base": item.get("base_sha"),
                                       "first_base": item.get("first_base"),
                                       "log": (item.get("integrate") or {}).get("log") or item.get("log"),
                                       "start": (item.get("integrate") or {}).get("log_start", 0) if item.get("integrate") else item.get("log_start") or 0, "alone": False,
                                       "tree": item.get("tree"), "branch": item.get("branch"), "folder": item.get("run")}
            self._update(item["key"], note="running on {}, started before the hub restarted".format(hub_usage.agent_of(item)))
            return
        stop = hub_run.stop_of({"log": item["log"], "start": item.get("log_start") or 0, "agent": item.get("runner")},
                               self.hub.now()) if hub_relay.runs_on(item) and item.get("log") and not item.get("integrate") else None
        failed = self._failed_on(stop)  # its computer failed it while the hub was down, or as it stopped
        if stop and stop["kind"] == "machine":
            self._agent_stopped(stop)
        if failed:
            self._update(item["key"], **failed)
            item = {**item, **failed}
        if item.get("bundle") and item.get("base_sha"):  # never started again: its commits are judged as they are
            self._finish_bundle(item, self._bundle_run(item), False, cut="the hub stopped while it ran")
            return
        if item["kind"] == "ticket":
            self._release(item["key"])
        # its work so far (committed or not, in its worktree or the checkout) is kept: the next try goes on from it
        resume = {"agent": item.get("runner"), "log": item.get("log"), "why": "when the hub stopped"} \
            if item["kind"] == "ticket" and item.get("base_sha") else item.get("resume")
        self._update(item["key"], state="queued", pid=None, pid_start=None, started=None, resume=resume,
                     note="queued again: the hub stopped while it ran")

    def _finish(self, item: Item, run: Run, over: bool) -> None:
        key = item["key"]
        with self.hub._lock:
            asks = next((dict(i.get("asks") or {}) for i in self.hub._data["queue"]["items"] if i["key"] == key), {})
        if asks and not item.get("integrate"):
            self._paused(item, run, asks)
            return
        if item.get("bundle") and item.get("integrate"):
            self.kinds.of(item["integrate"]["repo"]).bundle_stage_ended(self.whole, item, run, over)
            return
        if item.get("bundle"):
            self._finish_bundle(item, run, over)
            return
        if run.get("t") is None:  # a worker started before the hub restarted: its ticket is read now
            found, row = self._row(key)
            if not found:  # a slow machine, not a verdict: the item stays `checking`, its lock held, and is judged later
                self.unread[key] = (item, run, over, self.hub.now() + UNREAD_EVERY)
                self._update(key, note="its worker ended; the tickets could not be read, so its checks wait and try again")
                return
            if row is None or not run.get("base"):
                if item.get("integrate"):  # nobody judges its stage any more: backed out, the lock let go
                    self.kinds.of(item["integrate"]["repo"]).undo_stage(
                        self.whole, item, "the ticket closed before its stage was judged", requeue=False)
                self._end(key, "skipped" if row is None else "failed", note="its worker ended after a hub restart, but "
                          + ("the ticket is no longer open" if row is None else "its base commit is not recorded"))
                return
            run["t"] = row
        if item.get("integrate"):  # its stage ended: its kind judges it (the integrator's verdict and the checks)
            res = self.kinds.of(item["integrate"]["repo"]).stage_result(self.runner, item, run, over)
            # an agent takes the same turn over (`integrate`): a pass stays marked as one, so a restart runs no worker
            self._update(key, drop=("integrate",) if res["state"] == "integrate" else ("integrate", "integrate_only", "mac_only"))
        else:
            to = None if over else self.hub.integrator_for(item)
            res = self.runner.finish(item, run, over, to=to)
        self._add_spend(item, run, res, over)
        if not over:
            self._update(key, checks=res["checks"])
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"] and run.get("t"):
            self.runner.rebuild_after(run["t"]["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _timers(self) -> None:
        """The one scheduler (ticket 137): a pass at most every TIMERS_EVERY seconds adds an event for each due row of
        the timers table. The inbox loop applies it and marks what is due; the steps below act on that mark."""
        now = self.hub.now()
        if not self.hub.timers_kick and now - self._timers_at < hub_base.TIMERS_EVERY:
            return
        self.hub.timers_kick = False
        self._timers_at = now
        self.hub.timers_pass()

    def _rechecks(self) -> None:
        """Each `recheck` item that is due: only its checks run again, on the commit its worker made. Those queued to
        land (Hub.queue_land) go in the order of their `land_n`, one of a repo at a time."""
        with self.hub._lock:
            due = [dict(i) for i in self.hub._data["queue"]["items"]
                   if i["kind"] == "ticket" and i["state"] == "recheck" and i.get("recheck_due")]
        if due and self.runner.rebuild.first():
            return  # the hub restarts first: they stay due, and the next hub runs them
        for item in sorted(due, key=lambda i: i.get("land_n") or 0):
            if self._lands_after(item):
                continue  # it stays due
            self._update(item["key"], drop=("recheck_due",))  # the mark is taken; a failed run sets a new timer below
            try:
                self._recheck(item)
            except Exception as e:  # tried again at the next due time, never failed for it
                self._update(item["key"], recheck_at=self.hub.now() + hub_base.RECHECK_EVERY,
                             note="the recheck did not run: {}: {}".format(type(e).__name__, e))
                self._repo_failed(item.get("repo"), "recheck", e, item["key"])

    def _lands_after(self, item: Item) -> bool:
        """Whether an item queued to land waits for an earlier one of its repo: one that is due, or in its checks, its
        merge fixer, its landing or its Unity stage. The repo's lock alone does not keep the order: it is free while
        the fixer runs. One that waits for a time or for the owner holds nothing back."""
        n = item.get("land_n")
        if not n:
            return False
        with self.hub._lock:
            return any(i["kind"] == "ticket" and i.get("repo") == item.get("repo") and 0 < (i.get("land_n") or 0) < n
                       and (i["state"] in hub_base.CHECKING or i["state"] == "recheck" and bool(i.get("recheck_due")))
                       for i in self.hub._data["queue"]["items"])

    def _land_tree(self, item: Item, run: Run) -> str | None:
        """The worktree of an item queued to land (Hub.queue_land), made again from its branch when it is gone: None,
        or why it could not be. A folder that is there but not on that branch is somebody's and stays."""
        repo, branch = run["t"]["repo"], str(run.get("branch") or "")
        there = hub_git.checked_out(repo, branch)
        tree = str(there if there and Path(there).is_dir() else run.get("tree"))
        if tree != there:
            stem, n = tree, 2
            while Path(tree).exists():
                tree, n = "{}-{}".format(stem, n), n + 1
            why = hub_git.make_tree(repo, tree, branch, branch, run["t"].get("paths"), sbqueue.key(run["t"]))
            if why:
                return "its worktree could not be made again from its branch {}: {}".format(branch, why)
        if tree != run.get("tree"):
            run["tree"] = tree
            self._update(item["key"], tree=tree)
        return None

    def _handoffs(self) -> None:
        """Each handed ticket its chat asked to land or send back (Hub.integrate), each on a thread of its own."""
        with self.hub._lock:
            asks = [dict(i) for i in self.hub._data["queue"]["items"]
                    if i["kind"] == "ticket" and i["state"] == "handed" and i.get("integrate_ask")]
        for item in asks:
            def failed(e: Exception, item: Item = item) -> None:  # the chat asks again
                self._update(item["key"], drop=("integrate_ask",), note="{} did not run: {}: {}".format(
                    item["integrate_ask"]["action"], type(e).__name__, e))
                self._repo_failed(item.get("repo"), "land", e, item["key"])
            self._off_tick(item["key"], item.get("repo"), "land", partial(self._handoff, item["key"]), failed)

    def _chat_dones(self) -> None:
        """Each ticket a chat built and said is done (Hub.ticket_done), each on a thread of its own."""
        with self.hub._lock:
            asks = [dict(i) for i in self.hub._data["queue"]["items"] if i["kind"] == "ticket" and i["state"] == "running"
                    and i.get("runner") == hub_state.CHAT_RUNNER and i.get("done_ask")]
        for item in asks:
            def failed(e: Exception, item: Item = item) -> None:  # back to the chat, which says done again
                why = "its checks did not run: {}: {}".format(type(e).__name__, e)
                self._update(item["key"], drop=("done_ask",), chat_back=why, chat_back_at=self.hub.now(),
                             note="back to {}: {}".format(item.get("agent"), why))
            self._off_tick(item["key"], item.get("repo"), "check", partial(self._chat_done, item["key"]), failed)

    def _chat_done(self, key: str) -> bool | None:
        item = self._asked(key, "done_ask")
        if item is None:  # its chat left while it waited for its repo's turn
            return None
        chat = item.get("agent")
        found, row = self._row(key)
        if not found:  # the tickets could not be read: at the next tick
            return False
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while {} built it".format(chat))
            return
        run = {"t": row, "agent": "chat " + str(chat), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
               "tree": item.get("tree"), "branch": item.get("branch")}
        res = self.runner.chat_done(item, run, self.hub.integrator_for(item))
        if res["state"] == "chat":
            self._update(key, drop=("done_ask",), commit=res["commit"], checks=res["checks"],
                         chat_back=res["checked"][:4000], chat_back_at=self.hub.now(),
                         note="back to {}: {}".format(chat, res["note"]))
            return
        # it leaves the chat: the item names who built it, and its account choice comes back
        self._update(key, drop=("done_ask", "agent_was"), checks=res["checks"], runner="chat " + str(chat),
                     agent=item.get("agent_was"))
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"]:
            self.runner.rebuild_after(row["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _handoff(self, key: str) -> bool | None:
        item = self._asked(key, "integrate_ask")
        if item is None:
            return None
        ask = item["integrate_ask"]
        found, row = self._row(key)
        if not found:  # the tickets could not be read: at the next tick
            return False
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while it waited for its chat")
            return
        run = {"t": row, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
               "tree": item.get("tree"), "branch": item.get("branch")}
        if ask["action"] == "back":
            res = self.runner.again(item, run, "sent back by {}: {}".format(ask["by"], ask["note"]), item.get("commit"))
        else:
            lock = hub_git.landing_lock(row["repo"])
            if not self.hub.lock(lock, ask["by"]).get("ok"):
                return False  # someone lands in this repo by hand: at the next tick
            try:
                res = self.runner.landed_by(item, run, ask)
            finally:
                self.hub.unlock(lock, ask["by"])
        self._update(key, drop=("integrate_ask", "handed"))
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"]:
            self.runner.rebuild_after(row["repo"], run.get("landed_on") or run.get("base"), res["commit"])

    def _pass_down(self, q: Mapping[str, Any], item: Mapping[str, Any], repo: str | None) -> str | None:
        """Why a queued `integrate_only` pass cannot start while the Mac's tool is down, else None."""
        if not item.get("integrate_only") or not repo:
            return None
        down = self.kinds.down(q, repo)
        if not down:
            return None
        if not item.get("mac_only") and self.kinds.of(repo).stage(repo) and hub_editors.stage_devices(self.hub.home, repo):
            return None
        return down

    def _recheck(self, item: Item) -> None:
        key = item["key"]
        if item.get("integrate") and item.get("bundle"):
            self._check(item, self._bundle_run(item), False, recheck=True)
            return
        found, row = self._row(key)
        if not found:  # the tickets could not be read: not a try
            self._update(key, recheck_at=self.hub.now() + hub_base.RECHECK_EVERY)
            return
        if row is None:
            self._end(key, "skipped", note="no longer open: it was resolved or dropped while its checks waited")
            return
        if item.get("integrate"):  # landed, its stage waits for a free Editor (ticket 416): runs on check thread
            stage = dict(item["integrate"])
            run = {"t": row, "agent": item.get("runner"), "inst": {},
                   "base": item.get("base_sha") or stage["before"],
                   "first_base": item.get("first_base"),
                   "log": stage.get("log") or item.get("log"),
                   "folder": stage.get("folder") or item.get("run") or str(self.hub.home),
                   "tree": stage.get("tree") or item.get("tree"),
                   "branch": stage.get("branch") or item.get("branch")}
            self._check(item, run, False, recheck=True)
            return
        if item.get("checked") is not None:  # the checks passed and the review could not run: only it runs again
            self._update(key, state="review", recheck_at=None, note="the review runs again")  # in its map's next one
            return
        if item.get("land_n") and not (item.get("log") and Path(item["log"]).parent.is_dir()):
            board = self._board(row["map"])  # the hub kept no run of it: tonight's run folder takes its reports
            if board:
                item = {**item, "run": str(Path(board).parent), "log": str(Path(board).parent / "{}.log".format(row["num"]))}
                self._update(key, run=item["run"], log=item["log"])
        run = {"t": row, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
               "tree": item.get("tree"), "branch": item.get("branch")}
        if not run["base"] or not run["log"]:
            self._end(key, "failed", note="cannot recheck: the run's base commit or log is not recorded")
            return
        self._check(item, run, False, recheck=True)

    def _recheck_run(self, item: Item, run: Run) -> None:
        """A recheck's checks and landing, on its check's thread (_check)."""
        if item.get("integrate"):
            stage = dict(item["integrate"])
            if item.get("bundle"):
                self.kinds.of(stage["repo"]).retry_bundle_stage(self.whole, item, run)
            else:
                self.kinds.of(stage["repo"]).start_stage(self.whole, item, {
                    "t": run["t"], "run": stage.get("folder") or item.get("run") or str(self.hub.home),
                    "integrate": stage, "base": item.get("base_sha") or stage["before"],
                    "commit": item.get("commit") or stage["sha"], "review": item.get("review"),
                    "report": stage.get("report")})
            return
        if item.get("bundle"):
            self._finish_bundle(item, self._bundle_run(item, run), False)
            return
        why = self._land_tree(item, run) if item.get("land_n") else None
        if why:
            self._apply(item, self.runner.fail(item, run, why, item.get("commit")))
            return
        # queued to land: it lands, whoever joined the run
        res = self.runner.finish(item, run, False, recheck=True,
                                 to=None if item.get("land_n") else self.hub.integrator_for(item))
        self._update(item["key"], checks=res["checks"])
        self._apply(item, res)
        if res["state"] in hub_rebuild.ON_DISK and res["commit"]:
            self.runner.rebuild_after(run["t"]["repo"], run.get("landed_on") or run.get("base"), res["commit"])


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import hub_editors  # noqa: E402
import hub_relay  # noqa: E402
import sbqueue  # noqa: E402
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_usage  # noqa: E402
from hub_sup_base import Item, Run, Result  # noqa: E402
