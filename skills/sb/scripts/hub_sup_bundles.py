# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""Bundles (ticket 117): one worker builds 2 to 4 tickets in order, one commit each.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, NotRequired, Sequence, TypedDict


if TYPE_CHECKING:
    from hub_sup_mending import Mending as Below  # the parts under this one, for the type check only
else:
    Below = object  # Supervisor puts the parts together


class BundleStep(TypedDict):
    """One ticket of a bundle as _finish_bundle judged it, kept in bundle["done"] so a restart goes on from it."""
    key: str
    gone: NotRequired[str]  # it is no longer open: why
    note: NotRequired[str]  # it goes back to the queue alone: why
    res: NotRequired[Result]  # its TicketRun verdict, when it was checked


class Bundles(Below):
    """Bundles (ticket 117): one worker builds 2 to 4 tickets in order, one commit each."""

    # ---- bundles (ticket 117): one worker builds 2 to 4 tickets in order, one commit each ----

    def _single(self, bundled: Mapping[str, Any], k: str, state: str, note: str, name: str | None = None,
                **fields: Any) -> Item:
        """A queue item of its own for ticket `k` of the bundle item `bundled` (its bundle `name`): it runs alone
        from now on."""
        it = {**hub_state.Hub._item(k), "state": state, "note": note,
              "from_bundle": name or (bundled.get("bundle") or {}).get("name") or bundled.get("from_bundle") or "bundle"}
        for f in ("night", "by", "agent", "failed_on"):
            if bundled.get(f) is not None:
                it[f] = bundled[f]
        it.update(fields)
        return it

    def _unbundle(self, item: Item, why: str) -> None:
        """A bundle that could not start: every ticket of it back in the queue as a single item, no try spent."""
        for k in sbqueue.item_keys(item):
            self._release(k)
        with self.hub._lock:
            q = self.hub._data["queue"]
            cur = next((i for i in q["items"] if i["key"] == item["key"]), None)
            if cur is None or not cur.get("bundle"):
                return
            at = q["items"].index(cur)
            name = cur["bundle"]["name"]
            for k in reversed(cur["bundle"]["keys"][1:]):
                q["items"].insert(at + 1, self._single(cur, k, "queued", why))
            for f in ("bundle", "runner", "pid", "pid_start", "tree", "branch", "paths"):
                cur.pop(f, None)
            cur.update(state="queued", note=why, from_bundle=name, started=None)  # the contract's started is nullable, never absent
            q["version"] += 1
            self.hub._save()

    def _member_item(self, item: Item, run: Run, t: Row, tree: str | None, branch: str | None) -> Item:
        """The queue item a bundle's ticket ends up as: what it ran in and on, as a single run would record it."""
        return self._single(item, sbqueue.key(t), "running", "", repo=t["repo"], map=t["map"], title=t["title"],
                            model=item.get("model"), runner=item.get("runner"), started=item.get("started"),
                            tree=tree, branch=branch, paths=list(t.get("paths") or []), layer=None,
                            base_sha=run.get("base"), first_base=run.get("base"), log=run.get("log"),
                            log_start=run.get("start") or 0, run=run.get("folder"), **hub_run.frozen_of(t))

    def _finish_bundle(self, item: Item, run: Run, over: bool, cut: str | None = None, broke: bool = False) -> None:
        """A bundle's worker ended (or was stopped, or the hub restarted without it, `cut` saying why): its commits
        are matched to its tickets by their `Ticket:` lines and each is checked and landed in bundle order from a
        worktree of its own, as a single run's would be. The first that does not land, and every one after it, go
        back to the queue as single items (the failed one as its next try, its failure in its brief; the rest
        afresh); a ticket no commit was made for once the worker was cut short was not reached. Each step is saved
        on the item (`bundle.done`), so a restart in the middle goes on from there and never starts or lands a
        ticket twice. Then every ticket becomes a queue item of its own, with its share of the run's cost."""
        key = item["key"]
        with self.hub._lock:
            cur = next((i for i in self.hub._data["queue"]["items"] if i["key"] == key), None)
            b = json.loads(json.dumps((cur or item).get("bundle") or {}))
        if not b.get("keys"):
            return
        given = {sbqueue.key(m): m for m in (run.get("t") or {}).get("members") or []}
        rows = self.hub._fresh_tickets()
        if rows is None and not given:
            return  # the tickets cannot be read: the item stays as it is and is judged at a later pass
        by = {sbqueue.key(t): t for t in rows or []}
        tickets = [by.get(k) or (given.get(k) if rows is None else None) for k in b["keys"]]
        if "done" not in b:  # how the worker ended, kept: a restart while it is judged judges alike
            stop = hub_run.stop_of(run, self.hub.now()) if not (over or cut) and run.get("log") and run.get("agent") else None
            if stop:
                self._agent_stopped(stop)
            b.update(done=[], cut=cut or (hub_usage.ran_past(self.limit) if over else "{} stopped {}".format(
                run.get("agent"), hub_run.STOP_WHY[stop["kind"]]) if stop else None), total=self._spend_of(item, run),
                     session=self._session_of(item, run))
            item = {**item, **self._failed_on(stop)}  # each of its tickets keeps it (_single)
            self._update(key, bundle=b, **self._failed_on(stop))
        tree, base = run.get("tree"), run.get("base")
        inst = run.get("inst") or self.hub._data["installed"].get(run.get("agent") or "") or {}
        if tree and not (over or cut) and Path(tree).is_dir() and hub_agents.driver_for(inst).hub_commits(inst):
            hub_run.hub_commit(tree, [t for t in tickets if t], run.get("folder"))  # its worker could not (ticket 270)
        commits = hub_git.bundle_commits(tree, base, [t for t in tickets if t]) if tree and base and Path(tree).is_dir() else {}
        first_t = next((t for t in tickets if t), None)
        repo = (first_t or {}).get("repo") or item.get("repo")
        if repo and self.kinds.of(repo).stage(repo):  # a kind with a stage lands its bundles its own way
            self.kinds.of(repo).land_bundle(self.whole, item, run, b, tickets, commits, over, cut, broke)
            return
        done = {d["key"] for d in b["done"]}
        broken = next((d["key"] for d in b["done"] if d.get("gone") is None and (d.get("res") or {}).get(
            "state") != "landed"), None)
        for k, t in zip(b["keys"], tickets):
            if k in done:
                continue
            d: BundleStep = {"key": k}
            if t is None:
                d["gone"] = hub_run.closed_note(k)[1] or "resolved or out of scope since it was queued"
            elif broken or broke:
                d["note"] = ("back in the queue as a single run: " + hub_base.firstline(cut) if broke and not broken else
                             "back in the queue as a single run: {} came before it in its bundle and did not land"
                             .format(broken))
            elif commits.get(k) is None and b.get("cut"):
                d["note"] = "back in the queue as a single run: its bundle's worker ended before it ({})".format(
                    hub_base.firstline(b["cut"]))
                broken = k
            else:
                d["res"] = self._bundle_land(item, run, t, commits.get(k))
                if d["res"]["state"] != "landed":
                    broken = k
            if t is not None and d.get("res") is None:
                self._release(k)
            b["done"].append(d)
            self._update(key, bundle=b)  # saved before the next one lands
        self._fan_out(item, run, b, tickets, commits)

    def _bundle_land(self, item: Item, run: Run, t: Row, sha: str | None) -> Result:
        """One bundle ticket's result (TicketRun.finish): its own worktree cut at its commit (at the checkout's head
        when it made none), rebased onto the checkout, checked, and landed or tried again from there."""
        repo = t["repo"]
        tree, branch = hub_git.tree_of(self.hub.home, repo, t["map"], t["num"])
        it = self._member_item(item, run, t, tree, branch)
        sub = {**run, "t": t, "tree": tree, "branch": branch, "first_base": run.get("base")}
        at = sha or hub_git._git(repo, "rev-parse", "HEAD")
        src_tree = run.get("tree")
        if sha and src_tree and hub_git.submodule_paths(repo):
            why = hub_git.submodules_home(repo, src_tree, sha)
            if why:
                return self.runner.fail(it, sub, "could not land: " + why, sha)
        why = hub_git.make_tree(repo, tree, branch, at, t.get("paths"), sbqueue.key(t)) if at else "the checkout has no commit"
        if why:
            return self.runner.fail(it, sub, "could not make its worktree: " + hub_base.firstline(why), sha)
        return self.runner.finish(it, sub, False, recheck=True)

    def _fan_out(self, item: Item, run: Run, b: dict[str, Any], tickets: Sequence[Row | None],
                commits: Mapping[str, str | None]) -> None:
        """Every ticket of a judged bundle as a queue item of its own, in bundle order where the bundle stood, each
        with its share of the run's spend (sbqueue.turn_shares: by the worker's turns between its commits); then
        each judged one's result is applied as a single run's is."""
        key, now = item["key"], self.hub.now()
        rows = [t or {"map": sbqueue.map_of(k), "num": int(k.rsplit("#", 1)[1])} for k, t in zip(b["keys"], tickets)]
        try:
            with open(run.get("log") or "", "rb") as f:
                f.seek(run.get("start") or 0)
                text = f.read().decode("utf-8", "replace")
        except (OSError, TypeError):
            text = ""
        parts = sbqueue.split_spend(b["total"], sbqueue.turn_shares(text, rows)) if b.get("total") else [None] * len(rows)
        kept = [d["key"] for d in b["done"] if d.get("note") and commits.get(d["key"])]
        cuts = hub_usage.split_session(b["session"], sbqueue.turn_shares(text, rows)) if b.get("session") else []
        made, apply_ = [], []
        for d, t, part in zip(b["done"], tickets, parts):
            k = d["key"]
            if t is None:
                it = self._single(item, k, "skipped", "no longer open: " + d["gone"], ended=now)
            elif d.get("res") is not None:
                it = self._member_item(item, run, t, d["res"].get("tree"), d["res"].get("branch"))
                apply_.append((it, d["res"]))
            else:
                sha = commits.get(k)
                it = self._single(item, k, "queued", d["note"] + (
                    ". Its earlier commit {} is on branch {} in {}".format(sha[:9], run.get("branch"), run.get("tree"))
                    if sha else ""), title=t["title"])
            if part:
                res = d.get("res") or {}
                part["check_minutes"] = round(part.get("check_minutes", 0) + sum(  # pyright: ignore[reportArgumentType]  # split_spend (sbqueue, untyped) reads as ints; check_minutes is a float
                    c.get("secs") or 0 for c in res.get("checks") or []) / 60, 4)
                it["spend"] = part
            if cuts:
                whole = (b["session"]["at"], b["session"].get("log_from"))
                it["sessions"] = [s for s in item.get("sessions") or [] if (s["at"], s.get("log_from")) != whole] + [cuts[len(made)]]
            made.append(it)
        me = threading.current_thread()
        with self.hub._lock:
            q = self.hub._data["queue"]
            lead = next((i for i in q["items"] if i["key"] == key), None)
            at = q["items"].index(lead) if lead is not None else len(q["items"])
            if lead is not None:
                q["items"].remove(lead)
            # a judged one goes in still `checking`, under this check's id and held by this thread, until its
            # result is applied: the check's own writes to it stand, no tick resumes it meanwhile, and a restart
            # in between runs its checks again rather than a worker (ticket 141)
            for it, _ in apply_:
                it.update(state="checking", check=dict((lead or item).get("check") or {}))
                self.checkers[it["key"]] = me
            for n, it in enumerate(made):
                q["items"].insert(at + n, json.loads(json.dumps(it)))
            q["version"] += 1
            self.hub._save()
        try:
            for it, res in apply_:
                self._update(it["key"], checks=res["checks"])
                self._apply(it, res)
                if res["state"] in hub_rebuild.ON_DISK and res.get("commit") and it.get("repo"):
                    self.runner.rebuild_after(it["repo"], run.get("base"), res["commit"])
        finally:
            for it, _ in apply_:
                if self.checkers.get(it["key"]) is me and it["key"] != key:  # the lead's is let go by its check
                    self.checkers.pop(it["key"], None)
        if run.get("tree") and not kept:
            hub_git.drop_tree(item.get("repo") or rows[0].get("repo"), run["tree"], run.get("branch") or "")  # pyright: ignore[reportArgumentType]  # bundle rows always carry repo


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_base  # noqa: E402
import sbqueue  # noqa: E402
import hub_agents  # noqa: E402
import hub_git  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_usage  # noqa: E402
from hub_sup_base import Item, Row, Run, Result  # noqa: E402
