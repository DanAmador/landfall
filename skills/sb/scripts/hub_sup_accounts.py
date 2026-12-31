# pyright: basic, reportMissingParameterType=error, reportUnknownParameterType=error, reportMissingTypeArgument=error
"""The accounts the queue runs on: their usage, learned costs, login and limits, and which one has room.
A part of hub_supervisor.Supervisor, which puts the hub_sup_*.py parts together."""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence


if TYPE_CHECKING:
    from hub_sup_base import Base as Below  # the parts under this one, for the type check only
else:
    Below = object  # Supervisor puts the parts together


class Accounts(Below):
    """The accounts the queue runs on: their usage, learned costs, login and limits, and which one has room."""

    # ---- usage: each account's readings, its learned costs, the brake, the login ----

    def _consume(self, run: Run | Review, final: bool = False) -> None:
        """Read what the worker printed since the last look: its usage readings and a login failure."""
        pos = run.get("pos", run.get("start", 0))
        try:
            with open(run["log"], "rb") as f:
                f.seek(pos)
                data = f.read()
        except OSError:
            return
        end = len(data) if final else data.rfind(b"\n") + 1  # a line still being written waits for the next look
        if not end:
            return
        run["pos"] = pos + end
        text = data[:end].decode("utf-8", "replace")
        if hub_usage.logged_out(hub_usage._said(text)):
            run["auth"] = True
        if (run.get("inst") or {}).get("kind") == "agy" and self.agy_usage:
            used = hub_usage.agy_usage(text)
            if used:
                self._agy_tokens(run["agent"], used)
        got = hub_usage.readings(text)
        for u, _ in got:
            run.setdefault("u0", u)
            run["u1"] = u
        self._usage(run["agent"], got)

    def _usage(self, name: str, got: Sequence[tuple[hub_usage.UsageReading, float | None]]) -> None:
        """Store an agent's newest reading; a window marked rejected limits it until its exact reset; a cost
        waiting for the reading after its ticket (see _learn) is learned from it."""
        if not got:
            return
        now = self.hub.now()
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None:
                return
            u, rejected = got[-1]
            old = inst.get("usage")
            if old and not hub_usage._same_window(old, u) and old.get("at", 0) > self.hub._data.get("usage_sampled", 0):
                self._sample_line(name, old)  # a window's last reading goes on record before the next one replaces it
            inst["usage"] = {**u, "at": now}
            if rejected and rejected > now:
                inst["limited_until"] = rejected
            elif (inst.get("kind") == "agy" and (inst.get("limited_until") or 0) > now
                  and u["five_hour"] < 1.0 and (u.get("seven_day") or 0.0) < 1.0):
                inst["limited_until"] = None
            wait = inst.pop("pending", None)
            if wait and hub_usage._same_window(wait["u0"], u):
                self._add_cost(inst, wait["tier"], u["five_hour"] - wait["u0"]["five_hour"])
            self.hub._save()

    def _sample_line(self, name: str, u: Mapping[str, Any]) -> None:
        """One `usage` line of the hub's record, when the reading names its window (under the hub's lock)."""
        if u.get("five_hour_resets") and u.get("five_hour") is not None:
            queued = sum(i["state"] not in hub_window.NOT_QUEUED for i in self.hub._data["queue"]["items"])
            self.hub.event("usage", usage={"account": name, "share": u["five_hour"],
                                           "window_end": u["five_hour_resets"], "queued": queued})

    def _sample_usage(self) -> None:
        """Every USAGE_SAMPLE, each account's usage goes on the record while its window runs, and once after it ended
        (ticket 205). `usage_sampled` is kept in the state, so a restarted hub keeps the pace. The page's figures are
        worked out from the record after that; nothing is decided by them."""
        now = self.hub.now()
        with self.hub._lock:
            last = self.hub._data.get("usage_sampled") or 0
            if now - last >= hub_usage.USAGE_SAMPLE:
                for name, inst in self.hub._data["installed"].items():
                    u = inst.get("usage")
                    if u and (u.get("five_hour_resets") or 0) > last:
                        self._sample_line(name, u)
                self.hub._data["usage_sampled"] = now
                self.hub._save()
            elif self.windows_at is not None and now - self.windows_at < hub_usage.USAGE_SAMPLE:
                return
        self.windows_at = now
        live = [(str(r.get("agent")), float(r.get("at") or now)) for r in self._reviewing()]
        with self.hub._lock:
            live += [(str(r.get("agent")), float(i.get("started") or now)) for i in self.hub._data["queue"]["items"]
                     if (r := self.procs.get(i["key"]))]
        self.hub.windows = hub_window.figures(hub_events.read(self.hub.home, since=now - hub_window.LOOK_BACK), live, now)

    @staticmethod
    def _add_cost(inst: dict[str, Any], tier: str, cost: float) -> None:
        """One more measured cost into the agent's running average for `tier` (under the hub's lock)."""
        c = inst.setdefault("costs", {}).get(tier) or {"avg": 0.0, "n": 0}
        n = c["n"] + 1
        inst["costs"][tier] = {"avg": round((c["avg"] * c["n"] + max(0.0, cost)) / n, 4), "n": n}

    def _learn(self, run: Run, model: str) -> None:
        """A finished worker's cost: the rise of its agent's 5-hour use from its first reading to its last, when
        both are in one window and no other worker of that agent overlapped it. With one reading only, the
        next reading of the agent (the probe that follows) closes it."""
        u0, u1 = run.get("u0"), run.get("u1")
        if (run.get("inst") or {}).get("kind") == "agy":  # no window share: what it learns is tokens per ticket
            used = hub_usage.agy_usage(hub_run._tail(run["log"], run.get("start") or 0)) if self.agy_usage else None
            if used:
                with self.hub._lock:
                    inst = self.hub._data["installed"].get(run["agent"])
                    if inst is not None:
                        t = inst.setdefault("tokens", {})
                        c = t.get("per_ticket") or {"avg": 0, "n": 0}
                        n = c["n"] + 1
                        t["per_ticket"] = {"avg": round((c["avg"] * c["n"] + used["tokens_in"] + used["tokens_out"]) / n),
                                           "n": n}
                        self.hub._save()
            return
        if (run.get("inst") or {}).get("kind") == "codex":  # no readings in its stream: its session file has them
            cost = hub_usage.codex_run_cost(run["inst"].get("dir"), hub_run._head(run["log"], run.get("start") or 0)) if run.get(
                "alone") else None
            if cost is not None:
                with self.hub._lock:
                    inst = self.hub._data["installed"].get(run["agent"])
                    if inst is not None:
                        self._add_cost(inst, hub_usage.CODEX_COST, cost)
                        self.hub._save()
            return
        if not run.get("alone") or u0 is None:
            return
        with self.hub._lock:
            inst = self.hub._data["installed"].get(run["agent"])
            if inst is None:
                return
            if u1 is u0:
                inst["pending"] = {"tier": hub_usage.size_of(inst, model), "u0": u0}
            elif hub_usage._same_window(u0, u1):  # pyright: ignore[reportArgumentType]  # u1 is set with u0 (_consume)
                self._add_cost(inst, hub_usage.size_of(inst, model), u1["five_hour"] - u0["five_hour"])  # pyright: ignore[reportOptionalSubscript]  # u1 is set with u0 (_consume)
            self.hub._save()

    def _watch(self) -> None:
        """Each running worker's new readings, and the brake: past BRAKE_5H its worker is told once to wrap up.
        The message reaches it only through its own hooks; without them it is never delivered."""
        now = self.hub.now()
        for run in list(self.procs.values()):
            self._consume(run)
        with self.hub._lock:
            usage = {n: e.get("usage") for n, e in self.hub._data["installed"].items()
                     if hub_agents.driver_for(e).has_usage_readings}
        for key, run in list(self.procs.items()):
            u = usage.get(run["agent"])
            if run.get("braked") or not u or (u.get("five_hour_resets") or 0) <= now or u["five_hour"] < hub_usage.BRAKE_5H:
                continue
            try:
                self.hub.send(key, hub_usage.BRAKE_JOB_TEXT if key.startswith("job:") else hub_usage.BRAKE_TEXT)
                run["braked"] = True
            except ValueError:
                pass  # its session has not reported yet: tried again next tick

    def _probe(self) -> None:
        """A one-line Haiku call for each Claude agent of the pool (or named by an item) that could take a queued
        item, runs nothing, and has no reading newer than USAGE_STALE; at most one per agent per USAGE_STALE.
        With nothing to start (paused, or nothing queued) each pool agent is probed every IDLE_USAGE instead, so
        the board shows its use; SB_HUB_IDLE_USAGE=0 turns that off. It is also how a signed-out agent is found
        signed in again."""
        now = self.hub.now()
        with self.hub._lock:
            q = self.hub._data["queue"]
            queued = [] if q["paused"] else [
                i for i in q["items"] if i["state"] == "queued" and (i.get("not_before") or 0) <= now
                and not self.hub._waits_start(i)]
            names = dict.fromkeys(n for i in queued for n in ([i["agent"]] if i.get("agent") else hub_usage.pool(q)))
            every = hub_usage.USAGE_STALE
            if not names:
                if not self.idle_usage:
                    return
                names, every = dict.fromkeys(hub_usage.pool(q)), hub_usage.IDLE_USAGE
            busy = {hub_usage.agent_of(i) for i in q["items"] if i["state"] == "running"}
            todo = []
            for n in names:
                inst = self.hub._data["installed"].get(n)
                if inst is None or n in busy:
                    continue
                drv = hub_agents.driver_for(inst)
                agy_quota = drv.kind == "agy" and self.agy_usage
                if (inst.get("limited_until") or 0) > now and not agy_quota:
                    continue
                expired = inst.get("login") == "expired"
                if not drv.has_usage_readings and not expired and not agy_quota:
                    continue
                u = inst.get("usage")
                fresh = u and now - u.get("at", 0) < every and not inst.get("pending")
                if fresh and not expired or now - (inst.get("probed") or 0) < every:
                    continue
                inst["probed"] = now
                todo.append((n, dict(inst)))
            if todo:
                self.hub._save()
        if not todo:
            return
        if not self.probe_async:
            self._probe_run(todo)
            return
        # off the tick: a slow probe never holds up starts, time limits or the brake (M6)
        th = threading.Thread(target=self._probe_run, args=(todo,), daemon=True)
        self.probing = [x for x in self.probing if x.is_alive()] + [th]
        th.start()

    def _agy_list(self) -> None:
        """Every AGY_LIST_EVERY, with an Antigravity account installed, `agy models` is read on a thread of its own and
        kept in the hub's home, a failed reading as an empty list with why. A restart keeps the pace."""
        if not self.agy_list_on or (self.agy_listing and self.agy_listing.is_alive()):
            return
        with self.hub._lock:
            if not any(e.get("kind") == "agy" for e in self.hub._data["installed"].values()):
                return
        now, f = self.hub.now(), self.hub.home / hub_usage.AGY_LIST
        try:
            if 0 <= now - json.loads(f.read_text(encoding="utf-8"))["at"] < hub_usage.AGY_LIST_EVERY:
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass  # never read, or not whole: read it now

        def read() -> None:
            names, why = hub_agents.AgyDriver().list_models(self.hub.home / "probe")
            hub_rebuild.write_json(f, {"at": now, "names": names, "why": why})
        self.agy_listing = threading.Thread(target=read, daemon=True)
        self.agy_listing.start()

    def _codex_usage(self) -> None:
        """Each installed Codex account's usage, read from its session files (codex_usage) at most once per
        USAGE_STALE, whatever the queue holds: no model call. For the board only: a Codex account is not paced.
        SB_HUB_CODEX_USAGE=0 turns it off."""
        if not self.codex_usage:
            return
        now = self.hub.now()
        with self.hub._lock:
            todo = [(n, e.get("dir")) for n, e in self.hub._data["installed"].items()
                    if e.get("kind") == "codex" and now - (e.get("probed") or 0) >= hub_usage.USAGE_STALE]
            for n, _ in todo:
                self.hub._data["installed"][n]["probed"] = now
        for n, home in todo:
            u = hub_usage.codex_usage(home)
            if u:
                self._usage(n, [(u, None)])

    def _agy_tokens(self, name: str, used: hub_usage.AgyUsage) -> None:
        """Add what an agy worker's run used ({tokens_in, tokens_out, cache_read, runs}, agy_usage) to its agent's
        `tokens`: today's totals (a new local day starts them at 0) and the last run's. For the board only: agy
        exposes no quota share, so it is not paced; its 429 parks it (stop_of). SB_HUB_AGY_USAGE=0 turns it off."""
        now = self.hub.now()
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None:
                return
            t = inst.setdefault("tokens", {})
            if t.get("day") != day:
                t.update({"day": day, "runs": 0, **dict.fromkeys(hub_usage.AGY_TOKENS, 0)})
            for k in hub_usage.AGY_TOKENS + ("runs",):
                t[k] = (t.get(k) or 0) + used[k]
            t["last"] = {k: used[k] for k in hub_usage.AGY_TOKENS}
            t["at"] = now
            self.hub._save()

    def _sandbox_checks(self) -> None:
        """Each installed account whose workers run in a sandbox (Codex's, agy's bwrap on Linux): it is tried every
        SANDBOX_CHECK; one that cannot start takes nothing and the owner is asked once, until it starts again or its
        entry turns the sandbox off. A signed-out Codex account is signed in again once its auth.json changed
        (`codex login` rewrote it)."""
        now = self.hub.now()
        with self.hub._lock:
            entries = {n: dict(e) for n, e in self.hub._data["installed"].items()}
        for n, e in entries.items():
            if e.get("kind") == "codex" and e.get("login") == "expired" and hub_usage._codex_auth_mtime(e) != e.get("login_seen"):
                self._signed_in(n)
            drv = hub_agents.driver_for(e)
            if not drv.sandboxed(e):
                if e.get("no_sandbox"):  # turned off, as the owner's note offered: it takes work again
                    with self.hub._lock:
                        if n in self.hub._data["installed"]:
                            self.hub._data["installed"][n]["no_sandbox"] = None
                            self.hub._save()
                    self.hub._remove("sandbox:" + n)
                continue
            if now - (e.get("sandbox_tried") or 0) < hub_usage.SANDBOX_CHECK:
                continue
            ok, why = self.sandbox_ok(e)
            with self.hub._lock:
                inst = self.hub._data["installed"].get(n)
                if inst is None:
                    continue
                inst["sandbox_tried"] = now
                was = inst.get("no_sandbox")
                inst["no_sandbox"] = None if ok else (why or "it did not start")
                self.hub._save()
            if ok and was:
                self.hub._remove("sandbox:" + n)
            elif not ok and not was:
                who = "Codex" if drv.kind == "codex" else drv.kind
                text = ("{}'s sandbox does not start for {}: {}. On Ubuntu 24.04 and later, allow bubblewrap user "
                        "namespaces with an AppArmor profile for /usr/bin/bwrap (reference/hub/queue.md), or set the "
                        "entry's sandbox to {}.").format(who, n, why or "it did not start", drv.sandbox_off)
                self.hub.report({"agent": "sandbox:" + n, "name": who + " sandbox on " + n, "role": "orchestrator",
                                 "state": "needs you", "note": text})
                hub_http.notify("sb hub: needs you", text)

    def _probe_run(self, todo: Sequence[tuple[str, dict[str, Any]]]) -> None:
        for n, inst in todo:
            try:
                drv = hub_agents.driver_for(inst)
                text = self.probe(inst, str(self.hub.home / "probe"))
                if drv.kind == "agy" and self.agy_usage:
                    q = hub_usage.agy_quota_reading(text, hub_usage.model_for(inst, "sonnet"))
                    got = [q] if q else []
                else:
                    got = hub_usage.readings(text) if drv.has_usage_readings else []
                if hub_usage.logged_out(hub_usage._said(text)):
                    self._signed_out(n)
                elif got or drv.probe_ok(text):
                    self._signed_in(n)
                self._usage(n, got)
            except Exception as e:  # a probe never takes the hub down
                if not self.stopped:
                    print("sb hub probe {}: {}: {}".format(n, type(e).__name__, e), file=sys.stderr, flush=True)

    def _signed_out(self, name: str) -> None:
        """Mark the agent signed out and, once per expiry, ask the owner to sign it in."""
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None or inst.get("login") == "expired":
                return
            inst["login"], inst["login_at"] = "expired", self.hub.now()
            if inst.get("kind") == "codex":  # signed in again once this changes
                inst["login_seen"] = hub_usage._codex_auth_mtime(inst)
            self.hub._save()
        text = hub_agents.driver_for(inst).sign_in_hint(name, inst)
        self.hub.report({"agent": "sign-in:" + name, "name": "Sign in to " + name, "role": "orchestrator",
                         "state": "needs you", "note": text})
        hub_http.notify("sb hub: needs you", text)

    def _signed_in(self, name: str) -> None:
        with self.hub._lock:
            inst = self.hub._data["installed"].get(name)
            if inst is None or inst.get("login") != "expired":
                return
            inst["login"] = None
            inst.pop("login_at", None)
            self.hub._remove("sign-in:" + name)
            self.hub._save()

    def _fixer_pick(self, run: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """The account a landing's merge fixer runs on (ticket 344), measured as the queue measures room: the ticket's
        own first when it can run one, else the freest of those that can, Claude's before others, the pool's before
        the rest installed (as a review's, _review_pick). None: none is free."""
        with self.hub._lock:
            installed = {k: dict(v) for k, v in (self.hub._data.get("installed") or {}).items()}
            q = self.hub._data["queue"]
            load = self._load([i for i in q["items"] if i["state"] == "running"])
            pool = hub_usage.pool(q)
        for rv in self._reviewing():  # a running review takes a worker's place on its agent
            load.setdefault(str(rv.get("agent") or ""), [0, 0.0])[0] += 1
        best: tuple[tuple[Any, ...], str, dict[str, Any]] | None = None
        for name, inst in installed.items():
            score = self._fit(name, inst, hub_git.MERGE_FIX_MODEL, load, self.hub.now())[0] if hub_run.can_fix(inst) else None
            if score is None:
                continue
            rank = (name == run.get("agent"), hub_agents.driver_for(inst).kind == "claude", name in pool, score)
            if best is None or rank > best[0]:
                best = (rank, name, inst)
        return (best[1], best[2]) if best else None

    def _agent_stopped(self, stop: Mapping[str, Any]) -> None:
        """The agent a worker stopped on waits: limited until the reset, or signed out until the owner signs in."""
        if stop.get("until") is not None:
            with self.hub._lock:
                inst = self.hub._data["installed"].get(stop["agent"])
                if inst is not None:
                    inst["limited_until"] = stop["until"]
                self.hub._save()
        if stop["kind"] == "auth":
            self._signed_out(stop["agent"])
        if stop["kind"] == "machine" and hub_relay.hold(  # an account signed out there takes only itself out
                stop["machine"], stop["why"], stop["agent"] if stop.get("signed_out") else None) == 2:  # once: the first may be a blip
            threading.Thread(target=hub_http.notify, daemon=True, args=("sb hub: needs you", "{}: {}".format(
                stop["machine"], stop["why"]))).start()

    @staticmethod
    def _failed_on(stop: Mapping[str, Any] | None) -> dict[str, str]:
        """{"failed_on": name} for a run its computer failed, else {}: its next try stays off that one when its project
        only prefers it (_first_there), also once the hub restarted and the computer's rest (hub_relay.hold) is forgotten.
        {} too when only its account is signed out there: another one may take it."""
        return {"failed_on": str(stop["machine"])} if stop and stop["kind"] == "machine" and not stop.get("signed_out") else {}

    # ---- starting the next tickets ----

    def _load(self, running: Iterable[Item]) -> dict[str, list[float]]:
        """agent -> [its running workers, the share of its 5-hour window they still need]: a worker's cost
        less the rise its agent's use has already shown since it started (only when it runs alone), never below 0."""
        load = {}
        for i in running:
            if i.get("runner") == hub_state.CHAT_RUNNER:  # a chat's ticket spends none of the pool's accounts
                continue
            name = hub_usage.agent_of(i)
            inst = self.hub._data["installed"].get(name) or {}
            run = self.procs.get(i["key"]) or {}
            u, u0 = inst.get("usage"), run.get("u0")
            # only a worker alone on its account owns the rise; overlapped ones still owe their whole cost
            rise = u["five_hour"] - u0["five_hour"] if run.get("alone") and u and u0 and hub_usage._same_window(u, u0) else 0.0
            l = load.setdefault(name, [0, 0.0])
            l[0] += 1
            l[1] += max(0.0, hub_usage._cost(inst, hub_usage.size_of(inst, i.get("model")))[0] - rise)
        for name in self.fixing.values():  # a merge fixer is a worker of its account
            l = load.setdefault(name, [0, 0.0])
            l[0] += 1
            l[1] += hub_usage._cost(self.hub._data["installed"].get(name) or {}, hub_git.MERGE_FIX_MODEL)[0]
        return load

    @staticmethod
    def _fit(name: str, inst: Mapping[str, Any] | None, tier: str, load: Mapping[str, Sequence[float]],
             now: float) -> tuple[tuple[float, ...] | None, float, str]:
        """(score, need, why) for one more item of `tier` on agent `name`: score is None when it does not fit,
        why then a plain reason (empty when the agent is only busy). Delegates pacing to `driver_for(inst).fit`."""
        if inst is None:
            return None, 0.0, hub_usage._Hard("{} is not an installed agent".format(name))
        if inst.get("login") == "expired":
            return None, 0.0, hub_usage._Hard("{} is signed out until you sign in to it".format(name))
        if inst.get("no_sandbox"):
            return None, 0.0, hub_usage._Hard("{} cannot start its sandbox: {}".format(name, inst["no_sandbox"]))
        if (inst.get("limited_until") or 0) > now:
            return None, 0.0, hub_usage._Hard("{} is at its usage limit until {}".format(
                name, hub_usage._hm(inst["limited_until"])))
        return hub_agents.driver_for(inst).fit(name, inst, tier, load, now)


# The modules below are used only once the hub runs, never while this file loads, and some of them use this one in
# turn. Loading them here, after everything above is defined, lets any hub module be imported first.
import hub_relay  # noqa: E402
import hub_agents  # noqa: E402
import hub_events  # noqa: E402
import hub_git  # noqa: E402
import hub_http  # noqa: E402
import hub_rebuild  # noqa: E402
import hub_run  # noqa: E402
import hub_state  # noqa: E402
import hub_usage  # noqa: E402
import hub_window  # noqa: E402
from hub_sup_base import Item, Run, Review  # noqa: E402
