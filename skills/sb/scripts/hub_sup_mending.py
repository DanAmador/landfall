# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""What puts a stuck queue right: a landing undone, a broken build held and mended, a queue that stands still.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Mapping, NotRequired, Sequence, TypedDict


if TYPE_CHECKING:
    from hub_sup_landing import Landing as Below  # the parts under this one, for the type check only
else:
    Below = object  # Supervisor puts the parts together


class StallRecord(TypedDict):
    """queue["stall"] (_stall): the queue started and ended nothing for STALL_AFTER; kept for the board until it moves."""
    since: float  # the last start or end
    at: float
    key: str  # what holds it
    text: str
    queued: int
    asked: NotRequired[str]  # the owner's question
    paused: NotRequired[bool]  # the owner's answer paused the queue


UNDO_WAIT = 120  # seconds an undo waits for a review that is closing the same ticket
LEFT_LANDING = 600  # seconds a landing's lock outlives its ended ticket before it is backed out and let go


def stage_still_runs(item: Mapping[str, Any]) -> bool:
    """A restarted hub finds `item` in its stage: True when its integrator is the same process still running (it is
    adopted and judged when it ends), False when it died with the old hub (the stage is backed out, it lands again)."""
    return bool(item.get("pid") and item.get("pid_start") and hub_agents._proc_start(item["pid"]) == item["pid_start"])


class Mending(Below):
    """What puts a stuck queue right: a landing undone, a broken build held and mended, a queue that stands still."""

    def _left_landings(self) -> None:
        """The net under every other path: a landing whose ticket ended `failed` or `skipped` LEFT_LANDING seconds ago
        and still holds its repo's lock is backed out and the lock let go, so no ticket waits on it for ever
        (2026-12-23: a failed Unity stage held the Editor for an hour). The ticket keeps its state."""
        now = self.hub.now()
        with self.hub._lock:
            items = {i["key"]: dict(i) for i in self.hub._data["queue"]["items"]}
            left = [(k, dict(v)) for k, v in self.hub._data["locks"].items() if v.get("landing")]
        for k, held in left:
            landing = held["landing"]
            item = items.get(landing["key"])
            if (item is None or item["state"] not in ("failed", "skipped") or item["key"] in self.checkers
                    or item["key"] in self.procs or now - max(item.get("ended") or 0, held["at"]) < LEFT_LANDING):
                continue
            why = "its ticket ended and left its landing unjudged"
            if item.get("integrate"):
                self.kinds.of(landing["repo"]).undo_stage(self.whole, item, why, landing.get("tree"), requeue=False)
            else:
                err = hub_undo.undo_landing(landing, why)
                if err:
                    hub_undo.hold_undo(self.hub, landing, err)
            self.hub.unlock(k, held["by"])
            print("sb hub queue: {} ended and still held {}: backed out, the lock is free".format(item["key"], k),
                  file=sys.stderr, flush=True)

    @contextmanager
    def _undoing(self, key: str) -> Iterator[None]:
        """While `key`'s landing is backed out for a later one (TicketRun._blame_earlier, through _backed_out), no review
        closes it (_judge_reviewed); a review closing it right now, a matter of seconds, is waited for first."""
        end = time.time() + UNDO_WAIT
        while True:
            with self.hub._lock:
                if key not in self.closing or time.time() >= end:
                    self.undoing.add(key)
                    break
            time.sleep(0.2)
        try:
            yield
        finally:
            with self.hub._lock:
                self.undoing.discard(key)

    def _backed_out(self, c: Mapping[str, Any]) -> None:
        """A landed ticket whose files broke the build once a later ticket landed on top: its landing was reverted
        (TicketRun._blame_earlier). It goes back to the front of the queue as its next try, its commits put back on
        its branch on top of the revert and its worker told why, also while its review runs or waits to run again: what
        that judged is no longer on main, so its verdict is dropped (_undoing, _judge_reviewed). One already closed is left as it is and the owner
        is told."""
        key, repo = c["key"], c["repo"]
        with self.hub._lock:
            item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        why = ("after {} landed on top, the build did not compile in your files, so the hub backed your landing "
               "out (revert {}):\n{}").format(c["after"], c["revert"][:9], "\n".join(c["errors"][:5]))
        note = "backed out: its files broke the build ({}); queued again".format(", ".join(c["files"][:3]))
        if item is None or item.get("state") not in ("landed", "review", "recheck") or item.get("kind") != "ticket":
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: backed out, its files broke "
                             "the build; it was {}, so it is not queued again".format(
                                 key, item.get("state") if item else "not in the queue"))).start()
            return
        fails = list(item.get("fails") or []) + [{"model": item.get("model") or "sonnet", "why": hub_base.firstline(why)[:300],
                                                   "commit": c["sha"]}]
        if len(fails) >= hub_usage.TRIES_MAX:
            self._end(key, "failed", note="{}\nIt waits for you after {} tries.".format(why, len(fails)), fails=fails,
                      tries=len(fails))
            return
        tree, branch = item.get("tree"), item.get("branch")
        if not tree or not branch:
            m = re.fullmatch(r"(.+)#(\d+)", key)
            tree, branch = hub_git.tree_of(self.hub.home, repo, m.group(1), m.group(2))  # pyright: ignore[reportOptionalMemberAccess]  # a ticket's queue key is always map#num
        err = hub_undo.put_back(repo, tree, branch, c["revert"], hub_undo.undone(repo, c["revert"], c.get("own") or ()))
        self._update(key, front=True, state="queued", tries=len(fails), fails=fails, retry=why, commit=c["sha"],
                     tree=None if err else tree, branch=None if err else branch, first_base=c["revert"],
                     landed_at=None, verdict=None, review=None, checked=None, pid=None, pid_start=None,
                     started=None, ended=None, note=note + ("" if not err else "; its work could not be put back on "
                                                             "its branch: " + hub_base.firstline(err)))

    def _unland(self) -> None:
        """A hub that stopped while a landing held a repo's lock (its work fast-forwarded into the checkout,
        its after-landing checks not yet passed) left it half landed: the landing is backed out by a revert, its
        commits put back on its branch, the lock let go, and the ticket lands again at once as a recheck (its worker
        does not run again). Landings run on check threads the tick starts, so at the first tick none of this hub's
        is under way; the item, saved `checking` or `landing`, lands again as a recheck.
        A landing whose checks ran with no lock (a kind's lines only, TicketRun.checking) is backed out the same.
        An item an older hub left `unclean` (waiting on unsaved edits, a wait this hub no longer has) lands again
        as a recheck."""
        self.unlanded = True
        with self.hub._lock:
            for i in self.hub._data["queue"]["items"]:
                if i.get("state") == "unclean":
                    i.update(state="recheck", note="lands again: it waited on unsaved edits")
                    self.hub.timer_recheck(i, self.hub.now())
                    i.pop("blocking", None)
                    self.hub._data["queue"]["version"] += 1
            held = [(k, dict(v)) for k, v in self.hub._data["locks"].items() if v.get("landing")]
            checking = dict(self.hub._data["queue"].get("checking") or {})
            self.hub._save()
        keys = {v["landing"]["key"] for _, v in held}
        held += [(None, {"landing": l, "by": None}) for k, l in checking.items() if k not in keys]
        failed: Exception | None = None
        for k, v in held:
            key = v["landing"]["key"]
            try:
                self._unland_one(k, v)
            except Exception as e:  # the others are backed out all the same
                failed = e
                print("sb hub: could not undo the landing of {}: {}: {}".format(key, type(e).__name__, e), file=sys.stderr,
                      flush=True)
                hub_undo.hold_undo(self.hub, v["landing"], "{}: {}".format(type(e).__name__, e))
            with self.hub._lock:  # only now: a hub that stops before this finds it again
                (self.hub._data["queue"].get("checking") or {}).pop(key, None)
                if not self.hub._data["queue"].get("checking"):
                    self.hub._data["queue"].pop("checking", None)
                self.hub._save()
        if failed:
            raise failed

    def _unland_one(self, k: str | None, v: Mapping[str, Any]) -> None:
        """One half landing backed out (_unland): `v` its lock `k`, or a landing whose checks ran with none."""
        landing = v["landing"]
        with self.hub._lock:
            it = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == landing["key"]), None)
        if it and it.get("integrate"):
            if stage_still_runs(it) or it.get("state") == "recheck" or (
                    it.get("state") in hub_base.CHECKING and (it.get("check") or {}).get("from") == "recheck"):
                return  # its integrator still runs (_recover adopts it) or waits for a free Editor (stays landed)
            kind = self.kinds.of(landing["repo"])
            kind.undo_stage(self.whole, it, "the hub stopped during its {} stage".format(kind.name), landing.get("tree"))
            return
        err = hub_undo.undo_landing(landing, "the hub stopped before its after-landing checks passed")
        if err:  # its map and its files wait for the owner; the rest of the repo goes on (ticket 192)
            print("sb hub: could not undo the landing of {}: {}".format(landing["key"], err), file=sys.stderr, flush=True)
            if k is not None and k != self.kinds.of(landing["repo"]).lock(landing["repo"]):
                self.hub.unlock(k, v["by"])
            hub_undo.hold_undo(self.hub, landing, err)
            return
        if k is not None:
            self.hub.unlock(k, v["by"])
        with self.hub._lock:
            item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == landing["key"]), None)
        if item and item["state"] in ("running", "recheck") + hub_base.CHECKING:
            self._update(item["key"], state="recheck", recheck_at=self.hub.now(), pid=None, pid_start=None,
                         note="the hub stopped while it landed: backed out, it lands again")

    def _held_builds(self) -> None:
        """A repo whose build is broken outside any ticket's files holds its tickets. It gets one fix run (a job in
        its main folder, templates/fix-build.md) per break. The check that failed runs again on the checkout's newest
        commit when that moved, when the fix run ended, or every HELD_EVERY; once it passes the build is green and
        every ticket it held lands again at once (a recheck, its worker not run), with no try spent. A fix run that
        ended without mending it asks the owner once."""
        now = self.hub.now()
        with self.hub._lock:
            builds = {r: json.loads(json.dumps(b)) for r, b in (self.hub._data["queue"].get("builds") or {}).items()
                      if b.get("held")}
            live = {i["key"] for i in self.hub._data["queue"]["items"] if i["state"] not in hub_events.ENDED}
        for repo, b in builds.items():
            fix = b.get("fix") or {}
            if fix.get("key") and not fix.get("ended") and fix["key"] not in live:
                # stopped, dropped or never started: nothing said it ended, and its tickets would wait for it for good
                self._fix_over(repo, fix["key"])
                b["fix"]["ended"], b["held"]["at"] = True, 0
            if "fix" not in b:
                self._start_fix(repo, b)
                continue  # its check runs again once the fix run ended (or the checkout moved)
            h, fix = b["held"], b["fix"]
            head = hub_git._git(repo, "rev-parse", "HEAD")
            if not head or head == h.get("head") and now < (h.get("at") or 0) + hub_git.HELD_EVERY:
                continue
            if fix.get("key") and not fix.get("ended") and head == h.get("head"):
                continue  # the fix run is still at it: its own commit is what the next check judges
            if not fix.get("key") and not fix.get("ended") and self._start_fix(repo, b):
                continue  # the queue takes jobs again
            self._off_tick("build:" + repo, repo, "build check", partial(self._check_build, repo, b), partial(
                self._repo_failed, repo, "build check"))
        with self.hub._lock:
            builds = self.hub._data["queue"].get("builds") or {}
            free = [i["key"] for i in self.hub._data["queue"]["items"]
                    if i.get("held") and not (builds.get(i["held"]) or {}).get("held")]
        for key in free:
            self._update(key, held=None, recheck_at=now, note="the build is green again: it lands now")

    def _check_build(self, repo: str, b: dict[str, Any]) -> bool:
        """Run a held build's failed check again on the checkout's newest commit. False: it could not run."""
        head = hub_git._git(repo, "rev-parse", "HEAD")
        ok = self.runner.check_main(repo, b["held"], head) if head else None
        if ok:
            self.runner.build_mark(repo, green=head)
        elif ok is False and (b["fix"].get("ended") or not b["fix"].get("key")) and not b["fix"].get("asked"):
            self._ask_fix(repo, b)
        return ok is not None

    def _undo_watch(self) -> None:
        """A landing whose undo failed (hold_undo) stops holding its map and files once the main folder no longer
        holds it (backed out by hand), once the owner answers UNDO_GO_ON, or once the owner queues its ticket again.
        A night that ends lifts nothing: the main folder still holds the work."""
        with self.hub._lock:
            q = self.hub._data["queue"]
            recs = {k: dict(r) for k, r in (q.get("undo_failed") or {}).items()}
            answers = {k: (self.hub._data["questions"].get(r.get("asked") or "") or {}).get("answer")
                       for k, r in recs.items()}
            states = {i["key"]: i["state"] for i in q["items"]}
        gone = []
        for k, r in recs.items():
            why = ("the owner said go on" if answers.get(k) == hub_undo.UNDO_GO_ON else
                   "its ticket was queued again" if states.get(k) == "queued" else
                   "the main folder no longer holds it" if hub_undo.main_backed_out({**r, "key": k}) else None)
            if not why and "index.lock" in (r.get("err") or "") and not hub_git.checkout_lock(r["repo"]) \
                    and time.time() - self.undo_tried.get(k, 0) >= hub_git.LOCK_POLL:
                self.undo_tried[k] = time.time()  # the lock that failed it is gone: back it out again, by itself
                if self._retry_undo(k, r):
                    why = "it was backed out again once git's index.lock was gone"
            if why:
                gone.append((k, why))
        if not gone:
            return
        with self.hub._lock:
            q = self.hub._data["queue"]
            for k, why in gone:
                (q.get("undo_failed") or {}).pop(k, None)
                print("sb hub: {}'s failed undo holds nothing now: {}".format(k, why), file=sys.stderr, flush=True)
            if not q.get("undo_failed"):
                q.pop("undo_failed", None)
            q["version"] += 1
            self.hub._save()
        self.hub.queue_kick.set()

    def _retry_undo(self, key: str, rec: Mapping[str, Any]) -> bool:
        """Back out the failed landing `key` again (its revert, then its commits put back on its branch as
        `_backed_out` does), under the repo's lock like the first back-out; skipped this tick when another holds it.
        True when it worked."""
        repo = str(rec["repo"])
        lock, by = self.kinds.of(repo).lock(repo), "sb-hub undo retry " + key
        if not self.hub.lock(lock, by).get("ok"):
            return False
        try:
            with self.hub._lock:
                item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None) or {}
            tree, branch = item.get("tree"), item.get("branch")
            m = re.fullmatch(r"(.+)#(\d+)", key)
            if (not tree or not branch) and m:
                tree, branch = hub_git.tree_of(self.hub.home, repo, m.group(1), m.group(2))
            undo = {"repo": repo, "key": key, "before": rec["before"], "sha": rec["sha"], "own": rec.get("own") or [],
                    "tree": tree, "branch": branch}
            err = hub_undo.undo_landing(undo, "the hub's back-out met a git lock; it tries again")
            if err:
                print("sb hub: the back-out of {} met a lock and failed again: {}".format(key, err), file=sys.stderr,
                      flush=True)
            return not err
        finally:
            self.hub.unlock(lock, by)

    def _start_fix(self, repo: str, b: Mapping[str, Any]) -> bool:
        """Queue the one fix run of this break, first in the queue, briefed with the check and its errors. False when
        none could be queued: its check runs on all the same, so a build mended by hand frees its tickets, and a queue
        that refused it only for now (it was stopping: no key, not ended) is asked again with the next check."""
        h = b["held"]
        name = Path(repo).name
        later = False
        try:
            prompt = sbqueue.template_text(hub_base.FIX_BUILD)
        except OSError as e:  # the queue is asked again with the next check
            print("sb hub queue: fix-build template: {}".format(e), file=sys.stderr, flush=True)
            prompt, later = "", True
        for k, v in (("{repo_name}", name), ("{repo}", repo), ("{cmd}", h["cmd"]), ("{head}", h["head"][:12]),
                     ("{since}", b.get("errors_by") or "a landing"), ("{files}", ", ".join(h.get("files") or [])),
                     ("{errors}", "\n".join(b.get("errors") or []) or "(none recorded)"), ("{lock}", self.kinds.of(repo).lock(repo))):
            prompt = prompt.replace(k, v)
        try:
            key = None if later else self.hub._queue_job(
                repo, repo, prompt, None, hub_base.FIX_MODEL, "fix-build-" + name, hub=True)["key"]
        except ValueError as e:
            key, later = None, not str(e).startswith("duplicate of ")  # else handed to a fix run less than a day ago
            print("sb hub queue: fix run for {}: {}".format(name, e), file=sys.stderr, flush=True)
        with self.hub._lock:
            got = (self.hub._data["queue"].get("builds") or {}).get(repo)
            if got is not None and got.get("held"):
                asked = (got.get("fix") or {}).get("asked")  # the owner is asked once a break
                got["fix"] = {"key": key, "ended": key is None and not later, **({"asked": asked} if asked else {})}
                self.hub._data["queue"]["version"] += 1
                self.hub._save()
        if key:
            self._update(key, front=True, fix_build=repo, title="mend {}'s build".format(name))
        return key is not None

    def _fix_ended(self, item: Item, run: Run, result: Path, ok: bool) -> None:
        """A fix run ended: its cost goes on its run board, and the check runs again at the next pass."""
        repo = item["fix_build"]
        spend = hub_agents.log_spend(run.get("log"), run.get("start") or 0) or {}
        minutes = max(0, self.hub.now() - (item.get("started") or self.hub.now())) / 60
        board = Path(run["log"]).parent / (Path(run["log"]).parent.name + ".md")
        try:
            said = hub_base.firstline(Path(result).read_text(encoding="utf-8")) if result else ""
            with open(board, "a", encoding="utf-8") as f:
                f.write("\n- {} fix run for {}'s build {}: {}. Cost: ${:.2f}, {:.0f} min ({}).\n".format(
                    hub_usage._hm(self.hub.now()), Path(repo).name, "ended" if ok else "failed",
                    said.rstrip(".") or "no word from it",
                    spend.get("cost_usd") or 0, minutes, item.get("model") or hub_base.FIX_MODEL))
        except OSError as e:
            print("sb hub queue: fix run board: {}".format(e), file=sys.stderr, flush=True)
        self._fix_over(repo, item["key"])

    def _fix_over(self, repo: str, key: str) -> None:
        """The fix run `key` is over, however it ended: the check that failed runs again at the next pass."""
        with self.hub._lock:
            b = (self.hub._data["queue"].get("builds") or {}).get(repo)
            if b and (b.get("fix") or {}).get("key") == key:
                b["fix"]["ended"] = True
                if b.get("held"):
                    b["held"]["at"] = 0  # judged again at the next pass, whatever the checkout's commit
                self.hub._data["queue"]["version"] += 1
                self.hub._save()

    def _ask_fix(self, repo: str, b: Mapping[str, Any]) -> None:
        """The fix run could not mend it: the owner is asked once, and the tickets keep waiting."""
        name, h = Path(repo).name, b["held"]
        q = ("{}'s build is broken in {} and no fix run mended it. Its tickets wait, with no try spent, "
             "until the check passes on the main folder: `{}`. The fix run's report is on its run board.").format(
            name, ", ".join(Path(f).name for f in h.get("files") or []) or "files the hub could not name", h["cmd"])
        got = self.hub.ask(b["fix"].get("key") or "sb-hub", q, ["I'll mend it by hand", "Leave it until morning"],
                           "Leave it until morning", hub_base.FIX_ASK_WAIT)
        with self.hub._lock:
            cur = (self.hub._data["queue"].get("builds") or {}).get(repo)
            if cur and cur.get("fix"):
                cur["fix"]["asked"] = got["id"]
                self.hub._data["queue"]["version"] += 1
                self.hub._save()
        threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: the build is broken and the "
                         "fix run could not mend it".format(name))).start()

    @staticmethod
    def _stall_blocker(items: Sequence[Item], queued: Sequence[Item]) -> tuple[str, str]:
        """(key, why) of what holds the first queued item back: the ticket it comes after or shares files with, or
        the item itself; `why` is its note or what it waits for."""
        first = queued[0]
        w, note = first.get("waits") or {}, str(first.get("note") or "")
        why = note if note.startswith("waits: ") else w.get("text") or note or "nothing says why"
        held, key = w.get("with"), first["key"]
        if held and "#" in held:
            key = held
        return key, "{} {}".format(first["key"], why)

    def _stall_ask_moot(self, qid: str | None, now: float) -> None:
        """(the lock is held) A stall's question still open once its stall ended takes its default (carry on), so
        the page shows only the current stall's card, not one card for every stall of the night."""
        a = self.hub._data["questions"].get(qid or "")
        if a is not None and a.get("answer") is None:
            a["answer"], a["by"], a["answered"] = a["default"], "the hub: the queue moved", now

    def _stall(self) -> None:
        """A stall is loud: the queue is not paused, items are queued for the live run, and nothing started or ended
        for STALL_AFTER. The owner is asked once per stall (default: carry on), naming what holds it, and
        queue["stall"] keeps it for the board until something moves; answering "pause the queue" pauses it."""
        now, pause = self.hub.now(), False
        with self.hub._lock:
            q = self.hub._data["queue"]
            night = self.hub._night_live()
            queued = [i for i in q["items"] if i["state"] == "queued" and not self.hub._waits_start(i)
                      and (i.get("not_before") or 0) <= now and not hub_base.landing_left(q["items"], i)]
            last = max([(night or {}).get("started") or 0] +
                       [i.get(f) or 0 for i in q["items"] for f in ("started", "ended")])
            s: StallRecord | None = q.get("stall")
            if q["paused"] or not queued or night is None or night.get("state") != "live" or now - last < hub_state.STALL_AFTER:
                if s is not None:
                    self._stall_ask_moot(s.get("asked"), now)
                    q.pop("stall")
                    q["version"] += 1
                    self.hub._save()
                return
            if s and s.get("since") == last:  # asked once already for this stall
                a = self.hub._data["questions"].get(s.get("asked") or "") or {}
                if a.get("answer") == "pause the queue" and a.get("by") != "default" and not s.get("paused"):
                    s["paused"], pause = True, True
                    self.hub._save()
                else:
                    return
            else:
                if s is not None:  # an older stall the tick never saw end: its card goes before the new one
                    self._stall_ask_moot(s.get("asked"), now)
                key, why = self._stall_blocker(q["items"], queued)
                s = q["stall"] = StallRecord(since=last, at=now, key=key, text=why, queued=len(queued))
                q["version"] += 1
                self.hub._save()
        if pause:
            self.hub.queue_pause(True)
            return
        text = ("The queue has started and ended nothing for {} min with {} queued and not paused. It is held by {}: "
                "{}. Carry on, or pause the queue while you look?").format(
            int((now - last) // 60), "1 item" if len(queued) == 1 else "{} items".format(len(queued)), s["key"], s["text"])
        got = self.hub.ask("sb-hub", text, ["carry on", "pause the queue"], "carry on", hub_state.STALL_ASK_WAIT)
        with self.hub._lock:
            cur = self.hub._data["queue"].get("stall")
            if cur and cur.get("since") == last:
                cur["asked"] = got["id"]
                self.hub._data["queue"]["version"] += 1
            else:  # the queue moved while the card was being made: nobody would close it later
                self._stall_ask_moot(got["id"], self.hub.now())
            self.hub._save()
        threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: the queue has stalled",
                         "nothing started for {} min: {}".format(int((now - last) // 60), s["key"]))).start()


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import sbqueue  # noqa: E402
import hub_agents  # noqa: E402
import hub_events  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_state  # noqa: E402
import hub_undo  # noqa: E402
import hub_usage  # noqa: E402
from hub_sup_base import Item, Run  # noqa: E402
