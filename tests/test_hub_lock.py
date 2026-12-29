"""One hub runs the queue per home (flock on queue.lock), and the worker's git guard hook."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import HubCase, free_port, SCRIPT

ROOT = Path(__file__).resolve().parents[1] / "skills" / "sb"
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))
import guard_git  # noqa: E402
import sbhub  # noqa: E402
import test_hub_unity_stage as unity_stage  # noqa: E402
from sbhub import hub_events, hub_state  # noqa: E402


class QueueLockTest(HubCase):
    ts = False

    def test_first_hub_holds_the_lock(self):
        self.assertEqual(self.get("/api/state")["queue_lock"]["mine"], True)

    def test_a_second_serve_on_one_home_exits_non_zero_and_names_the_running_one(self):
        r = subprocess.run([sys.executable, SCRIPT, "serve", "--port", str(free_port())], capture_output=True,
                           text=True, env={**self.env, "SB_HUB_QUEUE": "1"}, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"pid {self.server.pid}", r.stderr)
        self.assertIn("already running", r.stderr)
        self.assertEqual(self.get("/api/state")["queue_lock"]["mine"], True)  # the first hub is untouched

    def test_the_lock_frees_when_its_holder_ends(self):
        home = tempfile.mkdtemp()
        f, who = sbhub.take_queue_lock(home)
        self.assertIsNone(who)
        g, who = sbhub.take_queue_lock(home)
        self.assertIsNone(g)
        self.assertIn("pid", who)
        f.close()
        g, who = sbhub.take_queue_lock(home)
        self.assertIsNone(who)
        g.close()


class LockHandedOnTest(HubCase):
    """A run the hub gave a lock to: the tools it starts ask for that lock by their own name and are let through."""
    ts = False
    HOLDER = "sb-hub landing game/m#1"

    def ask(self, verb, by, mine=None):
        return subprocess.run([sys.executable, SCRIPT, verb, "unity:game", "--by", by, "--port", str(self.port)],
                              capture_output=True, text=True,
                              env={**self.env, **({"SB_HUB_LOCK_BY": mine} if mine else {})}, timeout=30).returncode

    def test_a_tool_of_the_run_that_holds_the_lock_works_under_it_and_cannot_free_it(self):
        self.assertEqual(self.ask("lock", self.HOLDER), 0)
        self.assertEqual(self.ask("lock", "tools/play:7"), 1)
        self.assertEqual(self.ask("lock", "tools/play:7", mine="sb-hub landing game/m#2"), 1)
        self.assertEqual(self.ask("lock", "tools/play:7", mine=self.HOLDER), 0)
        self.assertEqual(self.ask("unlock", "tools/play:7", mine=self.HOLDER), 0)
        self.assertEqual(self.get("/api/state")["locks"]["unity:game"]["by"], self.HOLDER)
        self.assertEqual(self.ask("unlock", self.HOLDER), 0)

    def test_a_command_run_in_a_hold_is_handed_the_holders_name(self):
        r = subprocess.run([sys.executable, SCRIPT, "hold", "unity:game", "--by", "sb-hub play game/m", "--port",
                            str(self.port), "--", "sh", "-c", "echo $SB_HUB_LOCK_BY"],
                           capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "sb-hub play game/m"), r.stderr)


class DeadHolderTest(unittest.TestCase):
    def test_a_lock_held_by_a_dead_pid_is_taken_over(self):
        home = tempfile.mkdtemp()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        # the dead hub's file still locked by a process that inherited it (a worker it started), naming the dead pid
        heirloom = open(Path(home) / "queue.lock", "a+")
        import fcntl
        fcntl.flock(heirloom, fcntl.LOCK_EX)
        heirloom.truncate(0)
        heirloom.write(f"pid {dead.pid} since 2026-11-15 09:00:00\n")
        heirloom.flush()
        f, who = sbhub.take_queue_lock(home)
        self.assertIsNone(who)
        self.assertIn(f"pid {os.getpid()}", (Path(home) / "queue.lock").read_text())
        f.close()
        heirloom.close()

    def test_a_lock_held_by_a_live_pid_is_not(self):
        home = tempfile.mkdtemp()
        f, _ = sbhub.take_queue_lock(home)
        g, who = sbhub.take_queue_lock(home)
        self.assertIsNone(g)
        self.assertIn(f"pid {os.getpid()}", who)
        f.close()


class CloseOffDownTest(unittest.TestCase):
    def test_no_hub_answering_writes_the_phone_note_from_the_saved_state(self):
        home, out = tempfile.mkdtemp(), Path(tempfile.mkdtemp()) / "run"
        port = free_port()  # nothing listens on it
        # the saved state as a real hub writes it: a Hub on this home, one landed ticket, saved
        hub = sbhub.Hub(Path(home))
        with hub._lock:
            hub._data["queue"]["items"].append({"key": "m/x#7", "kind": "ticket", "state": "landed", "commit": "abcdef1234567",
                                                "checks": [{"cmd": "pnpm typecheck", "code": 0}], "note": "landed fine"})
            hub._save()
        r = subprocess.run([sys.executable, SCRIPT, "close-off-check", "--folder", str(out), "--date", "2026-11-30",
                            "--port", str(port)], capture_output=True, text=True, env={**os.environ, "SB_HUB_HOME": home})
        self.assertEqual(r.returncode, 3, r.stderr)
        note = (out / "morning-note.md").read_text()
        first = note.splitlines()[0]
        self.assertIn("hub was down", first)
        self.assertIn("serve", first)
        self.assertIn("m/x#7 abcdef123 checks pass", note)

    def test_a_hub_answering_writes_nothing(self):
        home = tempfile.mkdtemp()
        out = Path(tempfile.mkdtemp()) / "run"
        port = free_port()
        env = {**os.environ, "SB_HUB_HOME": home, "SB_HUB_QUEUE": "0"}
        p = subprocess.Popen([sys.executable, SCRIPT, "serve", "--port", str(port)], stdout=subprocess.PIPE, text=True, env=env)
        try:
            p.stdout.readline()
            r = subprocess.run([sys.executable, SCRIPT, "close-off-check", "--folder", str(out), "--date", "2026-11-30"],
                               capture_output=True, text=True, env=env)  # the port comes from the hub home
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse((out / "morning-note.md").exists())
        finally:
            p.terminate()
            p.wait(10)


class GuardTest(unittest.TestCase):
    def run_hook(self, command, cwd="/nonexistent-dir"):
        r = subprocess.run([sys.executable, str(ROOT / "hooks" / "guard_git.py")], capture_output=True, text=True,
                           input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}),
                           env={k: v for k, v in os.environ.items()  # a worker running this suite is not the hook's worker
                                if k not in ("SB_HUB_AGENT", "SB_HUB_PORT", "SB_HUB_PARENT")})
        self.assertEqual(r.returncode, 0)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout else None

    def test_refuses_git_stash_and_names_the_way_out(self):
        out = self.run_hook("pnpm test; git stash; pnpm test; git stash pop")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("git worktree add", out["permissionDecisionReason"])

    def test_allows_git_worktree_add(self):
        self.assertIsNone(self.run_hook("git worktree add --detach /tmp/clean HEAD"))
        self.assertIsNone(self.run_hook("git status && git log -3 && git diff"))

    def test_refuses_what_rewrites_the_main_checkout(self):
        for c in ("git checkout -- src/a.ts", "git checkout main", "git restore .", "git reset --hard HEAD~1",
                  "git switch other", "git rebase main", "git -C /repo stash apply", "FOO=1 git stash"):
            self.assertEqual(self.run_hook(c)["permissionDecision"], "deny", c)

    def test_allows_staged_restore_but_a_reset_of_any_kind_is_refused_in_main(self):
        self.assertEqual(self.run_hook("git reset --soft HEAD~1")["permissionDecision"], "deny")  # the ticket: any reset
        self.assertIsNone(self.run_hook("git restore --staged a.py"))

    def test_a_linked_worktree_may_check_out_but_never_stash(self):
        with tempfile.TemporaryDirectory() as d:
            main, tree = Path(d, "main"), Path(d, "tree")
            for c in (["init", "-q", str(main)],):
                subprocess.run(["git", *c], check=True)
            subprocess.run(["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                            "--allow-empty", "-m", "x"], check=True)
            subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "--detach", str(tree)], check=True)
            self.assertIsNone(self.run_hook("git checkout -- .", cwd=str(tree)))
            self.assertEqual(self.run_hook("git checkout -- .", cwd=str(main))["permissionDecision"], "deny")
            self.assertEqual(self.run_hook("git stash", cwd=str(tree))["permissionDecision"], "deny")


class WorkerGetsTheGuardTest(unittest.TestCase):
    def test_launch_passes_the_hook_and_the_rule(self):
        seen = {}
        real = subprocess.Popen
        subprocess.Popen = lambda cmd, **kw: seen.update(cmd=cmd) or type("P", (), {})()
        try:
            log = tempfile.mktemp()
            sbhub.launch({"kind": "claude"}, "do it", tempfile.gettempdir(), "sonnet", {}, log)
        finally:
            subprocess.Popen = real
        cmd = seen["cmd"]
        settings = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertIn("guard_git.py", settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        self.assertIn("git worktree add", open(log + ".brief", encoding="utf-8").read())  # the brief goes in on stdin


class HoldTest(HubCase):
    """`sbhub.py hold` (ticket 255): a map's review plays Unity one command at a time under the repo's Unity lock, the
    same hub lock tools/play and tools/compile take with `sbhub.py lock`; it waits for a busy lock naming the holder,
    holds it only while the command runs, and frees it however the command ends."""
    ts = False
    KEY, BY = "unity:sk4te", "sb-hub play sk4te/dots"

    def hold(self, *cmd, wait=30):
        return subprocess.run([sys.executable, SCRIPT, "hold", self.KEY, "--by", self.BY, "--wait", str(wait),
                               "--port", str(self.port), "--", *cmd], capture_output=True, text=True, env=self.env,
                              timeout=60)

    def holder(self):
        return (self.get("/api/state")["locks"].get(self.KEY) or {}).get("by")

    def test_the_command_runs_under_the_lock_and_frees_it_when_it_ends_however_it_ends(self):
        probe = ("import json, sys, urllib.request; s = json.load(urllib.request.urlopen("
                 "'http://127.0.0.1:{}/api/state')); print(s['locks']['{}']['by']); sys.exit(3)").format(self.port, self.KEY)
        r = self.hold(sys.executable, "-c", probe)
        self.assertEqual((r.returncode, r.stdout), (3, self.BY + "\n"))  # held while it ran; its exit code passed on
        self.assertIsNone(self.holder())  # freed though the command failed

    def test_a_busy_lock_is_waited_for_naming_its_holder_and_given_up_on_without_running(self):
        self.assertEqual(self.hub("lock", self.KEY, "--by", "tools/compile:77@chat").returncode, 0)  # as editor.sh takes it
        r = self.hold(sys.executable, "-c", "print('ran')", wait=1)
        self.assertEqual(r.returncode, 75)
        self.assertNotIn("ran", r.stdout)
        self.assertIn("waits for unity:sk4te, held by tools/compile:77@chat", r.stderr)
        self.assertIn("unity:sk4te is still held by tools/compile:77@chat after 1 s; nothing ran", r.stderr)
        self.assertEqual(self.holder(), "tools/compile:77@chat")  # never taken from it

    def test_it_takes_the_lock_once_the_holder_frees_it(self):
        self.assertEqual(self.hub("lock", self.KEY, "--by", "sb-hub landing sk4te/dots#9").returncode, 0)
        p = subprocess.Popen([sys.executable, SCRIPT, "hold", self.KEY, "--by", self.BY, "--port", str(self.port), "--",
                              sys.executable, "-c", "print('played')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=self.env)
        self.procs.append(p)
        self.assertIn("held by sb-hub landing sk4te/dots#9", p.stderr.readline())  # it waits, saying for whom
        self.assertEqual(self.hub("unlock", self.KEY, "--by", "sb-hub landing sk4te/dots#9").returncode, 0)
        out, _ = p.communicate(timeout=30)
        self.assertEqual((p.returncode, out), (0, "played\n"))
        self.assertIsNone(self.holder())


class HoldUnitTest(unittest.TestCase):
    """hub_run.hold with the hub's answers handed in."""

    def test_with_the_hub_down_the_command_runs_with_no_lock_as_the_tools_do(self):
        freed = []
        rc = sbhub.hub_run.hold(lambda k, b: None, lambda k, b: freed.append(k), "unity:x", "me", ["c"], run=lambda c: 0)
        self.assertEqual((rc, freed), (0, []))

    def test_a_command_that_raises_still_frees_the_lock(self):
        freed = []

        def boom(cmd):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            sbhub.hub_run.hold(lambda k, b: {"ok": True}, lambda k, b: freed.append((k, b)), "unity:x", "me", ["c"],
                               run=boom)
        self.assertEqual(freed, [("unity:x", "me")])

    def test_the_holder_is_said_once_per_change_while_it_waits(self):
        answers = iter([{"ok": False, "held_by": "a"}, {"ok": False, "held_by": "a"}, {"ok": False, "held_by": "b"},
                        {"ok": True}])
        said, ran = [], []
        rc = sbhub.hub_run.hold(lambda k, b: next(answers), lambda k, b: None, "unity:x", "me", ["c"], wait=100,
                                run=lambda c: ran.append(c) or 0, sleep=lambda s: None, clock=lambda: 0.0, say=said.append)
        self.assertEqual((rc, ran), (0, [["c"]]))
        self.assertEqual(said, ["sbhub hold: waits for unity:x, held by a", "sbhub hold: waits for unity:x, held by b"])

    def test_a_kept_lock_says_who_is_next_and_a_refused_next_turn_says_why_once(self):
        kept = {"ok": False, "held_by": "a", "next": {"by": "a", "minutes": 4}, "no_next": "it ran long"}
        answers, said = iter([kept, kept, {"ok": True}]), []
        sbhub.hub_run.hold(lambda k, b: next(answers), lambda k, b: None, "unity:x", "me", ["c"], wait=100,
                           run=lambda c: 0, sleep=lambda s: None, clock=lambda: 0.0, say=said.append)
        self.assertEqual(said, ["sbhub hold: no next turn on unity:x: it ran long; it waits like everyone else",
                                "sbhub hold: waits for unity:x, kept for a, who is next for up to 4 min"])


class NextTurnTest(unity_stage.SupCase):
    """A short job asks for a lock's next turn (ticket 417): a real Hub and Supervisor on the test clock, the ticket an
    item of the real queue that waits for another ticket's Unity stage."""
    HOLDER, TICKET = "sb-hub landing game/m#1", "sb-hub landing game/m#2"

    def setUp(self):
        super().setUp()
        self.hub._fresh_tickets = lambda *a: []  # a whole pass reads the tickets too
        self.hub.lock(self.lock, self.HOLDER)

    def ticket_waits(self, key="game/m#2"):
        self.add(key, state="recheck", note="could not land yet: " + self.kind.stage_wait("game/m#1"))
        with self.hub._lock:
            self.hub.timer_recheck(next(i for i in self.hub._data["queue"]["items"] if i["key"] == key), self.clock() + 1000)

    def woken(self, key="game/m#2"):
        return self.due(key) <= self.clock()

    def ask(self, by, minutes=3.0):
        return self.hub.lock(self.lock, by, next_turn=minutes)

    def free(self, by):
        self.hub.unlock(self.lock, by)

    def steps(self):
        return [(e["step"], e["ticket"]) for e in hub_events.read(self.hub.home) if e["step"].startswith("next turn")]

    def test_the_asker_takes_the_freed_lock_first_and_then_the_ticket(self):
        self.ticket_waits()
        self.assertEqual(self.ask("tools/play:7@a"), {"ok": False, "held_by": self.HOLDER})
        self.hub.queue_kick.clear()
        self.free(self.HOLDER)
        self.assertFalse(self.woken())  # no ticket is woken until that turn is over
        self.assertFalse(self.hub.queue_kick.is_set())
        kept = {"ok": False, "held_by": "tools/play:7@a", "next": {"by": "tools/play:7@a", "minutes": 3.0}}
        self.assertEqual(self.hub.lock(self.lock, self.TICKET), kept)  # everyone else is told who is next
        self.assertEqual(self.hub.lock(self.lock, "chat"), kept)
        self.assertEqual(self.hub.state()["lock_next"], {self.lock: [{"by": "tools/play:7@a", "minutes": 3.0}]})
        self.assertTrue(self.ask("tools/play:7@a")["ok"])
        self.assertEqual(self.locks()[self.lock]["next"], 3.0)
        self.assertFalse(self.woken())
        self.free("tools/play:7@a")
        self.assertTrue(self.woken())
        self.assertTrue(self.hub.queue_kick.is_set())
        self.assertTrue(self.hub.lock(self.lock, self.TICKET)["ok"])

    def test_an_asker_that_stops_trying_loses_its_place_after_15_seconds_and_the_ticket_gets_the_lock(self):
        self.ticket_waits()
        self.ask("dead")
        self.free(self.HOLDER)
        self.clock.t += 14
        self.sup.tick()
        self.assertFalse(self.hub.lock(self.lock, self.TICKET)["ok"])
        self.assertFalse(self.woken())
        self.clock.t += 1
        self.hub.next_turns()  # what every pass of the supervisor runs
        self.assertTrue(self.woken())
        self.assertTrue(self.hub.lock(self.lock, self.TICKET)["ok"])
        self.assertEqual(self.steps(), [("next turn lost", "dead")])

    def test_the_supervisors_pass_drops_a_dead_asker(self):
        self.ask("dead")
        self.clock.t += 15
        self.sup.tick()
        self.assertEqual(self.hub.lock_next[self.lock], [])

    def test_two_askers_and_a_waiting_ticket_go_asker_ticket_asker(self):
        self.ticket_waits()
        self.ask("one")
        self.ask("two")
        self.free(self.HOLDER)
        self.assertEqual(self.ask("two")["held_by"], "one")  # in the order they came
        self.assertTrue(self.ask("one")["ok"])
        self.assertEqual([t["by"] for t in self.hub.state()["lock_next"][self.lock]], ["game/m#2", "two"])
        self.free("one")
        self.assertTrue(self.woken())
        self.assertEqual(self.ask("two"), {"ok": False, "held_by": "game/m#2", "next": {"by": "game/m#2"}})
        self.assertFalse(self.hub.lock(self.lock, "chat")["ok"])
        self.assertTrue(self.hub.lock(self.lock, self.TICKET)["ok"])
        self.ask("two")
        self.free(self.TICKET)
        self.assertFalse(self.hub.lock(self.lock, "sb-hub landing game/m#3")["ok"])
        self.assertTrue(self.ask("two")["ok"])

    def test_with_no_ticket_waiting_next_turns_follow_each_other(self):
        self.ask("one")
        self.ask("two")
        self.free(self.HOLDER)
        self.assertTrue(self.ask("one")["ok"])
        self.free("one")
        self.assertTrue(self.ask("two")["ok"])

    def test_a_woken_ticket_that_never_comes_keeps_the_lock_from_the_asker_for_two_minutes_at_most(self):
        self.ticket_waits()
        self.ask("one")
        self.free(self.HOLDER)
        self.ask("one")
        self.free("one")
        for _ in range(12):
            self.assertFalse(self.ask("two")["ok"])
            self.clock.t += 10
        self.assertTrue(self.ask("two")["ok"])

    def test_a_holder_past_its_time_keeps_the_lock_is_named_and_gets_no_other_next_turn_that_day(self):
        self.free(self.HOLDER)
        self.assertTrue(self.ask("tools/play:7@a", 1)["ok"])
        self.clock.t += 60
        self.hub.next_turns()
        self.assertNotIn("over", self.locks()[self.lock])
        self.clock.t += 1
        self.assertTrue(self.ask("tools/play:7@a", 5)["ok"])  # asking again under the lock starts no new time
        self.hub.next_turns()
        self.assertEqual({k: self.locks()[self.lock][k] for k in ("by", "next", "over")},
                         {"by": "tools/play:7@a", "next": 1, "over": True})
        self.assertEqual(self.steps(), [("next turn over time", "tools/play:7@a")])
        self.free("tools/play:7@a")
        self.hub.lock(self.lock, self.HOLDER)
        again = self.ask("tools/play:8@a")  # its next process is the same asker
        self.assertIn("no other today", again["no_next"])
        self.assertNotIn("lock_next", self.hub.state())
        self.assertNotIn("lock_late", self.hub.state())
        self.clock.t += 86400
        self.assertNotIn("no_next", self.ask("tools/play:8@a"))

    def test_more_than_five_minutes_or_none_is_refused_with_the_limit(self):
        for minutes in (5.1, 0, -1, True, "3", float("nan")):
            with self.assertRaisesRegex(ValueError, "at most 5 minutes"):
                hub_state.next_minutes(minutes)
        self.assertEqual(hub_state.next_minutes(5), 5)


class HoldNextTest(HubCase):
    """`sbhub.py hold --next` through a served hub."""
    ts = False

    def hold(self, *args):
        return [sys.executable, SCRIPT, "hold", "unity:game", "--port", str(self.port), *args]

    def test_more_than_five_minutes_runs_nothing_and_says_the_limit(self):
        r = subprocess.run(self.hold("--by", "a", "--next", "6", "--", "echo", "ran"), capture_output=True, text=True,
                           env=self.env, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertIn("at most 5 minutes, not 6", r.stderr)

    def test_the_asker_runs_before_one_that_waited_longer_without_asking(self):
        self.assertEqual(self.hub("lock", "unity:game", "--by", "chat").returncode, 0)
        go = Path(tempfile.mkdtemp()) / "go"  # it plays until the other has tried: on a loaded machine it could be done
        p = subprocess.Popen(self.hold("--by", "quick", "--next", "2", "--", "sh", "-c",
                                       'while [ ! -e "$0" ]; do sleep 0.1; done; echo played', str(go)),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(p)
        self.assertIn("held by chat", p.stderr.readline())
        self.assertEqual(self.get("/api/state")["lock_next"], {"unity:game": [{"by": "quick", "minutes": 2.0}]})
        self.assertEqual(self.hub("unlock", "unity:game", "--by", "chat").returncode, 0)
        r = self.hub("lock", "unity:game", "--by", "other")
        go.touch()
        self.assertEqual(r.returncode, 1)
        self.assertIn("quick", r.stderr)
        out, _ = p.communicate(timeout=30)
        self.assertEqual((p.returncode, out), (0, "played\n"))


if __name__ == "__main__":
    unittest.main()
