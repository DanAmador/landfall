# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""What every part of the queue's loop uses: its state, writing an item, one repo's holds, a job off the loop's thread.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Collection, Iterable, Iterator, Mapping, NotRequired, Sequence, TypedDict, cast

if TYPE_CHECKING:
    from hub_supervisor import Supervisor

# Shapes other modules own, read here as plain dicts until their own tickets type them:
Item = dict[str, Any]  # a queue item (hub_state.Hub._item, sbqueue): changed in place under the hub's lock
Row = Mapping[str, Any]  # a ticket row as sbmap lists it (sbqueue, Hub._fresh_tickets)
Run = dict[str, Any]  # a worker's run (hub_run.TicketRun.start builds it; this file adds to it): {p, t, agent, inst, log, ...}
Review = dict[str, Any]  # a map's running second pass (hub_run.TicketRun.review_start builds it)
Result = Mapping[str, Any]  # a TicketRun verdict: {state, commit, note, checks, ...} (hub_run)


class Spend(TypedDict):
    """An item's `spend` so far, as _spend_of adds this try to it; _note_spend puts it on the ticket's note."""
    run_minutes: float
    check_minutes: float
    tries: int
    model: str
    account: str | None
    tokens_in: NotRequired[int]
    tokens_out: NotRequired[int]
    cache_read: NotRequired[int]
    cost_usd: NotRequired[float]


class StepError(TypedDict):
    """One step of the tick that raised (Supervisor.step_errors[name], ticket 239): its error, how many passes in a row
    it failed with it, since when, and the last pass counted (a step the tick calls twice counts once a pass)."""
    error: str
    passes: int
    since: float
    seen: int


class RepoHold(TypedDict):
    """queue["repo_holds"][repo] (_hold_repo, ticket 223): one repo's step (start, finish, check, recheck, land, review)
    failed the same way TICK_FAILS passes in a row, so nothing new starts in that repo; the other repos go on. `key`:
    the item it failed on last; `asked`: the owner's question (Retry lifts it; so does a hub restart)."""
    step: str
    error: str
    since: float
    key: str | None
    asked: str | None


HOLD_RETRY, HOLD_KEEP = "Retry", "Leave it held"  # the options of a held repo's question


class Base:
    """What every part of the queue's loop uses: its state, writing an item, one repo's holds, a job off the loop's thread."""

    def __init__(self, hub: Any, port: int | None = None, limit: int | None = None,  # hub: hub_state.Hub (untyped until its ticket)
                 probe: Callable[[Mapping[str, Any], str], str] | None = None) -> None:
        self.hub, self.port = hub, port or hub_http.default_port()
        limit = hub_base.WORKER_LIMIT if limit is None else limit
        self.runner = hub_run.TicketRun(hub, self.port, limit, stopping=lambda: self.stopped)  # every ticket's try runs here
        self.runner.backed_out = self._backed_out  # pyright: ignore[reportAttributeAccessIssue]  # TicketRun (hub_run, untyped) declares no backed_out hook: it is set here
        self.fell: dict[str, str] = {}  # key -> why a pinned item starts off its account, in the pool (start note)
        self.places: dict[str, str | None] = {}  # key -> the other computer the last _pick of it chose, None: this one
        self.probe = probe or hub_usage.probe_usage  # (agent entry, cwd) -> its output; tests hand in their own
        self.probe_async, self.probing = True, []  # probes run in their own thread (tests may run them inline)
        self.codex_usage = os.environ.get("SB_HUB_CODEX_USAGE") != "0"  # read Codex accounts' session files
        # (agent entry) -> (ok, why): whether its sandbox starts (its driver's sandbox_ok); tests hand in their own
        self.sandbox_ok: Callable[[Mapping[str, Any]], tuple[bool, str]] = lambda e: hub_agents.driver_for(e).sandbox_ok(e)
        self.agy_usage = os.environ.get("SB_HUB_AGY_USAGE") != "0"  # total agy workers' tokens for the board
        # `agy models` is read for the page's list of models: `serve` turns it on; tests of other things never run it
        self.agy_list_on, self.agy_listing = False, None
        self.idle_usage = os.environ.get("SB_HUB_IDLE_USAGE") != "0"  # probe the pool with nothing to start
        self.close_off = True  # the daily morning close-off job (tests of other things turn it off)
        # item key -> {p, t (the ticket row it started from), agent, inst, base, log, start, pos (log read up to),
        # u0/u1 (its first and newest usage reading), alone (no other worker on its agent overlapped it), braked}
        self.procs: dict[str, Run] = {}
        # item key, or build:<repo> -> (its repo, the step), while a job of the tick runs on its thread (_off_tick):
        # a hub restart waits for it (ticket 135), and no other step touches its item
        self.judging: dict[str, tuple[str, str]] = {}
        self.windows_at: float | None = None  # when the window figures were last worked out (_sample_usage)
        self.reviews: dict[str, Review] = {}  # map -> its second pass's {p, agent, inst, log, start, files, keys, limit, at}, while it runs
        # map -> its landed tickets the owner's Review now asked for, whose feature's review has not started (ticket 375)
        self.review_asked: dict[str, set[str]] = {}
        self.counter_waits: dict[str, float] = {}  # map -> since when its review waits for another program's room (ticket 290)
        self.review_lock = threading.Lock()  # the tick's reviews and POST /api/review/now never start one map twice
        hub.supervisor = self  # POST /api/review/now reaches the reviews through it
        self.streak = (None, 0)  # the failure class of the last failed items in a row, and how many
        self.kinds = self.runner.kinds  # each repo's kind (hub_kinds): its stage, its lock, what it watches
        self.copies = hub_editors.Copies(hub)
        self.stopped = False
        self.tick_error = [None, 0, None]  # the last pass's error, how many passes in a row it ended, since when
        self._timers_at = 0.0  # when the scheduler last passed
        self.passes = 0  # the tick's passes so far: a step's failures count once a pass
        self.step_errors: dict[str, StepError] = {}  # step name -> its error while it keeps raising (_step)
        self.pass_steps: tuple[set[str], set[str]] = (set(), set())  # this pass's (failed, ran clean) steps
        # (repo, step) -> its error while one repo's step keeps raising on its items (_repo_failed, ticket 223), and
        # the (repo, step) pairs that failed this pass: one that did not is forgotten at the pass's end
        self.repo_errors: dict[tuple[str, str], StepError] = {}
        self.pass_repo_fails: set[tuple[str, str]] = set()
        # tickets whose landing is being backed out for a later one, and those a review closes now: never both at once
        self.undoing: set[str] = set()
        self.closing: set[str] = set()
        self.runner.undoing = self._undoing
        self.undo_tried: dict[str, float] = {}  # failed-undo key -> when its undo was last tried again (on an index.lock)
        self.unlanded = False  # the landings an earlier hub left half done are undone at the first tick
        self.freed: set[tuple[str, str]] = set()  # (ticket, the ticket it was stuck on) _free_chains queued once
        # a worker's commit is judged (checks, landing, the wait for Unity) on a thread of its own, never in the tick,
        # so Stop and every other event go on meanwhile; `serve` turns it on, tests of other things judge inline
        self.check_async = False
        self.checkers = {}  # item key -> the thread checking or landing it (its item is `checking` or `landing`)
        self.unread: dict[str, tuple[Item, Run, bool, float]] = {}  # item key -> (item, run, over, when to look again)
        self.repo_checks = {}  # repo -> lock: one repo's checks and landings run one at a time, as in the tick
        self._mine = threading.local()  # (key, check id) of the check this thread runs: its writes carry that id
        self.runner.on_landing = self._landing_begun
        # item key -> the account whose merge fixer settles its landing's conflict now (ticket 344), its repo's lock free
        self.fixing: dict[str, str] = {}
        self.runner.fixer_agent, self.runner.aside, self.runner.cut_off = self._fixer_pick, self._aside, self._agent_stopped
        self.note_path = None  # wayfinder/runs/hub-now.md: `serve` sets it; tests leave the vault alone
        self.note_seen = (None, 0, "")  # (the queue's shape at the last write, when, the text written)
        # the hourly tidy of the hub's old work folders (ticket 251): `serve` turns it on; tests of other things never
        # touch their temp home's worktrees. tidy_at: when the last pass started; tidying: one runs now (its thread)
        self.tidy_on, self.tidy_async, self.tidy_at, self.tidying = False, False, 0.0, False
        self.run_files_on = False  # the daily move of old runs' files out of the owner's vault: only `serve` turns it on
        self.caches_on = False  # the daily clearing of the user's own sem and npx caches: only `serve` turns it on
        self.swept_at = 0.0
        self.folder_sizes: dict[str, tuple[float, int]] = {}
        # the board's quiet rows leave on their own every CLEAR_QUIET_EVERY (ticket 252), counted from the hub's start
        self.quiet_at = float(hub.now())
        self.idle_unsaid: dict[str, int] = {}  # _set_waits: queued, nothing running, no reason -> calls in a row
        # (began, ended, account) of each builder session of the last days -> its repo, and the write of history.db it has
        self.built: dict[tuple[float, float, Any], str] = {}
        self.built_as_of: int | None = None
        self._hub_fields()

    def _hub_fields(self) -> None:
        """A new hub's board: no hub update waits (an earlier process's line goes), a failed switch that left this
        hub on the previous build is named (queue["hub_pinned"], ticket 135), and no repo is held (ticket 223: a
        restart lifts every hold, and its open question goes)."""
        self._lift_holds(list(self._holds()), "the hub: it restarted")
        pin = hub_rebuild.pinned(self.hub.home)
        here = hub_git._git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel")
        if pin and here and os.path.realpath(pin["dir"]) != os.path.realpath(here):
            pin = None  # a pin this process does not run from (a hub started by hand elsewhere)
        with self.hub._lock:
            q = self.hub._data["queue"]
            shown = {"sha": str(pin.get("sha") or "")[:9], "to": (str(pin["to"])[:9] if pin.get("to") else None),
                     "why": str(pin.get("why") or ""), "at": float(pin.get("at") or 0)} if pin else None
            if q.get("hub_update") is None and q.get("hub_pinned") == shown:
                return
            q.pop("hub_update", None)
            if shown:
                q["hub_pinned"] = shown
            else:
                q.pop("hub_pinned", None)
            q["version"] += 1
            self.hub._save()

    @property
    def limit(self) -> float:
        """How long a worker may run before its process group is killed (the runner's, so both agree)."""
        return self.runner.limit

    @limit.setter
    def limit(self, value: float) -> None:
        self.runner.limit = value

    def _limit_of(self, item: Item) -> float:
        """How long this running item may take from its `started`: a stage (its item holds `integrate`) has its own,
        scaled by the tickets it plays (`integrate["members"]`, those that landed) and longer with a full build in it
        (`integrate["build"]`)."""
        stage = item.get("integrate")
        if not stage:
            return self.limit
        members = stage.get("members") if isinstance(stage, Mapping) else None
        build = isinstance(stage, Mapping) and bool(stage.get("build"))
        return hub_base.integrate_limit(len(members) if isinstance(members, (list, tuple)) else 1, build)

    def sbmap(self, *args: str) -> tuple[int, str, str]:
        try:
            r = subprocess.run([sys.executable, str(hub_base.SBMAP), *args], capture_output=True, text=True,
                               errors="replace", timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            return 1, "", str(e)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def _repo_failed(self, repo: str | None, step: str, e: BaseException, key: str | None = None) -> None:
        """One repo's step raised on one item (ticket 223: the night of 2026-12-02, one repo's start error ended every
        pass for every repo). The caller already caught it, so the other items and repos go on in the same pass. A new
        error prints once with its traceback; the same one TICK_FAILS passes in a row holds the repo (_hold_repo).
        Call it with the hub's lock free (it may ask the owner). Never raises."""
        if not repo:
            return  # an item of no repo: its own step's handler already dealt with it
        try:
            sig, at = "{}: {}".format(type(e).__name__, e), (str(repo), step)
            rec = self.repo_errors.get(at)
            if rec is None or rec["error"] != sig:
                rec = self.repo_errors[at] = StepError(error=sig, passes=0, since=self.hub.now(), seen=0)
                print("sb hub queue: {} could not {} {} (the other repos go on): {}\n{}".format(
                    Path(repo).name, step, key or "", sig, "".join(traceback.format_exception(e)).rstrip()),
                    file=sys.stderr, flush=True)
            self.pass_repo_fails.add(at)
            if rec["seen"] == self.passes:
                return  # several items of one repo failing in one pass count once
            rec["seen"] = self.passes
            rec["passes"] += 1
            if rec["passes"] >= hub_base.TICK_FAILS:
                self._hold_repo(str(repo), step, rec, key)
        except Exception as e2:
            print("sb hub queue: {} could not {}, and noting it raised too: {}: {}".format(
                repo, step, type(e2).__name__, e2), file=sys.stderr, flush=True)

    def _hold_repo(self, repo: str, step: str, rec: StepError, key: str | None) -> None:
        """A repo's step failed the same way TICK_FAILS passes in a row: nothing new starts in it, its queued items say
        why, and the owner is asked once (Retry lifts it; so does a hub restart). A repo already held is not asked
        again."""
        with self.hub._lock:
            if str(repo) in (self.hub._data["queue"].get("repo_holds") or {}):
                return
        text = ("The hub could not {} {}in {} the same way {} passes in a row since {}: {}. Nothing new starts in {} "
                "until it is fixed; the other repos go on. Retry tries again at the next pass; a hub restart does too."
                ).format(step, key + " " if key else "", Path(repo).name, rec["passes"],
                         time.strftime("%H:%M", time.localtime(rec["since"])), rec["error"], Path(repo).name)
        asked = self.hub.ask("sb-hub", text, [HOLD_RETRY, HOLD_KEEP], HOLD_KEEP, 10 * 365 * 86400)["id"]
        print("sb hub queue: {} is held: {} failed {} passes in a row: {}".format(
            Path(repo).name, step, rec["passes"], rec["error"]), file=sys.stderr, flush=True)
        with self.hub._lock:
            q = self.hub._data["queue"]
            q.setdefault("repo_holds", {})[repo] = RepoHold(step=step, error=rec["error"], since=rec["since"], key=key,
                                                            asked=asked)
            q["version"] += 1
            self.hub._save()

    def _holds(self) -> dict[str, RepoHold]:
        """repo -> its hold (a copy), for the repos held now."""
        with self.hub._lock:
            return dict(cast(dict[str, RepoHold], self.hub._data["queue"].get("repo_holds") or {}))

    @staticmethod
    def hold_words(h: Mapping[str, Any]) -> str:
        """What a held repo's queued items wait for, in words."""
        return "the hub could not {}: {}".format(h["step"], h["error"])

    def _lift_holds(self, repos: Sequence[str], by: str) -> None:
        """These repos are held no more: their records go, the errors that held them are forgotten (the next pass tries
        afresh, from no count), and a question still open is closed as answered `by`."""
        if not repos:
            return
        now = self.hub.now()
        with self.hub._lock:
            q = self.hub._data["queue"]
            holds = q.get("repo_holds") or {}
            for repo in repos:
                h = holds.pop(repo, None)
                a = self.hub._data["questions"].get((h or {}).get("asked") or "")
                if a is not None and a.get("answer") is None:
                    a["answer"], a["by"], a["answered"] = HOLD_KEEP, by, now
            if not holds:
                q.pop("repo_holds", None)
            q["version"] += 1
            self.hub._save()
        for at in [at for at in self.repo_errors if at[0] in repos]:
            del self.repo_errors[at]

    def _retry_holds(self) -> None:
        """Each held repo whose question the owner answered Retry is held no more: its items start at this pass."""
        holds = self._holds()
        with self.hub._lock:
            qs = self.hub._data["questions"]
            go = [r for r, h in holds.items() if (qs.get(h.get("asked") or "") or {}).get("answer") == HOLD_RETRY]
        self._lift_holds(go, "you")

    # ---- state, always under the hub's lock ----

    def _to_back(self, key: str) -> None:
        """Put a queued ticket after everything else queued, yet before the queued tickets that wait on it
        (sbqueue.move's clamp), as the owner's drag would."""
        try:
            rows = self.hub.tickets()
        except (OSError, ValueError, subprocess.SubprocessError):
            rows = []
        with self.hub._lock:
            q = self.hub._data["queue"]
            queued = [i for i in q["items"] if i.get("kind") == "ticket" and i["state"] == "queued"]
            by = {i["key"]: i for i in queued}
            if key not in by:
                return
            moved = sbqueue.move([i["key"] for i in queued], key, len(queued), rows)
            q["items"] = [i for i in q["items"] if i["key"] not in by] + [by[k] for k in moved]
            q["version"] += 1
            self.hub._save()

    def _update(self, key: str, front: bool = False, drop: Iterable[str] = (), **fields: Any) -> bool:
        """Change one item; `front` puts it first among the queued ones; the fields in `drop` are removed. A check's
        thread writes its own item only while that item is still in the same check (its `check` id, the version the
        write carries): a stale write fails (False) instead of overwriting what changed meanwhile."""
        mine = getattr(self._mine, "check", None)
        with self.hub._lock:
            q = self.hub._data["queue"]
            item = next((i for i in q["items"] if i["key"] == key), None)
            if item is None:
                return False
            if mine and mine[0] == key and (item["state"] not in hub_base.CHECKING
                                            or (item.get("check") or {}).get("id") != mine[1]):
                print("sb hub queue: {}: a stale write from its check {} was refused (it is {} now)".format(
                    key, mine[1], item["state"]), file=sys.stderr, flush=True)
                return False
            for f in drop:
                item.pop(f, None)
            if "recheck_at" in fields:  # the time is a row in the timers table, never a field of the item
                self.hub.timer_recheck(item, fields.pop("recheck_at"))
            item.update(fields)
            self.hub._end_rows(key)
            if front:
                q["items"].remove(item)
                at = next((n for n, i in enumerate(q["items"]) if i["state"] == "queued"), len(q["items"]))
                q["items"].insert(at, item)
            q["version"] += 1
            self.hub._save()
            return True

    def _add_spend(self, item: Item, run: Run, res: Result | None = None, over: bool = False) -> None:
        """Add this try's cost (worker minutes, check minutes, tokens from its part of the log) to the item's
        `spend`; it goes on the ticket's note when the item ends (_note_spend). The session itself (_session_of) is
        kept on the item too (Hub.keep_session)."""
        with self.hub._lock:
            cur = next((i for i in self.hub._data["queue"]["items"] if i["key"] == item["key"]), None)
            prev = dict((cur or {}).get("spend") or {})
        self._keep_session(item, run)
        self._update(item["key"], spend=self._spend_of(item, run, res, prev))

    def _keep_session(self, item: Item, run: Run) -> None:
        """Keep an agent's session on its item; the hub's own turn in a stage (hub_play) is no agent's."""
        if not (item.get("integrate") or {}).get("hub_plays"):
            self.hub.keep_session([item["key"]], self._session_of(item, run))

    def _session_of(self, item: Item, run: Run) -> dict[str, Any]:
        """One worker's or integrator's session as the item keeps it (hub_usage.session_record)."""
        return hub_usage.session_record(
            "integrator" if item.get("integrate") else "worker", run, item.get("started") or self.hub.now(), self.hub.now(),
            run.get("agent") or item.get("runner"), item.get("model") or (run.get("t") or {}).get("tier") or "sonnet")

    def _spend_of(self, item: Item, run: Run, res: Result | None = None, prev: Mapping[str, Any] | None = None) -> Spend:
        """This try's cost added to `prev` (an item's `spend` so far): see _add_spend."""
        now = self.hub.now()
        began = item.get("started")
        got = hub_agents.log_spend(run.get("log"), run.get("start") or 0) if run.get("log") else None
        prev = prev or {}
        spend: Spend = {"run_minutes": prev.get("run_minutes", 0) + (max(0, now - began) / 60 if began else 0),
                 "check_minutes": prev.get("check_minutes", 0) + sum(c.get("secs") or 0 for c in (res or {}).get("checks") or []) / 60,
                 "tries": prev.get("tries", 0) + 1, "model": item.get("model") or (run.get("t") or {}).get("tier") or "sonnet",
                 "account": run.get("agent") or item.get("runner")}
        for k in ("tokens_in", "tokens_out", "cache_read", "cost_usd"):
            if prev.get(k) is not None or got:
                spend[k] = (prev.get(k) or 0) + (got[k] if got else 0)  # pyright: ignore[reportGeneralTypeIssues]  # the token keys are ints, cost_usd a float: the loop joins them
        return spend

    def _note_spend(self, key: str, state: str) -> None:
        """The item's `spend` on its ticket's note (sbmap spend adds to what the note has), then cleared."""
        with self.hub._lock:
            item = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        spend = (item or {}).get("spend")
        if item is None or item["kind"] != "ticket" or not spend:
            return
        try:
            m, _, num = key.rpartition("#")
            args = ["{}={}".format(k, round(spend[k], 4) if isinstance(spend[k], float) else spend[k])
                    for k in ("run_minutes", "check_minutes", "tries", "tokens_in", "tokens_out", "cache_read", "cost_usd")
                    if spend.get(k) is not None]
            args += ["{}={}".format(k, v) for k, v in (("model", spend.get("model")), ("account", spend.get("account")),
                                                      ("night", item.get("night")), ("outcome", state)) if v]
            rc, out, err = self.runner.sbmap("spend", m, num, *args)
            if rc != 0:
                print("sb hub queue: spend for {}: {}".format(key, err or out), file=sys.stderr, flush=True)
                return
        except Exception as e:  # the note is a record: never blocks the item's end
            print("sb hub queue: spend for {}: {}".format(key, e), file=sys.stderr, flush=True)
            return
        self._update(key, drop=("spend",))

    def _end(self, key: str, state: str, **fields: Any) -> None:
        if state in ("done", "failed"):
            fields.setdefault("media", self.hub.media_of(key))
        self._note_spend(key, state)
        self._update(key, state=state, ended=self.hub.now(), pid=None, pid_start=None, **fields)

    def _row(self, key: str) -> tuple[bool, Row | None]:
        return self.runner.row(key)

    def _release(self, key: str) -> None:
        self.runner.release(key)

    # ---- workers that ended, ran too long, or were lost with a restart ----

    @staticmethod
    def _silent(run: Run) -> bool:
        """Whether a running worker's log has not grown for WORKER_SILENT, by the real clock, counted from when this
        hub first watched the run (so a restart, or an old log from an earlier try, never ends one at once)."""
        seen = run.setdefault("seen", time.time())
        try:
            wrote = os.path.getmtime(run["log"]) if run.get("log") else None
        except OSError:
            wrote = None
        return wrote is not None and time.time() - max(wrote, seen) > hub_base.WORKER_SILENT

    def _unsay(self, key: str) -> None:
        """What the hub told a worker that ended before its hook took it is lost: the next one on this ticket answers to
        the same key, and would hear that its own time is nearly over."""
        with self.hub._lock:
            for m in self.hub._data["messages"].values():
                if m["to"] == key and m["delivered"] is None and m["text"].startswith(hub_base.HUB_SAYS):
                    m["lost"] = self.hub.now()

    def _stopped_in_checks(self, key: str) -> None:
        """Stop ended a ticket's checks (hub_base.StopAsked): it ends as stopped by you, its work where it is; its worker
        ended already, so only its checks ran."""
        with self.hub._lock:
            asked = next((dict(i) for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        if asked is not None and asked.get("stop_asked"):
            self._stop_asked({**asked, "pid": None})
        else:
            hub_base._STOP_ASKED.discard(key)

    @contextmanager
    def _turn(self, repo: str, key: str) -> Iterator[None]:
        """This check thread's turn on its repo's lock (repo_checks); _aside lets go of it in between. The owner's Stop
        on `key` ends the wait for it (StopAsked): a stopped ticket neither waits out the others' checks nor lands."""
        lock = self.repo_checks.setdefault(repo, threading.Lock())
        while not lock.acquire(timeout=0.5):
            if key in hub_base._STOP_ASKED:
                raise hub_base.StopAsked(key)
        if key in hub_base._STOP_ASKED:
            lock.release()
            raise hub_base.StopAsked(key)
        self._mine.turn = lock
        try:
            yield
        finally:
            if self._mine.turn is not None:
                lock.release()
            self._mine.turn = None

    def _off_tick(self, key: str, repo: str | None, step: str, job: Callable[[], object],
                  failed: Callable[[Exception], object], turn: bool = True) -> None:
        """Run a long job of the tick on a thread of its own (inline when `check_async` is off), so workers are reaped,
        stopped and started meanwhile. `key` is in `judging` until it ends, and a second one for it does not start.
        With `turn` it waits for its repo's checks (_turn). A job that returns False did nothing yet: it is looked at
        again at the next pass, not at once. One that raises goes to `failed`; a Stop ends its ticket."""
        if key in self.judging:
            return
        self.judging[key] = (str(repo or ""), step)

        def go() -> None:
            again: object = None
            try:
                with self._turn(str(repo or ""), key) if turn else nullcontext():
                    hub_base._CHECKING.key = key  # Stop ends its checks, as those of a worker's ticket
                    try:
                        again = job()
                    finally:
                        hub_base._CHECKING.key = None
            except hub_base.StopAsked:
                self._stopped_in_checks(key)
            except Exception as e:
                try:
                    failed(e)
                except Exception as e2:  # never kills the hub; its item is as it was, for the next pass
                    print("sb hub queue: {} of {}: {}: {}".format(step, key, type(e2).__name__, e2), file=sys.stderr,
                          flush=True)
            finally:
                self.judging.pop(key, None)
                if again is not False:
                    self.hub.queue_kick.set()  # what waited on it may start now
        if self.check_async:
            threading.Thread(target=go, daemon=True, name="sb-hub {} {}".format(step, key)).start()
        else:
            go()

    def _work_left(self, item: Item) -> str:
        """Where a stopped worker's work is, in words: its branch and worktree, else the checkout's changed files."""
        if item.get("tree"):
            return "Its work stays on branch {} in the worktree {}.".format(item.get("branch"), item["tree"])
        repo = item.get("repo")
        if not repo:
            return "It had no checkout yet."
        names = []
        for args in (("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")):
            rc, out, _ = hub_git._git_run(repo, *args)
            names += [n for n in out.splitlines() if n and n not in names] if rc == 0 else []
        made = ""
        if item.get("base_sha"):
            rc, out, _ = hub_git._git_run(repo, "rev-list", "--count", "{}..HEAD".format(item["base_sha"]))
            if rc == 0 and out.strip() not in ("", "0"):
                made = " Commits since it started: {} (on the checkout's branch).".format(out.strip())
        files = ("Files left changed in the checkout {}: {}.".format(repo, ", ".join(names)) if names else
                 "No file is left changed in the checkout {}.".format(repo))
        return files + made

    def _bundle_ready(self, item: Item, by: Mapping[str, Row], mine: Mapping[str, Row], live: Collection[str],
                      landed: Collection[str], rows: Sequence[Row]) -> tuple[list[Row], list[tuple[str, str]]]:
        """(rows, apart) of a bundle about to start: the rows of the members that run in it, in order, and (key, why)
        for each that goes alone instead: not open, not ready, or waiting on what is neither in the bundle before it
        nor landed."""
        ok, apart = [], []
        for k in item["bundle"]["keys"]:
            t = by.get(k)
            if k == item["key"]:
                ok.append(t)
                continue
            if t is None:
                apart.append((k, "left its bundle: no longer open"))
                continue
            state, reason = sbqueue.classify(mine[k], live, rows)
            inside = {sbqueue.key(m) for m in ok}
            late = [k for k in (sbqueue._blocker_key(t, b, rows) for b in t["blocked_by_open"])
                    if k not in inside and k not in landed]
            if state != "ready":
                apart.append((k, "left its bundle: {}: {}".format(state, reason)))
            elif late:
                apart.append((k, "left its bundle: it waits on {}, which has not landed".format(late[0])))
            else:
                ok.append(t)
        return ok, apart

    def _bundle_run(self, item: Item, run: Run | None = None) -> Run:
        """The run of a bundle's worker, from what its item recorded, with what `run` still knows on top."""
        rec = {"t": None, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
               "first_base": item.get("first_base") or item.get("base_sha"), "log": item.get("log"),
               "start": item.get("log_start") or 0, "tree": item.get("tree"), "branch": item.get("branch"),
               "folder": item.get("run")}
        return {**rec, **{k: v for k, v in (run or {}).items() if v is not None}}

    def _reviewing(self) -> list[Review]:
        """The reviews whose process still runs; one that ended may be kept a while for the ticket list (_reviews)."""
        return [rv for rv in list(self.reviews.values()) if rv.get("ended_over") is None]

    def _review_free_at(self) -> float:
        """When a review may run again after its account stopped: now while another can take it, else the first reset."""
        now = self.hub.now()
        with self.hub._lock:
            free = [max(e.get("limited_until") or 0, now) for e in self.hub._data["installed"].values()
                    if hub_agents.driver_for(e).can_review and e.get("login") != "expired" and not e.get("no_sandbox")]
        return min(free, default=now + hub_base.RECHECK_EVERY)

    def _review_run(self, item: Item, row: Row) -> Run:
        return {"t": row, "agent": item.get("runner"), "inst": {}, "base": item.get("base_sha"),
                "first_base": item.get("first_base"), "log": item.get("log"), "folder": item.get("run"),
                "tree": item.get("tree"), "branch": item.get("branch")}

    def _queue_first(self, key: str) -> None:
        """Queue this ticket ahead of all that is queued; one already on the list and past waiting stays as it is.
        ValueError when the queue does not take it."""
        def state() -> str | None:
            with self.hub._lock:
                return next((i["state"] for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
        if state() is None:
            out = self.hub.queue_add([key])
            if state() is None:
                raise ValueError("{} was not queued: {}".format(key, "; ".join(
                    x["reason"] for x in out.get("left_out") or []) or "no reason given"))
        if state() == "queued":
            self._update(key, front=True)

    def _board(self, map_name: str, remember: bool = True) -> str | None:
        """The map's run board for tonight (`sbmap run <map>` once a night), or None when sbmap failed."""
        with self.hub._lock:
            board = self.hub._data["queue"].get("runs", {}).get(map_name)
        if board:
            return board
        rc, out, err = self.sbmap("run", map_name)
        if rc != 0 or not out:
            return None
        board = str(hub_run._vault() / out.splitlines()[-1])  # sbmap prints it vault-relative (absolute outside the vault)
        if remember:
            with self.hub._lock:
                self.hub._data["queue"].setdefault("runs", {})[map_name] = board
                self.hub._save()
        return board

    def _track(self, key: str, run: Run) -> None:
        """Hold a started worker; a cost is learned only from a worker no other one of its agent overlapped."""
        others = [r for r in list(self.procs.values()) if r["agent"] == run["agent"]]  # other threads start and end some
        for r in others:
            r["alone"] = False
        run["alone"] = not others
        self.procs[key] = run

    @property
    def whole(self) -> Supervisor:
        """The Supervisor this part belongs to, for what takes one (a kind's stage)."""
        return cast("Supervisor", self)

    # ---- called here or in a lower part, written in a higher one (the file is named) ----

    @contextmanager
    def _undoing(self, key: str) -> Iterator[None]:
        raise NotImplementedError("hub_sup_mending")

    def _backed_out(self, c: Mapping[str, Any]) -> None:
        raise NotImplementedError("hub_sup_mending")

    def _landing_begun(self, key: str, sha: str) -> None:
        raise NotImplementedError("hub_sup_landing")

    def _fixer_pick(self, run: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        raise NotImplementedError("hub_sup_accounts")

    @contextmanager
    def _aside(self, ticket: str, agent: str, note: str | None = None) -> Iterator[None]:
        raise NotImplementedError("hub_sup_landing")

    def _agent_stopped(self, stop: Mapping[str, Any]) -> None:
        raise NotImplementedError("hub_sup_accounts")

    def _stop_asked(self, item: Item) -> None:
        raise NotImplementedError("hub_sup_landing")

    def _finish_bundle(self, item: Item, run: Run, over: bool, cut: str | None = None, broke: bool = False) -> None:
        raise NotImplementedError("hub_sup_bundles")


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_editors  # noqa: E402
import sbqueue  # noqa: E402
import hub_agents  # noqa: E402
import hub_base  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_usage  # noqa: E402
