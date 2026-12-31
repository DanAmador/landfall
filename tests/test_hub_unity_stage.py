"""A Unity project's tickets end in a Unity stage: the worker codes in its own worktree and may not drive the Editor;
once its work lands in the main folder, an integrator runs there holding the repo's Unity lock, compiles and plays it,
fixes what is broken, and only then is the ticket judged. One ticket at a time: the others wait for the Editor with
no try spent. Same harness as test_hub_worktrees (tests/fake_worker.py is the worker and the integrator)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_hub_runner import TEMPLATES, RunnerCase, git, go
from test_hub_worktrees import FAKE_COMPILE, SK4TE_CHECKS
import hub_agents
import hub_base
import hub_git
import hub_http
import hub_kinds
import hub_run
import hub_sup_landing
import hub_sup_mending
import hub_undo
import hub_unity
import sbhub
import sbqueue
from sbhub import Hub, Supervisor


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


class UnityStageTest(RunnerCase):
    MAPS = (("repo/one", "game", ("A", "one/"), ("B", "two/")),)

    def setUp(self):
        super().setUp()
        self.repo = self.repos["repo/one"]
        git(self.repo, "config", "sb.parallel", "2")
        self.sb("mapset", "repo/one", "checks=")  # the repo's .sb/checks decides, as in sk4te
        (self.repo / ".sb").mkdir(exist_ok=True)
        (self.repo / ".sb" / "checks").write_text(SK4TE_CHECKS)
        (self.repo / ".sb" / "checks-compile.py").write_text(FAKE_COMPILE)
        (self.repo / "ProjectSettings").mkdir()
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        (self.repo / "Player.prefab").write_text("prefab\n")
        git(self.repo, "add", ".sb", "ProjectSettings", "Player.prefab")
        git(self.repo, "commit", "-q", "-m", "a unity project")
        self.log, self.calls = self.root / "compile.jsonl", self.root / "integrate.jsonl"
        env = mock.patch.dict(os.environ, FAKE_COMPILE_LOG=str(self.log), FAKE_INTEGRATE_CALLS=str(self.calls),
                              FAKE_COMPILE_STATE=str(self.root / "hub" / "state.json"))
        env.start()  # every FAKE_ variable as it was once the test ends
        self.addCleanup(env.stop)
        for k in ("FAKE_INTEGRATE", "FAKE_INTEGRATE_DIRTY", "FAKE_INTEGRATE_SLEEP", "FAKE_COMPILE"):
            os.environ.pop(k, None)
        patcher = mock.patch.multiple(sbhub, LAND_LOCK_POLL=0.05, LAND_LOCK_WAIT=30, UNITY_POLL=0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.lock = "unity:" + self.repo.name

    def stages(self):
        return [json.loads(l) for l in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def compiles(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def workers(self):
        return [l for l in self.launched if not l["brief"].startswith("# Bring ")]

    def test_the_integrator_leaves_its_cost_on_its_line(self):
        log = self.root / "session.jsonl"
        log.write_text(json.dumps({"type": "result", "model_usage_since_last_result": {"claude-sonnet": {
            "inputTokens": 10, "outputTokens": 5, "costUSD": 0.25}}}) + "\n")
        with mock.patch.dict(os.environ, FAKE_LOG_FILE=str(log)):
            self.only(1)
            self.until(lambda: self.state_of("repo/one#1") == "done")
        import hub_events  # beside sbhub, on the path the import above set
        got = hub_events.read(self.hub.home, "repo/one#1")
        costs = {e["step"]: e.get("cost_usd") for e in got}
        self.assertEqual(costs.get("integrator ended"), 0.25, got)
        sessions = self.items()["repo/one#1"]["sessions"]
        self.assertIn(("integrator", 0.25), [(s["kind"], s["cost_usd"]) for s in sessions])

    def test_the_worker_is_fenced_off_unity_and_the_integrator_plays_it_on_main_holding_the_lock(self):
        os.environ["FAKE_INTEGRATE_DIRTY"] = "one/done.txt"  # Unity writes a file the landing brought
        before = git(self.repo, "rev-parse", "HEAD")
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == "done")
        [worker] = self.workers()
        self.assertIn("## Unity is the last stage, not yours", worker["brief"])
        self.assertIn('"SB_HUB_UNITY": "off"', Path(worker["log"]).read_text())
        self.assertIn("/worktrees/", Path(worker["log"]).read_text())  # it worked in its own worktree
        [stage] = self.stages()
        self.assertEqual(os.path.realpath(stage["cwd"]), os.path.realpath(self.repo))  # the main folder
        self.assertEqual(stage["unity"], "integrator")
        self.assertEqual(stage["locks"][self.lock]["by"], "sb-hub landing repo/one#1")  # it held the Editor
        self.assertEqual(stage["lock_by"], "sb-hub landing repo/one#1")  # and its tools are told so
        [ran] = self.compiles()
        self.assertGreaterEqual(ran["at"], stage["end"])  # the compile ran after the integrator, with its fix in
        self.assertEqual(ran["head"], git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(git(self.repo, "log", "--format=%s", before + "..HEAD").splitlines(),
                         ["fix(integrate): it builds", "feat: work"])
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")  # Unity's write to the stage's file restored
        folder = Path(self.items()["repo/one#1"]["run"])
        self.assertIn("written by Unity during Play", (folder / "1-unity-leftovers.patch").read_text())
        self.assertNotIn("integrate", self.items()["repo/one#1"])
        self.assertNotIn(1, self.open_tickets())


    def test_work_the_editor_never_reads_lands_with_no_stage_and_no_live_compile(self):
        with mock.patch.object(hub_unity, "EDITOR_READS", ("Assets/", "Packages/", "ProjectSettings/")):
            self.only(1)  # it changes one/done.txt
            self.until(lambda: self.state_of("repo/one#1") == "done")
            self.assertEqual((self.stages(), self.compiles()), ([], []))
            self.assertTrue((self.repo / "one" / "done.txt").exists())
            self.assertEqual(self.hub.state()["locks"], {})
            self.sb("set", "repo/one", "002", "done_when=1. Command: the test works.\\n2. In Play: it opens.", "--no-sync")
            self.only(2)  # an In Play line needs the Editor whatever it changes
            self.until(lambda: self.state_of("repo/one#2") == "done")
            self.assertEqual(len(self.stages()), 1)


class NeedsUnityTest(unittest.TestCase):
    def test_the_review_asks_for_a_unity_pass_only_on_a_line_of_its_own(self):
        for text in ("- a: not met\n\nNeeds: unity-pass\nVerdict: partly\n", "**Needs:** unity-pass", "needs unity-pass",
                     "  NEEDS: Unity-Pass  ", "> Needs: unity-pass."):
            self.assertTrue(sbqueue.review_needs_unity(text), text)
        for text in ("", None, "Verdict: partly", "- it needs a unity-pass later: not met",
                     "Needs: unity-pass and a fix", "Needs: a worker"):
            self.assertFalse(sbqueue.review_needs_unity(text), text)


class GuardTest(unittest.TestCase):
    def test_a_unity_worker_may_not_run_the_unity_cli_and_others_may(self):
        sys.path.insert(0, str(Path(sbhub.__file__).resolve().parents[1] / "hooks"))
        import guard_git
        off = {"SB_HUB_UNITY": "off"}
        for line in ("unity command recompile", "~/.unity/bin/unity status --json", "cd x && unity command eval 'a'",
                     "/Applications/Unity/Hub/Editor/6000.5.5f1/Unity.app/Contents/MacOS/Unity -batchmode"):
            self.assertIn("Unity is the ticket's last stage", guard_git.refusal(line, ".", main=lambda d: False, env=off))
        self.assertIsNone(guard_git.refusal("grep -rn unity Assets", ".", main=lambda d: False, env=off))
        for env in ({}, {"SB_HUB_UNITY": "integrator"}):
            self.assertIsNone(guard_git.refusal("unity command recompile", ".", main=lambda d: False, env=env))


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class SupCase(unittest.TestCase):
    """A real Hub and Supervisor in a temp folder, no map, no git: a Unity project's folder (ProjectSettings only) for
    the kind's decisions to run on. sbmap and the owner's phone are recorded, not reached."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "game"
        (self.repo / "ProjectSettings").mkdir(parents=True)
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        self.clock = Clock(1_765_000_000.0)
        self.hub = Hub(self.root / "hub", now=self.clock)
        self.addCleanup(self.hub.inbox.close)
        self.hub._fresh_tickets = lambda: []  # no vault: the queue's own items are all there is
        self.sup = Supervisor(self.hub, port=4321)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)
        self.kind = self.sup.kinds.get(sbhub.UnityKind)
        self.told, self.released, self.sbmapped = [], [], []
        for target, name, fake in ((hub_http, "notify", lambda title, text: self.told.append(text)),
                                   (self.sup, "_release", self.released.append),
                                   (self.sup.runner, "release", self.released.append),
                                   (self.sup.runner, "sbmap", lambda *a: self.sbmapped.append(a) or (0, "", ""))):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.lock = hub_unity.unity_lock(self.repo)

    def add(self, key="game/m#1", **kw):
        item = {"key": key, "kind": "ticket", "repo": str(self.repo), "state": "running", "map": key.split("#")[0],
                "model": "sonnet", **kw}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item)
        return dict(item)

    def item(self, key="game/m#1"):
        with self.hub._lock:
            return dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == key))

    def due(self, key="game/m#1"):
        """When its recheck is due: the hub keeps the time in its timers table, not on the item."""
        return self.hub.inbox.timer_due("recheck", key)

    def locks(self):
        with self.hub._lock:
            return dict(self.hub._data["locks"])

    def told_now(self, n):
        """The owner's messages once `n` have arrived (notify runs on a thread of its own)."""
        for _ in range(100):
            if len(self.told) >= n:
                break
            time.sleep(0.01)
        return list(self.told)


class StageResultTest(SupCase):
    """UnityKind.stage_result: what a Unity stage's end makes of its ticket, from the integrator's VERDICT line, with
    the real TicketRun answering. Git is stood in for: the back-out itself is StageGitTest's."""

    def setUp(self):
        super().setUp()
        self.folder = self.root / "run"
        self.folder.mkdir()
        self.undone, self.held, self.dropped, self.after_ran = [], [], [], []
        self.undo_err, self.backed, self.flood, self.after = None, False, "", None
        self.head = "c" * 40  # HEAD once the integrator's fix is in
        for target, name, fake in (
                (hub_undo, "tidy_stage", lambda *a: []),
                (hub_undo, "stage_commits", lambda repo, sha, key: ["f" * 40]),
                (hub_undo, "undo_landing", lambda landing, why: self.undone.append((landing, why)) or self.undo_err),
                (hub_undo, "main_backed_out", lambda landing: self.backed),
                (hub_undo, "dropped_of", lambda repo, revert: ""),
                (hub_undo, "hold_undo", lambda hub, landing, err: self.held.append(err)),
                (hub_git, "_git", lambda repo, *a, **k: self.head if a[:1] == ("rev-parse",) else ""),
                (hub_git, "drop_tree", lambda *a: self.dropped.append(a)),
                (hub_unity, "flood_reload", lambda repo, now, run=None: self.flood),
                (self.sup.runner, "after_landing",
                 lambda landing, lines, checks, trust=True, **kw: self.after_ran.append((landing, lines)) or self.after)):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def judge(self, verdict, over=False, only=False, done_when="1. Command: it builds"):
        if verdict:
            (self.folder / "1-integrate.md").write_text("## What I played\n\nIt runs.\n\nVERDICT: {}\n".format(verdict))
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": "a" * 40, "sha": "b" * 40,
                 "tree": str(self.root / "tree"), "branch": "sb/m-1", "folder": str(self.folder), "dirty": [],
                 **({"only": True} if only else {})}
        self.assertTrue(self.hub.lock(self.lock, hub_git._landing_by(stage), landing=stage)["ok"])
        item = self.add(integrate=stage)
        run = {"t": {"num": 1, "map": "game/m", "title": "A", "repo": str(self.repo), "done_when": done_when,
                     "checks": ["after-landing: python3 .sb/checks-compile.py"]},
               "agent": "claude", "log": str(self.folder / "1.log"), "folder": str(self.folder)}
        return self.kind.stage_result(self.sup.runner, item, run, over)

    def test_works_runs_the_after_landing_checks_with_the_fixes_in_and_lands_played(self):
        res = self.judge("works")
        self.assertEqual(res["state"], "landed")
        [(landing, lines)] = self.after_ran
        self.assertEqual(lines, ["python3 .sb/checks-compile.py"])
        self.assertEqual(landing["own"], ["f" * 40])  # the integrator's fix is the stage's own commit
        self.assertEqual(res["played"]["sha"], self.head)  # played on the commit with the integrator's fix in
        self.assertEqual(res["played"]["by"], "integrator")
        self.assertEqual(self.undone, [])
        self.assertEqual(len(self.dropped), 1)  # its worktree goes

    def test_broken_backs_the_whole_stage_out_frees_the_editor_and_the_worker_tries_again_on_opus_stages(self):
        self.assertEqual(hub_unity.integrate_model({"fails": []}), hub_unity.INTEGRATE_MODEL)  # a first stage: Sonnet
        res = self.judge("broken")
        self.assertEqual(res["state"], "retry")
        [(landing, why)] = self.undone
        self.assertEqual((landing["before"], landing["sha"], landing["own"]), ("a" * 40, "b" * 40, ["f" * 40]))
        self.assertEqual(why, "the integrator could not make it work in Unity")
        self.assertIn("1-integrate.md", res["retry"]["reason"])  # the retry is told to read the integrator's report
        self.assertEqual(self.after_ran, [])  # nothing compiled a stage the integrator called broken
        self.assertEqual(self.locks(), {})
        self.assertEqual(hub_unity.integrate_model({"fails": res["retry"]["fails"]}), hub_unity.INTEGRATE_RETRY_MODEL)
        self.assertEqual(res["retry"]["model"], "sonnet")  # the worker's own tier stays

    def test_a_settled_conflict_that_fails_in_its_stage_or_its_checks_is_the_owners_with_no_worker_again(self):
        # ticket 344: the landed commit is the merge the hub wrote; its message is read back as the hub writes it
        msg = hub_git.landing_merge_msg("sb/m-1", "game/m/001", ["a.cs"], self.folder / "1-merge-main.md")
        log = "{} {}\x1f{}".format("d" * 40, "e" * 40, msg)
        git = hub_git._git
        for verdict, after, says in (("broken", None, "could not make it work in Unity"),
                                     ("works", (False, "after landing, it does not compile"), "does not compile")):
            self.after = after
            with self.subTest(verdict), mock.patch.object(
                    hub_git, "_git", lambda repo, *a, **k: log if a[0] == "log" else git(repo, *a, **k)):
                res = self.judge(verdict)
            self.assertEqual(res["state"], "failed")
            for said in (says, "a.cs", "1-merge-main.md", "sb/m-1"):
                self.assertIn(said, res["note"])
            self.hub.unlock(self.lock, "sb-hub landing game/m#1")

    def test_an_integrator_past_its_limit_is_broken_whatever_it_wrote(self):
        res = self.judge("works", over=True)
        self.assertEqual(res["state"], "retry")
        self.assertEqual(self.undone[0][1], "the integrator ran past 40 minutes")  # its own limit, not a worker's

    def test_no_unity_backs_out_with_no_try_spent_and_lands_again(self):
        res = self.judge("no unity")
        self.assertEqual(res["state"], "recheck")
        self.assertEqual(res["note"], hub_unity.NO_UNITY + "; backed out, it lands again")
        self.assertEqual(len(self.undone), 1)
        self.assertEqual(self.locks(), {})

    def test_a_flooded_editor_keeps_its_landing_and_runs_its_stage_again(self):
        # 2026-12-08: a check left hooked into EditorApplication.update threw four times a frame for nine hours
        self.flood = "Unity's Editor.log repeats one exception; its scripts were reloaded"
        res = self.judge("no unity")
        self.assertEqual(res["state"], "integrate")
        self.assertEqual(res["integrate"]["sha"], "b" * 40)
        self.assertEqual(self.undone, [])  # nothing backed out
        self.assertIn(self.lock, self.locks())  # the stage keeps the Editor

    def test_no_unity_whose_put_back_failed_gives_the_lock_back_once_main_is_backed_out(self):
        # 2026-11-22, sk4te/build-mode#1390: the revert landed, putting the work back on its branch failed
        self.undo_err, self.backed = "git cherry-pick of its commits onto the revert failed: CONFLICT", True
        res = self.judge("no unity")
        self.assertEqual(res["state"], "failed")
        self.assertIn(hub_unity.NO_UNITY, res["note"])
        self.assertIn("The {} lock was given back".format(self.lock), res["note"])
        self.assertNotIn(hub_git.UNDO_FAILED, res["note"])
        self.assertEqual(self.locks(), {})
        self.assertEqual(self.held, [])

    def test_a_revert_that_failed_holds_its_map_for_the_owner(self):
        # ticket 192: hold_undo frees the lock and holds the map (test_hub_undo has the whole story)
        self.undo_err = "git merge --ff-only of the revert failed: boom"
        res = self.judge("no unity")
        self.assertEqual(res["state"], "failed")
        self.assertIn(hub_git.UNDO_FAILED, res["note"])
        self.assertEqual(self.held, [self.undo_err])

    def test_a_unity_pass_that_works_lands_and_one_that_cannot_fix_it_goes_back_to_the_owner(self):
        self.assertEqual(self.judge("works", only=True)["state"], "landed")
        self.hub.unlock(self.lock, "sb-hub landing game/m#1")
        with self.hub._lock:
            self.hub._data["queue"]["items"].clear()
        res = self.judge("broken", only=True)
        self.assertEqual(res["state"], "failed")  # no worker: the owner's again
        self.assertTrue(res["note"].startswith("the Unity pass: the integrator could not make it work"), res["note"])
        self.assertEqual(len(self.undone), 1)
        self.assertEqual(self.locks(), {})

    def test_no_verdict_with_an_in_play_line_lands_compiled_and_waits_for_a_player(self):
        res = self.judge(None, done_when="1. In Play: the player jumps 2m")
        self.assertEqual(res["state"], "landed")
        self.assertEqual(res["unplayed"], "the integrator ended with no verdict")
        self.assertNotIn("played", res)


class WaitForEditorTest(SupCase):
    """What waits for the one Editor: a landing asks before its checks, the next one is woken when it frees, and a
    review's limit leaves the waiting out."""
    PLAY = "sb-hub play game/m"

    def waiting(self, key, **kw):
        self.add(key, **{"state": "recheck", "note": "could not land yet: " + self.kind.stage_wait("game/m#1"), **kw})
        with self.hub._lock:
            item = next(i for i in self.hub._data["queue"]["items"] if i["key"] == key)
            self.hub.timer_recheck(item, self.clock() + 100)

    def held_up(self, num):
        return self.sup.runner.held_up({"map": "game/m", "num": num, "repo": str(self.repo)}, ["a.cs"])

    def test_another_tickets_stage_holds_a_landing_up_and_its_own_or_none_does_not(self):
        self.add("game/m#1", integrate={"key": "game/m#1"})
        self.assertEqual(self.held_up(2), "")
        self.hub.lock(self.lock, "sb-hub landing game/m#1")
        self.assertEqual(self.held_up(2), "waits for Unity: game/m#1 is in its Unity stage")
        self.assertEqual(self.held_up(1), "")
        self.hub.unlock(self.lock, "sb-hub landing game/m#1")
        self.hub.lock(self.lock, "chat-unity")  # a chat's hold is short: the landing waits for it, as before
        self.assertEqual(self.held_up(2), "")

    def test_a_freed_editor_wakes_the_first_ticket_that_waits_for_it_and_no_other(self):
        self.waiting("game/m#5", note="the main folder has unsaved changes to a.cs")
        self.waiting("game/m#6", repo=str(self.root))  # another repo's
        self.waiting("game/m#2")
        self.waiting("game/m#3")
        self.hub.lock(self.lock, "sb-hub landing game/m#1")
        self.hub.queue_kick.clear()
        self.hub.unlock(self.lock, "someone else")  # frees nothing
        self.assertFalse(self.hub.queue_kick.is_set())
        self.hub.unlock(self.lock, "sb-hub landing game/m#1")
        self.assertTrue(self.hub.queue_kick.is_set())
        now = self.clock()
        self.assertEqual([self.due("game/m#%d" % n) - now for n in (5, 6, 2, 3)], [100, 100, 0, 100])

    def test_a_reviews_limit_leaves_out_its_wait_for_the_editor_up_to_a_cap(self):
        rv = {"at": self.clock(), "limit": 900, "unity": {"lock": self.lock, "by": self.PLAY}}
        self.hub.lock(self.lock, "sb-hub landing game/m#1")
        for _ in range(301):  # 600 s of tries, 2 s apart
            self.hub.lock(self.lock, self.PLAY)
            self.clock.t += 2
        self.hub.unlock(self.lock, "sb-hub landing game/m#1")
        self.hub.lock(self.lock, self.PLAY)
        self.assertEqual(self.hub.lock_waited[self.PLAY], 602)
        self.clock.t = rv["at"] + 602 + 900
        self.assertFalse(self.sup._review_over(rv))
        self.clock.t += 1
        self.assertTrue(self.sup._review_over(rv))
        self.assertTrue(self.sup._review_over({**rv, "unity": None, "at": self.clock() - 901}))
        self.hub.lock_waited[self.PLAY] = 10 * hub_base.REVIEW_WAIT_MAX
        self.clock.t = rv["at"] + hub_base.REVIEW_WAIT_MAX + 901
        self.assertTrue(self.sup._review_over(rv))

    def test_two_tries_far_apart_are_not_one_wait(self):
        self.hub.lock(self.lock, "chat-unity")
        self.hub.lock(self.lock, self.PLAY)
        self.clock.t += 300  # it read code meanwhile
        self.hub.lock(self.lock, self.PLAY)
        self.assertEqual(self.hub.lock_waited, {})


class LateReviewTest(SupCase):
    """A review stopped at its limit: a ticket whose file it finished is judged, any other is reviewed again."""

    def end(self, text):
        item = self.add()
        path = self.root / "1-review.md"
        path.write_text(text)
        t = {"map": "game/m", "num": 1, "repo": str(self.repo), "done_when": "1. Command: it works"}
        with mock.patch.object(self.sup.runner, "resolve", return_value={"state": "done"}) as resolve:
            res = self.sup.runner.review_end(item, {"t": t, "folder": str(self.root), "log": str(self.root / "1.log")},
                                             "d" * 40, "", [], {"files": {item["key"]: str(path)}, "limit": 900}, over=True)
        return res, resolve.called

    def test_a_finished_file_is_judged(self):
        res, resolved = self.end("- it works: met\n\nVerdict: finished\n")
        self.assertEqual((res["state"], resolved), ("done", True))

    def test_a_file_with_no_verdict_yet_is_reviewed_again(self):
        res, resolved = self.end("- it works: met\n")
        self.assertEqual((res["state"], resolved), ("recheck", False))
        self.assertIn("it ran past 15 minutes", res["note"])


class AppliedTest(SupCase):
    """UnityKind.applied: a result that waits for the Editor or lost it goes back on the queue with no try spent."""

    def setUp(self):
        super().setUp()
        self.asked = []
        p = mock.patch.object(self.kind, "ask", lambda sup, repo: self.asked.append(repo))
        p.start()
        self.addCleanup(p.stop)

    def result(self, item, state, note):
        return hub_run.TicketRun.result(item, state, note, None, "d" * 40)

    def down(self):
        with self.hub._lock:
            self.hub._data["queue"]["unity_down"] = {str(self.repo): {"since": self.clock(), "at": self.clock(),
                                                                      "why": "no answer"}}

    def test_a_ticket_that_waits_for_another_tickets_stage_is_rechecked_with_no_try(self):
        item = self.add()
        res = self.result(item, "recheck", "could not land yet: " + self.kind.stage_wait("game/m#2"))
        self.assertTrue(self.kind.applied(self.sup, item, res, str(self.repo)))
        got = self.item()
        self.assertEqual(got["state"], "recheck")
        self.assertEqual(self.due(), self.clock() + hub_unity.UNITY_POLL)
        self.assertTrue(got["note"].endswith("it lands when the Editor is free, with no try spent"), got["note"])
        self.assertNotIn("tries", got)
        self.assertEqual(self.asked, [])  # Unity was reached: nothing to ask

    def test_a_stage_that_lost_unity_waits_while_it_is_down_and_a_second_loss_fails_for_the_owner(self):
        # 2026-12-07, sk4te/dots#1885: its Play hung Unity at 14:21 and 15:32
        self.down()
        item = self.add()
        res = self.result(item, "recheck", hub_unity.NO_UNITY + "; backed out, it lands again")
        self.assertTrue(self.kind.applied(self.sup, item, res, str(self.repo)))
        self.assertEqual(self.asked, [str(self.repo)])  # Unity was not reached: the hub asks it itself
        got = self.item()
        self.assertEqual((got["state"], got["unity_down"], got["unity_hangs"]), ("recheck", str(self.repo), 1))
        self.assertTrue(got["note"].startswith("waits for Unity: not answering since " + sbhub._hm(self.clock())))
        self.assertIn("with no try spent", got["note"])
        self.assertIsNone(self.due())  # it waits for Unity, not for a timer
        self.assertTrue(self.kind.applied(self.sup, got, res, str(self.repo)))
        got = self.item()
        self.assertEqual((got["state"], got["unity_hangs"]), ("failed", 2))
        self.assertIn("2 times in a row", got["note"])
        self.assertIn("press Recheck", got["note"])
        self.assertIn("game/m#1", self.released)  # its claim goes back to the owner
        self.assertTrue(any("2 times" in t for t in self.told_now(1)), self.told)

    def test_a_finding_in_unity_is_not_a_missing_editor(self):
        item = self.add()
        res = self.result(item, "recheck", "check failed: unity: sb_check\nmissing script on Player")
        self.assertFalse(self.kind.applied(self.sup, item, res, str(self.repo)))
        self.assertEqual(self.asked, [])

    def test_a_landing_that_works_clears_the_hang_count(self):
        item = self.add(unity_hangs=1)
        self.sup._apply(item, {**self.result(item, "landed", "landed and played"), "checked": "works"})
        self.assertEqual(self.item()["state"], "landed")
        self.assertNotIn("unity_hangs", self.item())


class StageCase(SupCase):
    """Starts real Unity stages: the briefs they are given are kept, the integrator is a process that only sleeps."""

    def setUp(self):
        super().setUp()
        self.folder = self.root / "run"
        self.folder.mkdir()
        self.briefs, self.judged = [], []
        with self.hub._lock:
            self.hub._data["installed"]["claude"] = {"kind": "claude"}
        self.hub.launcher = self.launch
        self.watch(self.sup)

    def launch(self, inst, brief, repo, model, env, log):
        self.briefs.append(brief)
        Path(log).write_text("started\n")
        p = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def watch(self, sup):
        """Record what `sup` hands on to be judged, in place of judging it: (key, over)."""
        p = mock.patch.object(sup, "_check", lambda item, run, over: self.judged.append((item["key"], over)))
        p.start()
        self.addCleanup(p.stop)

    def ticket(self, n):
        return {"num": n, "map": "game/m", "title": "T{}".format(n), "repo": str(self.repo), "checks": [],
                "done_when": "1. In Play: it moves"}

    def landing(self):
        return {"key": "game/m#1", "repo": str(self.repo), "before": "a" * 40, "sha": "b" * 40, "tree": "",
                "branch": "sb/m-1"}


class StageLimitTest(StageCase):
    """Ticket 364: a Unity stage, a ticket's or a bundle's, is stopped 40 minutes after its own start, also by a hub
    that restarted meanwhile; a worker keeps its 90. The stages are started by the kind itself (start_stage,
    integrate_bundle) on a fake clock, the integrator being a real process that only sleeps."""

    def start_single(self):
        item = self.add(runner="claude", state="checking")
        self.kind.start_stage(self.sup, item, {"t": self.ticket(1), "run": str(self.folder), "base": "a" * 40,
                                               "commit": "b" * 40, "integrate": self.landing()})

    def start_bundle(self):
        b = {"keys": ["game/m#1", "game/m#2"], "name": "duo"}
        item = self.add(runner="claude", state="checking", bundle=b)
        members = [{"key": "game/m#{}".format(n), "t": self.ticket(n), "before": "a" * 40, "sha": "b" * 40}
                   for n in (1, 2)]
        self.kind.integrate_bundle(self.sup, item, {}, b, members, {
            **self.landing(), "folder": str(self.folder), "log": str(self.folder / "1-integrate.log"),
            "members": [{"key": m["key"]} for m in members]})

    def start_worker(self):
        log = str(self.folder / "1.log")
        p = self.launch(None, "", None, None, None, log)
        item = self.add(runner="claude", started=self.clock(), pid=p.pid)
        self.sup._track(item["key"], {"p": p, "t": self.ticket(1), "agent": "claude", "inst": {"kind": "claude"},
                                      "log": log, "start": 0})

    def stopped_after(self, minutes):
        """It runs on at `minutes` from its start and is stopped, its process gone, one second later."""
        p = self.sup.procs["game/m#1"]["p"]
        self.clock.t += minutes * 60
        self.sup._reap()
        self.assertEqual((self.judged, p.poll()), ([], None))
        self.clock.t += 1
        self.sup._reap()
        self.assertEqual(self.judged, [("game/m#1", True)])
        self.assertIsNotNone(p.poll())

    def test_a_tickets_stage_is_stopped_at_40_minutes(self):
        self.start_single()
        self.stopped_after(40)

    def test_a_bundles_stage_is_stopped_at_its_scaled_limit(self):
        self.start_bundle()
        self.stopped_after(55)

    def test_a_worker_still_gets_90_minutes(self):
        self.start_worker()
        self.stopped_after(90)

    def test_a_stage_running_when_the_hub_restarts_is_stopped_at_40_minutes_from_its_own_start(self):
        self.start_single()
        p = self.sup.procs["game/m#1"]["p"]
        self.clock.t += 30 * 60
        again = Hub(self.root / "hub", now=self.clock)  # reads what the first hub saved
        self.addCleanup(again.inbox.close)
        again._fresh_tickets = lambda: []
        sup = Supervisor(again, port=4321)
        sup.close_off = False
        self.addCleanup(sup.stop)
        self.watch(sup)
        sup._reap()  # it adopts the integrator
        self.assertTrue(sup.procs["game/m#1"]["adopted"])
        self.clock.t += 10 * 60  # 40 from its start, 10 from the restart
        sup._reap()
        self.assertEqual((self.judged, p.poll()), ([], None))
        self.clock.t += 1
        sup._reap()
        self.assertEqual(self.judged, [("game/m#1", True)])
        self.assertIsNotNone(p.poll())

    def test_both_briefs_name_the_play_time_the_order_and_where_other_bugs_go(self):
        self.start_single()
        with self.hub._lock:
            self.hub._data["queue"]["items"].clear()
        self.start_bundle()
        self.assertEqual(len(self.briefs), 2)
        self.assertIn("Bring bundle duo", self.briefs[1])
        for brief, mins in zip(self.briefs, (25, 37)):
            with self.subTest(brief.splitlines()[0]):
                text = " ".join(brief.split())
                for said in ("At most 15 minutes of Play in all", "the shortest checks first", "played in part",
                             "That alone is never `broken`", "## Found on the way",
                             "within about {} minutes".format(mins)):
                    self.assertIn(said, text)

    def test_a_bug_found_on_the_way_changes_no_verdict_of_a_bundle(self):
        report = self.folder / "1-integrate.md"
        report.write_text("## game/m/001 T1\n\nVERDICT: works\n\n## game/m/002 T2\n\nPlayed in part: 4 of 20 min.\n\n"
                          "VERDICT: works\n\n## Found on the way\n\n- The menu flickers; it is broken on main too.\n")
        whole, each = hub_unity.bundle_stage_verdicts(report, ["game/m#1", "game/m#2"])
        self.assertEqual((whole, [v for v, _ in each.values()]), ("works", ["works", "works"]))


# the end of a real worker's report, sk4te/blood#2416 of 2026-12-25, as it wrote it (its long lines cut short)
WORKER_REPORT = """## In plain words

There is now a new condition card, "If they're on your paint". Play testing still needs to be run in the Unity Editor.

## Self-checks

- `tools/compile-here` \u2014 exited `0`: `12 assemblies compiled clean in 76 s (1837 warnings)`.

## Play checks

1. Start a match with two seats. Give seat 0 a weapon with `When you land a hit -> If they're on your paint -> Blast`.
2. Hit seat 1 once on clean floor: Blast must **not** go off (`PaintTriggerFlash.Shown == 0`).
6. Stand seat 1 on seat 0's paint patch (at least `0.06` m\u00b2 under their feet, grounded): Blast **goes off**.
8. Run `unity command sk4te_effect_check` and confirm 0 failures.

## Pictures

No screenshots captured here; step 7 under `## Play checks` produces the match-camera picture on the main checkout.

## Hub checks

Checked by the sb hub at 2026-12-25 20:15: could not land yet: waits for Unity.
"""
PLAY_CHECKS = WORKER_REPORT.split("## Play checks\n\n", 1)[1].split("\n\n## Pictures", 1)[0]
# the shape the worker's brief asks for since ticket 365: a script in the check, with a `## ` and a `###` line of its own
READY_CHECKS = """1. In Play: a hit pushes the dummy.
   - **Command**: `tools/play --setup "spawn-player; spawn-player" --players 2 tools/pushprobe.cs`
   - **Expect**: 1.8 to 2.2 m
   - **Minutes**: 1

### Its script

```bash
## the setup
echo {seat}
```

Both seats stay up."""


class HandOverTest(StageCase):
    """Ticket 365: the worker hands its Unity checks over ready to run, and the integrator's brief holds them with the
    changed files. The stages are started by the kind itself, on a real git repo."""

    def setUp(self):
        super().setUp()
        git(self.repo, "init", "-q")
        self.shas = [self.commit("ProjectSettings", "a unity project")]
        for n in (1, 2):
            (self.repo / "Assets").mkdir(exist_ok=True)
            (self.repo / "Assets" / "T{}.cs".format(n)).write_text("class T{} {{}}\n".format(n))
            self.shas.append(self.commit("Assets", "feat: t{}\n\nTicket: game/m/00{}".format(n, n)))

    def commit(self, path, message):
        git(self.repo, "add", path)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", message)
        return git(self.repo, "rev-parse", "HEAD")

    def single(self, report=None, **more):
        if report is not None:
            (self.folder / "1.md").write_text(report)
        item = self.add(runner="claude", state="checking")
        self.kind.start_stage(self.sup, item, {
            "t": self.ticket(1), "run": str(self.folder), "base": self.shas[0], "commit": self.shas[1],
            "integrate": {**self.landing(), "before": self.shas[0], "sha": self.shas[1], **more}})
        [brief] = self.briefs
        return brief

    def test_a_workers_brief_asks_for_the_command_the_number_and_the_minutes_of_each_check(self):
        env = {}
        brief = self.kind.worker_brief(self.ticket(1), env)
        self.assertEqual(env["SB_HUB_UNITY"], "off")
        for said in ("`## Play checks`", "for each In Play line", "**Command**: the exact command", "**Probe**",
                     "tools/compile-here", "**Expect**: the number", "**Minutes**: how many minutes it plays"):
            self.assertIn(said, brief)

    def test_the_integrators_brief_holds_the_done_when_the_whole_section_and_the_changed_files(self):
        brief = self.single(WORKER_REPORT)
        self.assertIn(PLAY_CHECKS, brief)
        self.assertNotIn("No screenshots captured", brief)  # the section ends where the next one starts
        self.assertIn("1. In Play: it moves", brief)
        self.assertIn("- `Assets/T1.cs`\n", brief)
        self.assertNotIn("Assets/T2.cs", brief)
        self.assertLess(brief.index("Your first command is the compile"), brief.index("**Compile, at once.**"))
        self.assertLess(brief.index("**Compile, at once.**"), brief.index("editor status --json"))

    def test_a_check_that_carries_its_script_is_handed_over_whole(self):
        self.assertIn(READY_CHECKS, self.single("## Play checks\n\n" + READY_CHECKS + "\n\n## Learned\n\n- no\n"))

    def test_a_report_without_the_section_or_no_report_still_gives_a_brief_that_says_so(self):
        for report, says in ((WORKER_REPORT.replace("## Play checks\n", "## Notes\n"), "has no `## Play checks` section"),
                             ("## Play checks\n\n## Pictures\n", "has no `## Play checks` section"),
                             (None, "there is no worker's report at")):
            with self.subTest(says):
                (self.folder / "1.md").unlink(missing_ok=True)
                self.briefs.clear()
                with self.hub._lock:
                    self.hub._data["queue"]["items"].clear()
                brief = self.single(report)
                self.assertIn("**Missing**", brief)
                self.assertIn(says, brief)
                self.assertIn("- `Assets/T1.cs`\n", brief)

    def test_a_pass_lists_the_files_of_the_tickets_own_commits(self):
        head = self.shas[-1]  # a pass lands nothing: before and sha are both HEAD, another ticket's commit
        brief = self.single(WORKER_REPORT, before=head, sha=head, only=True)
        self.assertIn("- `Assets/T1.cs`\n", brief)
        self.assertNotIn("Assets/T2.cs", brief)

    def test_a_bundles_brief_holds_each_tickets_section_and_files(self):
        (self.folder / "1.md").write_text(WORKER_REPORT)
        members = [{"t": self.ticket(n), "before": self.shas[n - 1], "sha": self.shas[n]} for n in (1, 2)]
        brief = hub_unity.bundle_integrate_brief("duo", members, self.repo, self.shas[0], self.shas[2], self.folder,
                                                 self.folder / "1-integrate.md", "python3 sbmap.py")
        first, second = brief.split("## 2. T2")
        self.assertIn(PLAY_CHECKS, first)
        self.assertIn("- `Assets/T1.cs`", first)
        self.assertNotIn("Assets/T2.cs", first)
        self.assertIn("**Missing**", second)
        self.assertIn("- `Assets/T2.cs`", second)


class UndoStageTest(SupCase):
    """UnityKind.undo_stage (a restarted hub whose integrator died, or the owner's stop): the stage backed out whole,
    the Editor's lock let go, and the ticket lands again without running its worker."""

    def setUp(self):
        super().setUp()
        self.undone, self.held, self.err = [], [], None
        for target, name, fake in (
                (hub_undo, "tidy_stage", lambda *a: []),
                (hub_undo, "stage_commits", lambda repo, sha, key: ["f" * 40]),
                (hub_undo, "undo_landing", lambda landing, why: self.undone.append((landing, why)) or self.err),
                (hub_undo, "hold_undo", lambda hub, landing, err: self.held.append(err))):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def staged(self, **more):
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": "a" * 40, "sha": "b" * 40, "tree": None,
                 "branch": "sb/m-1", **more}
        self.assertTrue(self.hub.lock(self.lock, hub_git._landing_by(stage), landing=stage)["ok"])
        return self.add(integrate=stage, pid=4242)

    def test_a_stage_whose_integrator_died_lands_again_with_no_worker(self):
        item = self.staged()
        self.kind.undo_stage(self.sup, item, "the hub stopped during its Unity stage", "/tmp/its-tree")
        [(landing, why)] = self.undone
        self.assertEqual((landing["own"], landing["tree"]), (["f" * 40], "/tmp/its-tree"))
        got = self.item()
        self.assertEqual((got["state"], self.due()), ("recheck", self.clock()))
        self.assertEqual(got["note"], "the hub stopped during its Unity stage: backed out, it lands again")
        self.assertNotIn("integrate", got)
        self.assertEqual(self.locks(), {})

    def adopted(self, rows):
        """2026-12-23's night: the hub restarted during a Unity stage, adopted its integrator, and it ended. `rows` is
        what the hub's ticket reads answer, one per read (None: sbmap did not answer in time)."""
        self.sup.unlanded, self.sup.check_async = True, False
        self.hub._fresh_tickets = lambda: rows.pop(0)
        item = self.staged()
        self.sup._check(item, {"t": None, "adopted": True, "agent": None, "base": "a" * 40, "log": "x.log"}, False)

    def test_a_stage_whose_ticket_cannot_be_read_waits_and_is_judged_later(self):
        row = {"map": "game/m", "num": 1, "repo": str(self.repo), "checks": []}
        judged = []
        with mock.patch.object(self.kind, "stage_result", lambda runner, item, run, over: judged.append(run["t"]) or {
                "key": "game/m#1"}), mock.patch.object(self.sup, "_apply", lambda *a: None), \
                mock.patch.object(self.sup, "_add_spend", lambda *a: None), \
                mock.patch.object(hub_unity.UnityKind, "applied", lambda *a: False):
            self.adopted([None, None, [row]])
            self.assertEqual(self.item()["state"], "checking")
            self.assertIn(self.lock, self.locks())  # its work is in the main folder: nobody else may land on it
            self.sup._resume_checks()  # not yet: a tick a second later does not read again
            self.assertEqual(judged, [])
            for _ in range(2):
                self.clock.t += hub_sup_landing.UNREAD_EVERY
                self.sup._resume_checks()
        self.assertEqual(judged, [row])
        self.assertEqual(self.undone, [])
        self.assertEqual(self.sup.unread, {})

    def test_a_stage_whose_ticket_closed_is_backed_out_and_frees_unity(self):
        self.adopted([[]])
        self.assertEqual(self.item()["state"], "skipped")
        self.assertEqual((len(self.undone), self.locks()), (1, {}))

    def test_a_stopped_stage_that_waits_for_its_ticket_frees_unity(self):
        self.adopted([None])
        self.sup._update("game/m#1", stop_asked={"reason": "enough", "at": self.clock()})
        self.sup._resume_checks()
        self.assertEqual((self.item()["state"], self.locks()), ("skipped", {}))

    def test_a_failed_ticket_that_kept_the_lock_is_backed_out_after_ten_minutes(self):
        self.staged()
        self.sup._end("game/m#1", "failed", note="no verdict")
        self.sup._left_landings()
        self.assertIn(self.lock, self.locks())  # its own end may still be letting go
        self.clock.t += hub_sup_mending.LEFT_LANDING
        self.sup._left_landings()
        self.assertEqual((self.item()["state"], len(self.undone), self.locks()), ("failed", 1, {}))

    def test_a_landing_at_work_keeps_its_lock_however_long_it_takes(self):
        self.staged()
        self.clock.t += 10 * hub_sup_mending.LEFT_LANDING
        self.sup._left_landings()
        self.assertEqual(self.undone, [])
        self.assertIn(self.lock, self.locks())

    def test_a_pass_backed_out_runs_again(self):
        self.kind.undo_stage(self.sup, self.staged(only=True), "the hub stopped during its Unity stage")
        got = self.item()
        self.assertEqual(got["state"], "queued")
        self.assertIn("the pass runs again", got["note"])

    def test_a_stage_that_could_not_be_backed_out_is_held_for_the_owner(self):
        self.err = "git merge --ff-only of the revert failed: boom"
        self.kind.undo_stage(self.sup, self.staged(), "the hub stopped during its Unity stage")
        self.assertEqual(self.held, [self.err])
        self.assertIn("integrate", self.item())  # left as it is for the owner

    def test_a_restarted_hub_adopts_an_integrator_still_running_and_backs_out_one_that_died(self):
        me = os.getpid()
        self.assertTrue(hub_sup_mending.stage_still_runs({"pid": me, "pid_start": hub_agents._proc_start(me)}))
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        self.assertFalse(hub_sup_mending.stage_still_runs({"pid": gone.pid, "pid_start": "Mon Nov 16 10:05:45 2026"}))
        self.assertFalse(hub_sup_mending.stage_still_runs({"pid": me, "pid_start": "Mon Nov 16 10:05:45 2026"}))
        self.assertFalse(hub_sup_mending.stage_still_runs({}))


class StageGitTest(unittest.TestCase):
    """The back-out of a Unity stage on a small git repo (no hub): only the ticket's landing and its integrator's
    fix are undone, never a commit someone made meanwhile, and the retry carries the ticket's own commits only."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "game"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        self.before = self.commit("base.txt", "a unity project")
        # the commit messages tests/fake_worker.py writes, as templates/integrate.md tells an integrator to
        self.sha = self.commit("one/done.txt", "feat: work\n\nTicket: repo/one/001")
        self.fix = self.commit("fix.txt", "fix(integrate): it builds\n\nTicket: repo/one/001")
        self.chat = self.commit("chat.txt", "fix(tools): a chat session's own fix")  # sk4te 2026-11-17 18:38
        self.other = self.commit("two/done.txt", "feat: work\n\nTicket: repo/one/002")

    def commit(self, path, message):
        (self.repo / path).parent.mkdir(exist_ok=True)
        (self.repo / path).write_text(message + "\n")
        git(self.repo, "add", path)
        git(self.repo, "commit", "-q", "-m", message)
        return git(self.repo, "rev-parse", "HEAD")

    def test_a_back_out_undoes_only_the_ticket_and_its_integrator(self):
        own = hub_undo.stage_commits(self.repo, self.sha, "repo/one#1")
        self.assertEqual(own, [self.fix])
        landing = {"key": "repo/one#1", "repo": str(self.repo), "before": self.before, "sha": self.sha, "own": own}
        self.assertFalse(hub_undo.main_backed_out(landing))
        err, revert = hub_undo.revert_landing(self.repo, self.before, self.sha, "the integrator could not make it "
                                              "work in Unity", own)
        self.assertIsNone(err)
        self.assertEqual(git(self.repo, "diff", "--name-only", revert + "^", revert).split(), ["fix.txt", "one/done.txt"])
        for kept in ("chat.txt", "two/done.txt"):
            self.assertTrue((self.repo / kept).exists(), kept)
        undoes = [l.split()[1] for l in git(self.repo, "log", "-1", "--format=%B", revert).splitlines()
                  if l.startswith("Undoes: ")]
        self.assertEqual(sorted(undoes), sorted([self.sha, self.fix]))
        self.assertEqual(hub_undo.undone(self.repo, revert, own), [self.sha])  # put back by id: not the fix
        self.assertTrue(hub_undo.main_backed_out(landing))
        self.assertEqual(hub_undo.revert_landing(self.repo, self.before, self.sha, "again", own), (None, None))

    def test_a_pass_with_nothing_of_its_own_to_undo_makes_no_empty_revert(self):
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(hub_undo.revert_landing(self.repo, head, head, "the Unity pass", []), (None, None))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)


class QueuePassTest(SupCase):
    """Hub.queue_integrate: only a failed ticket of a Unity project is queued for a pass, and a refusal changes none."""

    def setUp(self):
        super().setUp()
        plain = self.root / "plain"
        plain.mkdir()
        self.add("game/m#1", state="failed", commit="b" * 40)
        self.add("game/m#2", state="queued")  # never ran
        self.add("plain/m#3", state="failed", repo=str(plain))

    def test_a_failed_unity_ticket_is_queued_for_a_pass_on_main(self):
        self.hub.queue_integrate(["game/m#1"])
        got = self.item("game/m#1")
        self.assertEqual((got["state"], got["integrate_only"]), ("queued", True))

    def test_any_other_is_refused_and_a_refusal_changes_none_of_the_tickets_it_named(self):
        for keys in (["game/m#2"], ["plain/m#3"], ["game/m#1", "game/m#2"]):
            with self.assertRaises(ValueError):
                self.hub.queue_integrate(keys)
        self.assertEqual(self.item("game/m#1")["state"], "failed")
        self.assertFalse(any(i.get("integrate_only") for i in self.hub._data["queue"]["items"]))

    def test_a_pass_waits_while_unity_does_not_answer(self):
        self.hub.queue_integrate(["game/m#1"])
        with self.hub._lock:
            next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1")["night"] = "n1"  # in a live run: it does not wait for Start
            self.hub._data["queue"]["paused"] = False  # a fresh hub starts paused
            self.hub._data["queue"]["unity_down"] = {str(self.repo): {"since": self.clock(), "at": self.clock(),
                                                                      "why": "no answer"}}
            self.hub._tcache = (self.clock(), [{"map": "game/m", "num": 1, "repo": str(self.repo), "paths": [],
                                                "blocked_by_open": [], "title": "A"}])
        self.sup._set_waits()
        w = self.item("game/m#1")["waits"]
        self.assertEqual(w["kind"], "unity")
        self.assertEqual(w["text"], "waits for Unity: not answering since " + sbhub._hm(self.clock()))


class PassBriefTest(unittest.TestCase):
    def test_the_integrator_is_told_whether_the_work_just_landed_or_landed_earlier(self):
        stage = {"before": "a" * 40, "sha": "b" * 40}
        self.assertEqual(hub_unity.stage_landed(stage, None),
                         "Its work has just landed in this folder as `{}..{}`.".format("a" * 12, "b" * 12))
        short = hub_unity.stage_landed({**stage, "only": True}, "/runs/1-review.md")
        self.assertIn("Its work landed earlier", short)
        self.assertIn("/runs/1-review.md", short)  # a pass plays what the review found short
        never = hub_unity.stage_landed({**stage, "only": True, "unplayed_before": "no integrator played it"}, None)
        self.assertIn("nobody has played it yet (no integrator played it)", never)


class ReviewTest(unittest.TestCase):
    """What the Opus review of a Unity ticket reads."""

    def test_the_review_reads_the_integrators_report_beside_the_workers(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "game"
            (repo / "ProjectSettings").mkdir(parents=True)
            (repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
            integ = Path(d) / "1-integrate.md"
            self.assertEqual(hub_run.with_integrator_report("the worker's report", integ, " \n"), "the worker's report")
            text = hub_run.with_integrator_report("the worker's report", integ, "Played it.\n\nVERDICT: works\n")
            section = sbqueue.review_section("# 001 A", repo, [], "", Path(d) / "1.md", text, Path(d) / "1-review.md")
            brief = sbqueue.review_brief([section], repo)
        self.assertIn("### The integrator's report ({})".format(integ), brief)
        self.assertIn("VERDICT: works", brief)  # the report itself, not only its path
        worker, report = brief.index("Write your review to:"), brief.index("The integrator's report")
        self.assertLess(brief.index("the worker's report"), report)
        self.assertLess(report, worker)  # inside the ticket's own section, after the worker's report
        self.assertIn("never run Unity's Test Runner", brief)  # a Unity project's review rules
        self.assertNotIn("Needs: unity-pass", brief)  # the review asks for no further run


class BundleStageTest(unittest.TestCase):
    """Ticket 284: a Unity bundle's one integrator plays every ticket's In Play lines in order and judges each."""
    KEYS = ["repo/one#1", "repo/one#2", "repo/one#3"]

    def test_the_brief_lists_every_tickets_in_play_lines_in_bundle_order(self):
        members = [{"t": {"num": n, "map": "repo/one", "title": title, "done_when": "1. In Play: " + line},
                    "before": "a" * 40, "sha": str(n) * 40}
                   for n, title, line in ((1, "First", "First moves cleanly"), (2, "Second", "Second jumps 2m"),
                                          (3, "Third", "Third lands smoothly"))]
        brief = hub_unity.bundle_integrate_brief("trio", members, "/work/game", "a" * 40, "b" * 40, "/runs", "/runs/1-integrate.md",
                                                 "python3 sbmap.py")
        at = [brief.index(l) for l in ("In Play: First moves cleanly", "In Play: Second jumps 2m",
                                       "In Play: Third lands smoothly")]
        self.assertEqual(at, sorted(at))
        self.assertIn("unity:game", brief)  # the lock it holds

    def test_each_ticket_is_judged_by_its_own_section_and_no_unity_anywhere_is_the_whole_stages(self):
        finding = "Second jump height was 0.4m instead of 2m"
        with tempfile.TemporaryDirectory() as d:
            report = Path(d) / "1-integrate.md"
            report.write_text("## repo/one/001 First\n\nIt moves.\n\nVERDICT: works\n\n"
                              "## repo/one/002 Second\n\n{}\n\nVERDICT: broken\n\n"
                              "## repo/one/003 Third\n\nNot reached.\n".format(finding))
            whole, each = hub_unity.bundle_stage_verdicts(report, self.KEYS)
            self.assertEqual(each["repo/one#1"], ("works", "It moves."))
            self.assertEqual(each["repo/one#2"], ("broken", finding))
            self.assertIsNone(each["repo/one#3"][0])
            self.assertEqual(whole, "broken")
            report.write_text("## repo/one/001 First\n\nVERDICT: works\n\n## repo/one/002 Second\n\nVERDICT: no unity\n")
            self.assertEqual(hub_unity.bundle_stage_verdicts(report, self.KEYS)[0], "no unity")
            report.write_text("All three play.\n\nVERDICT: works\n")  # one verdict for the whole bundle
            whole, each = hub_unity.bundle_stage_verdicts(report, self.KEYS)
            self.assertEqual((whole, {v for v, _ in each.values()}), ("works", {"works"}))


class BundleStageEndTest(SupCase):
    """UnityKind.bundle_stage_ended (ticket 284): the tickets before the first one its integrator judged broken stay
    landed and played; that one is backed out with every one after it, it tries again with the finding, and the
    rest go back as single items. Git is stood in for: StageGitTest has the back-out itself."""
    KEYS = ["game/m#1", "game/m#2", "game/m#3"]

    def setUp(self):
        super().setUp()
        self.folder = self.root / "run"
        self.folder.mkdir()
        self.reverted, self.fanned = [], []
        rows = [{"num": n, "map": "game/m", "title": title, "repo": str(self.repo), "paths": [], "checks": [],
                 "done_when": "1. In Play: " + line}
                for n, title, line in ((1, "First", "First moves cleanly"), (2, "Second", "Second jumps 2m"),
                                       (3, "Third", "Third lands smoothly"))]
        self.hub._fresh_tickets = lambda: rows
        for target, name, fake in (
                (hub_undo, "tidy_stage", lambda *a: []),
                (hub_undo, "stage_commits", lambda repo, sha, keys: ["f" * 40]),
                (hub_undo, "revert_landing",
                 lambda repo, before, sha, why, own: self.reverted.append((before, why, own)) or (None, "r" * 40)),
                (hub_undo, "put_back", lambda *a: None),
                (hub_git, "tree_of", lambda home, repo, m, n: (str(self.root / "tree-{}".format(n)), "sb/m-{}".format(n))),
                (hub_git, "_git", lambda *a, **k: "c" * 40),
                (self.sup, "_fan_out", lambda item, run, b, tickets, commits: self.fanned.append(b))):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def test_the_first_ticket_stays_landed_the_broken_one_tries_again_and_the_rest_go_back_as_single_items(self):
        finding = "Second jump height was 0.4m instead of 2m"
        (self.folder / "1-integrate.md").write_text(
            "## game/m/001 First\n\nIt moves.\n\nVERDICT: works\n\n"
            "## game/m/002 Second\n\n{}\n\nVERDICT: broken\n\n## game/m/003 Third\n\nNot reached.\n".format(finding))
        members = [{"key": k, "before": str(n) * 40, "sha": str(n + 1) * 40, "checks": []}
                   for n, k in enumerate(self.KEYS, 1)]
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": "1" * 40, "sha": "4" * 40, "members": members,
                 "folder": str(self.folder)}
        self.assertTrue(self.hub.lock(self.lock, hub_git._landing_by(stage), landing=stage)["ok"])
        item = self.add(bundle={"keys": list(self.KEYS), "name": "trio"}, integrate=stage, run=str(self.folder))
        self.kind.bundle_stage_ended(self.sup, item, {"log": str(self.folder / "1.log"), "folder": str(self.folder)},
                                     False)
        [(before, why, own)] = self.reverted
        self.assertEqual(before, "2" * 40)  # from the broken ticket on: the first one's landing stays
        self.assertIn(finding, why)
        self.assertEqual(self.locks(), {})
        [b] = self.fanned
        first, second, third = b["done"]
        self.assertEqual((first["res"]["state"], first["res"]["played"]["by"]), ("landed", "integrator"))
        self.assertEqual(second["res"]["state"], "retry")
        self.assertIn(finding, second["res"]["retry"]["reason"])
        self.assertEqual(hub_unity.integrate_model({"fails": second["res"]["retry"]["fails"]}),
                         hub_unity.INTEGRATE_RETRY_MODEL)
        self.assertIn("back in the queue as a single run: game/m#2 came before it", third["note"])
        self.assertIn("game/m#3", self.released)
        self.assertNotIn("integrate", self.item())


class ElsewhereStageTest(unittest.TestCase):
    """Ticket 416: when this Mac's Unity Editor is closed or stays busy past MAC_BUSY_LIMIT, a landed ticket's Unity
    stage and its after-landing check lines run on the first switched-on computer whose Unity is free, holding its turn
    for the whole stage; stays_here checks wait for the Mac while the rest play; no free Editor anywhere keeps it landed
    and waits; Mac answering in time uses the Mac as today."""

    THERE = [sys.executable, "-c",
             "import sys; n=int(sys.stdin.buffer.readline()); exec(compile(sys.stdin.buffer.read(n),'<remote>','exec'),{})"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "hub"
        self.home.mkdir()
        self.repo = self.root / "game"
        self.laptop = self.root / "laptop-game"
        self.folder = self.root / "run"
        self.folder.mkdir()
        self.repo.mkdir()
        self._git("init", "-b", "main")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        (self.repo / "ProjectSettings").mkdir()
        (self.repo / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.5.5f1\n")
        (self.repo / ".sb").mkdir()
        (self.repo / ".sb" / "branch").write_text("main\n")
        (self.repo / ".sb" / "project.toml").write_text(
            'version = 1\n\n[tool]\nlock = "unity:game"\n\n'
            '[elsewhere]\nready = "tools/ready"\nafter_update = "tools/compile"\nstays_here = ["audio", "screenshot"]\n')
        (self.repo / "tools").mkdir()
        self.log_file = self.root / "remote-runs.log"
        self._script("tools/ready",
                     "#!/usr/bin/env python3\nimport pathlib, sys\n"
                     "if (pathlib.Path.cwd() / 'busy').exists():\n  print('editor busy'); sys.exit(1)\n")
        self._script("tools/compile",
                     "#!/usr/bin/env python3\nimport pathlib, subprocess, sys\n"
                     "sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
                     "with open({!r}, 'a') as f: f.write('compile:' + sha + '\\n')\n"
                     "print('compiled ' + sha[:9])\n".format(str(self.log_file)))
        self._script("tools/play",
                     "#!/usr/bin/env python3\nimport pathlib, subprocess, sys\n"
                     "sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
                     "with open({!r}, 'a') as f: f.write('play:' + sha + '\\n')\n"
                     "p = pathlib.Path('Library/shot.png'); p.parent.mkdir(exist_ok=True); p.write_bytes(b'PNGDATA')\n"
                     "print('PLAY_OK ' + sha[:9])\n".format(str(self.log_file)))
        self._script(".sb/checks-compile.py",
                     "#!/usr/bin/env python3\nimport pathlib, subprocess, sys\n"
                     "if (pathlib.Path.cwd() / 'exit75').exists():\n  print('no editor'); sys.exit(75)\n"
                     "sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
                     "with open({!r}, 'a') as f: f.write('after:' + sha + '\\n')\n"
                     "print('after-landing ok ' + sha[:9])\n".format(str(self.log_file)))
        (self.repo / "Assets").mkdir()
        (self.repo / "Assets" / "Base.cs").write_text("class Base {}\n")
        self._git("add", "-A")
        self._git("commit", "-m", "base")
        self.base_sha = self._git("rev-parse", "HEAD")

        # Landed commit for ticket 1
        (self.repo / "Assets" / "Feature.cs").write_text("class Feature {}\n")
        self._git("add", "Assets/Feature.cs")
        self._git("commit", "-m", "feat\n\nTicket: game/m/001")
        self.landed_sha = self._git("rev-parse", "HEAD")

        # Real Hub + HTTP server + Supervisor
        self.clock = Clock(1_765_000_000.0)
        self.hub = Hub(self.home, now=self.clock)
        self.addCleanup(self.hub.inbox.close)
        self.hub._fresh_tickets = lambda: []
        import hub_devices, hub_editors, hub_providers
        hub_providers.set_trusted(self.home, str(self.repo), True)
        hub_devices.save(self.home, {"laptop": {
            "host": "fake", "command": self.THERE,
            "editors": {os.path.realpath(str(self.repo)): str(self.laptop)},
        }})
        hub_editors.sync(self.home, "laptop", self.repo, self.base_sha, str(self.laptop))
        # Start a real HTTP server on an ephemeral port so `sbhub.py editor-run` / `editor-fetch` talk to this hub.
        from http.server import ThreadingHTTPServer
        import threading
        server = ThreadingHTTPServer(("127.0.0.1", 0), sbhub.make_handler(self.hub))
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = port

        self.sup = Supervisor(self.hub, port=port)
        self.sup.close_off = False
        self.addCleanup(self.sup.stop)
        self.kind = self.sup.kinds.get(sbhub.UnityKind)
        self.kind.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
        self.briefs, self.envs = [], []
        self.fetched_dir = self.root / "fetched"
        with self.hub._lock:
            self.hub._data["installed"]["claude"] = {"kind": "claude"}
        self.hub.launcher = self._launch
        for target, name, fake in (
                (hub_http, "notify", lambda *a: None),
                (self.sup.runner, "sbmap", lambda *a: (0, "", ""))):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.env_patch = mock.patch.dict(os.environ, {"SB_HUB_HOME": str(self.home), "SB_HUB_OWNER_WAIT": "0"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.lock = hub_unity.unity_lock(self.repo)
        self.report_file = self.folder / "1.md"
        self.report_file.write_text(
            "## In plain words\n\nAdded Feature.\n\n## Play checks\n\n"
            "1. Feature works\n- **Command**: `tools/play`\n- **Minutes**: 1\n")

    def _git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def _script(self, rel, body):
        p = self.repo / rel
        p.write_text(body)
        p.chmod(0o755)

    def _launch(self, inst, brief, repo, model, env, log):
        self.briefs.append(brief)
        self.envs.append(dict(env))
        Path(log).write_text("integrator started\n")
        # If this is a remote brief, actually run the brief's editor-run and editor-fetch commands against the real hub!
        if "editor-run" in brief:
            run_env = {**os.environ, **env}
            sbhub_py = str(hub_base.SBHUB)
            for cmd in (["tools/compile"], ["tools/play"]):
                r = subprocess.run([sys.executable, sbhub_py, "editor-run", "--port", str(self.port),
                                    "--repo", str(self.repo), "laptop", "--", *cmd],
                                   env=run_env, capture_output=True, text=True, timeout=180)
                if r.returncode != 0:
                    raise AssertionError(f"editor-run {cmd} failed ({r.returncode}): {r.stdout} {r.stderr}")
            r = subprocess.run([sys.executable, sbhub_py, "editor-fetch", "--port", str(self.port),
                                "--repo", str(self.repo), "--to", str(self.fetched_dir), "laptop", "Library/shot.png"],
                               env=run_env, capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise AssertionError(f"editor-fetch failed ({r.returncode}): {r.stdout} {r.stderr}")
        (self.folder / "1-integrate.md").write_text("## In plain words\n\nPlayed and works.\n\nVERDICT: works\n")
        return subprocess.Popen([sys.executable, "-c", "pass"])

    def _start_and_finish(self, done_when="1. In Play: Feature works", *, mac_only=False):
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": self.base_sha, "sha": self.landed_sha,
                 "tree": None, "branch": "", "dirty": [], **({"only": True} if mac_only else {})}
        self.assertTrue(self.hub.lock(self.lock, hub_git._landing_by(stage), landing=stage)["ok"])
        item = {"key": "game/m#1", "kind": "ticket", "repo": str(self.repo), "state": "checking",
                "map": "game/m", "model": "sonnet", "runner": "claude",
                **({"integrate_only": True, "mac_only": True} if mac_only else {})}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item)
        t = {"num": 1, "map": "game/m", "title": "Feature", "repo": str(self.repo), "done_when": done_when,
             "checks": ["after-landing: python3 .sb/checks-compile.py"]}
        self.kind.start_stage(self.sup, item, {"t": t, "run": str(self.folder), "base": self.base_sha,
                                               "commit": self.landed_sha, "integrate": stage,
                                               "report": str(self.report_file)})
        with self.hub._lock:
            cur = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1"))
        if cur["state"] == "running":
            run = self.sup.procs.pop("game/m#1")
            run["p"].wait(timeout=60)
            res = self.kind.stage_result(self.sup.runner, cur, run, False)
            self.sup._update("game/m#1", drop=("integrate", "integrate_only", "mac_only"))
            self.sup._apply(cur, res)
            with self.hub._lock:
                cur = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1"))
            return cur, res
        return cur, None

    def _mac_status(self, responses):
        it = iter(responses)
        last = responses[-1]
        def fake_run(cmd, **kw):
            payload = next(it, last)
            if isinstance(payload, str):
                return subprocess.CompletedProcess(cmd, 1, "", payload)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
        self.kind.unity_cmd = fake_run

    def test_a_pass_whose_start_raises_lets_the_editor_go(self):
        with self.hub._lock:
            self.hub._data["queue"]["items"].append({"key": "game/m#1", "kind": "ticket", "repo": str(self.repo), "state": "running",
                                                     "map": "game/m", "integrate_only": True, "unplayed": "never played"})
        t = {"num": 1, "map": "game/m", "title": "Feature", "repo": str(self.repo), "done_when": "1. In Play: works"}

        def raises(*a):
            self.assertIn(self.lock, self.hub.state()["locks"])
            raise RuntimeError("no Editor")
        with mock.patch.object(self.kind, "start_stage", side_effect=raises), self.assertRaises(RuntimeError):
            self.kind.start_pass(self.sup, dict(self.hub._data["queue"]["items"][-1]), t, "claude")
        self.assertNotIn(self.lock, self.hub.state()["locks"])  # it was held until a restart, and nothing landed

    def test_mac_closed_runs_stage_and_after_landing_on_other_computer(self):
        self._mac_status(["EDITOR_NOT_RUNNING"])
        cur, res = self._start_and_finish()
        self.assertEqual(cur["state"], "landed")
        self.assertEqual(res["played"]["device"], "laptop")
        self.assertIn("laptop", cur["note"])
        self.assertIn("laptop", self.report_file.read_text())
        self.assertIn("editor-run", self.briefs[0])
        self.assertIn("editor-fetch", self.briefs[0])
        self.assertIn("laptop", self.briefs[0])
        self.assertEqual((self.fetched_dir / "Library" / "shot.png").read_bytes(), b"PNGDATA")
        runs = self.log_file.read_text().splitlines()
        self.assertIn("compile:" + self.landed_sha, runs)
        self.assertIn("play:" + self.landed_sha, runs)
        self.assertIn("after:" + self.landed_sha, runs)
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)  # nothing taken back
        with self.hub._lock:
            self.assertEqual(self.hub._data["locks"], {})  # both Mac and laptop locks released

    def test_mac_busy_past_limit_runs_stage_on_other_computer(self):
        self._mac_status([{"status": "compiling", "compiling": True}])
        start_t = self.clock.t
        cur, res = self._start_and_finish()
        self.assertGreaterEqual(self.clock.t - start_t, hub_unity.MAC_BUSY_LIMIT)
        self.assertEqual(cur["state"], "landed")
        self.assertEqual(res["played"]["device"], "laptop")
        self.assertIn("after:" + self.landed_sha, self.log_file.read_text().splitlines())
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)

    def test_mac_ready_in_time_uses_mac_as_today(self):
        self._mac_status([{"status": "compiling", "compiling": True}, {"status": "ready"}])
        cur, res = self._start_and_finish()
        self.assertEqual(cur["state"], "landed")
        self.assertNotIn("device", res["played"])
        self.assertNotIn("editor-run", self.briefs[0])
        self.assertIn("after:" + self.landed_sha, self.log_file.read_text().splitlines())
        laptop_head = subprocess.check_output(["git", "-C", str(self.laptop), "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(laptop_head, self.base_sha)  # laptop was never moved to landed_sha

    def test_stays_here_check_waits_for_mac_still_landed_with_other_checks_played(self):
        self.report_file.write_text(
            "## In plain words\n\nAdded audio + movement.\n\n## Play checks\n\n"
            "1. Movement works\n- **Command**: `tools/play`\n- **Minutes**: 1\n\n"
            "2. Audio cue plays\n- **Command**: `tools/play --audio`\n- **Minutes**: 1\n")
        self._mac_status(["EDITOR_NOT_RUNNING"])
        cur, res = self._start_and_finish(done_when="1. In Play: Movement works\n2. In Play: Audio cue plays")
        self.assertEqual(cur["state"], "queued")
        self.assertTrue(cur.get("integrate_only"))
        self.assertTrue(cur.get("mac_only"))
        self.assertIn("laptop", cur["note"])
        self.assertIn("Mac", cur["note"])
        self.assertIn("play:" + self.landed_sha, self.log_file.read_text().splitlines())
        self.assertIn("These checks stay on this Mac", self.briefs[0])
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)  # stays landed

    def test_no_editor_free_anywhere_waits_without_taking_back(self):
        (self.laptop / "busy").touch()
        self._mac_status(["EDITOR_NOT_RUNNING"])
        cur, res = self._start_and_finish()
        self.assertIsNone(res)
        self.assertEqual(cur["state"], "recheck")
        self.assertIn("no Editor is free anywhere", cur["note"])
        self.assertTrue(cur.get("integrate"))
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)  # nothing taken back

    def test_switched_off_laptop_and_closed_mac_keep_the_landing(self):
        import hub_devices
        hub_devices.switch(self.home, "laptop", False)
        self._mac_status(["EDITOR_NOT_RUNNING"])
        cur, res = self._start_and_finish()
        self.assertIsNone(res)
        self.assertEqual(cur["state"], "recheck")
        self.assertIn("no Editor is free anywhere", cur["note"])
        self.assertEqual(self.briefs, [])
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)

    def test_mac_lost_after_stage_started_and_laptop_off_keeps_the_landing(self):
        import hub_devices
        hub_devices.switch(self.home, "laptop", False)
        self._mac_status([{"status": "ready"}])
        launch = self.hub.launcher

        def lost(*args):
            process = launch(*args)
            (self.folder / "1-integrate.md").write_text("VERDICT: no unity\n")
            return process

        self.hub.launcher = lost
        cur, res = self._start_and_finish()
        self.assertEqual(cur["state"], "recheck")
        self.assertTrue(cur.get("integrate"))
        self.assertIn("stays landed", cur["note"])
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)

    def test_mac_only_pass_lost_editor_keeps_its_landing_and_mac_restriction(self):
        self._mac_status([{"status": "ready"}])
        with mock.patch.object(hub_undo, "stage_verdict", return_value="no unity"):
            cur, res = self._start_and_finish(mac_only=True)
        self.assertEqual(cur["state"], "recheck")
        self.assertTrue(cur["integrate"]["mac_only"])
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)
        self.assertNotIn("editor-run", self.briefs[0])
        self._mac_status(["EDITOR_NOT_RUNNING"])
        t = {"num": 1, "map": "game/m", "title": "Feature", "repo": str(self.repo)}
        self.kind.start_stage(self.sup, cur, {**res, "t": t, "integrate": cur["integrate"]})
        with self.hub._lock:
            queued = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1"))
        self.assertEqual(queued["state"], "queued")
        self.assertTrue(queued["integrate_only"])
        self.assertTrue(queued["mac_only"])
        self.assertEqual(len(self.briefs), 1)

    def test_exit_75_after_works_keeps_landing_and_retries(self):
        # Sync laptop first, then make after-landing exit 75 during stage_result.
        self._mac_status(["EDITOR_NOT_RUNNING"])
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": self.base_sha, "sha": self.landed_sha,
                 "tree": None, "branch": "", "dirty": []}
        self.assertTrue(self.hub.lock(self.lock, hub_git._landing_by(stage), landing=stage)["ok"])
        item = {"key": "game/m#1", "kind": "ticket", "repo": str(self.repo), "state": "checking",
                "map": "game/m", "model": "sonnet", "runner": "claude"}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item)
        t = {"num": 1, "map": "game/m", "title": "Feature", "repo": str(self.repo),
             "done_when": "1. In Play: Feature works",
             "checks": ["after-landing: python3 .sb/checks-compile.py"]}
        self.kind.start_stage(self.sup, item, {"t": t, "run": str(self.folder), "base": self.base_sha,
                                               "commit": self.landed_sha, "integrate": stage,
                                               "report": str(self.report_file)})
        with self.hub._lock:
            cur = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1"))
        run = self.sup.procs.pop("game/m#1")
        run["p"].wait(timeout=60)
        # Simulate laptop's after-landing check exiting 75 after integrator wrote VERDICT: works.
        (self.laptop / "exit75").touch()
        res = self.kind.stage_result(self.sup.runner, cur, run, False)
        self.sup._update("game/m#1", drop=("integrate", "integrate_only", "mac_only"))
        self.sup._apply(cur, res)
        with self.hub._lock:
            after_75 = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1"))
        self.assertEqual(after_75["state"], "recheck")
        self.assertTrue(after_75.get("integrate", {}).get("after_only"))
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)  # NOT taken back!

    def test_unity_down_mark_still_lands_and_starts_passes_on_laptop(self):
        # Populate queue["unity_down"] via the real UnityKind.ask with Mac Editor closed.
        self._mac_status(["EDITOR_NOT_RUNNING"])
        with mock.patch.object(hub_unity, "editor_answers", return_value="EDITOR_NOT_RUNNING"):
            self.kind.ask(self.sup, self.repo)
        self.assertIsNotNone(self.kind.record(self.hub, self.repo))

        # 1) Queued non-Mac-only pass is NOT held by unity_down when laptop is configured; mac_only pass IS held.
        with self.hub._lock:
            q = self.hub._data["queue"]
        self.assertIsNone(self.sup._pass_down(q, {"integrate_only": True, "repo": str(self.repo)}, str(self.repo)))
        self.assertIsNotNone(self.sup._pass_down(
            q, {"integrate_only": True, "mac_only": True, "repo": str(self.repo)}, str(self.repo)))

        # 2) TicketRun.finish does not stop at unity_down: it lands and enters the remote stage.
        tree, branch = hub_git.tree_of(self.home, self.repo, "game/m", 2)
        self.assertIsNone(hub_git.make_tree(self.repo, tree, branch, self.landed_sha, ["Assets/Second.cs"], "game/m#2"))
        (Path(tree) / "Assets" / "Second.cs").write_text("class Second {}\n")
        subprocess.check_call(["git", "-C", str(tree), "add", "Assets/Second.cs"])
        subprocess.check_call(["git", "-C", str(tree), "commit", "-m", "second\n\nTicket: game/m/002"])
        (self.folder / "2.md").write_text(
            "## In plain words\n\nAdded Second.\n\n## Play checks\n\n"
            "1. Second works\n- **Command**: `tools/play`\n- **Minutes**: 1\n")
        log2 = self.folder / "2.log"
        log2.write_text("done\n")
        t2 = {"num": 2, "map": "game/m", "title": "Second", "repo": str(self.repo),
              "done_when": "1. In Play: Second works", "paths": ["Assets/Second.cs"],
              "checks": ["after-landing: python3 .sb/checks-compile.py"]}
        item2 = {"key": "game/m#2", "kind": "ticket", "repo": str(self.repo), "state": "checking",
                 "map": "game/m", "model": "sonnet", "runner": "claude", "base_sha": self.landed_sha,
                 "log": str(log2), "run": str(self.folder), "tree": str(tree), "branch": branch}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item2)
        run2 = {"t": t2, "agent": "claude", "inst": {}, "base": self.landed_sha, "first_base": self.landed_sha,
                "log": str(log2), "folder": str(self.folder), "tree": str(tree), "branch": branch}
        res = self.sup.runner.finish(item2, run2, False)
        self.assertEqual(res["state"], "integrate")
        self.kind.start_stage(self.sup, item2, res)
        with self.hub._lock:
            cur = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#2"))
        self.assertEqual(cur["state"], "running")
        self.assertEqual(cur["integrate"]["device"], "laptop")
        proc = self.sup.procs.pop("game/m#2")
        proc["p"].wait(timeout=60)
        (self.folder / "2-integrate.md").write_text("## In plain words\n\nWorks.\n\nVERDICT: works\n")
        fin = self.kind.stage_result(self.sup.runner, cur, proc, False)
        self.sup._update("game/m#2", drop=("integrate", "integrate_only", "mac_only"))
        self.sup._apply(cur, fin)
        self.assertEqual(fin["state"], "landed")
        self.assertEqual(fin["played"]["device"], "laptop")

    def test_all_stays_here_ticket_compiles_on_laptop_frees_lock_and_queues_mac_pass(self):
        self.report_file.write_text(
            "## In plain words\n\nAdded audio.\n\n## Play checks\n\n"
            "1. Audio cue plays\n- **Command**: `tools/play --audio`\n- **Minutes**: 1\n")
        self._mac_status(["EDITOR_NOT_RUNNING"])
        cur, res = self._start_and_finish(done_when="1. In Play: Audio cue plays")
        self.assertIsNone(res)
        self.assertEqual(cur["state"], "queued")
        self.assertTrue(cur.get("integrate_only"))
        self.assertTrue(cur.get("mac_only"))
        self.assertIn("laptop", cur["note"])
        self.assertEqual(self.briefs, [])  # no integrator needed when all Play checks stay on Mac
        runs = self.log_file.read_text().splitlines()
        self.assertIn("compile:" + self.landed_sha, runs)
        self.assertIn("after:" + self.landed_sha, runs)
        self.assertEqual(self._git("rev-parse", "HEAD"), self.landed_sha)  # stays landed
        # Repo landing lock AND laptop lock are both released so another ticket can land right away.
        with self.hub._lock:
            self.assertEqual(self.hub._data["locks"], {})
        self.assertTrue(self.hub.lock(self.lock, "sb-hub second-ticket")["ok"])

    def test_recheck_runs_stage_retry_on_check_thread_not_tick_thread(self):
        import threading
        self._mac_status(["EDITOR_NOT_RUNNING"])
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": self.base_sha, "sha": self.landed_sha,
                 "tree": None, "branch": "", "dirty": [], "folder": str(self.folder),
                 "log": str(self.folder / "1-integrate.log"), "report": str(self.report_file)}
        self.assertTrue(self.hub.lock(self.lock, hub_git._landing_by(stage), landing=stage)["ok"])
        t = {"num": 1, "map": "game/m", "title": "Feature", "repo": str(self.repo),
             "done_when": "1. In Play: Feature works",
             "checks": ["after-landing: python3 .sb/checks-compile.py"]}
        self.hub._fresh_tickets = lambda: [t]
        self.sup._row = lambda k: (True, t)
        item = {"key": "game/m#1", "kind": "ticket", "repo": str(self.repo), "state": "recheck",
                "map": "game/m", "model": "sonnet", "runner": "claude", "base_sha": self.base_sha,
                "commit": self.landed_sha, "integrate": stage, "run": str(self.folder),
                "log": str(self.folder / "1.log"), "recheck_due": True}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item)

        entered, release = threading.Event(), threading.Event()
        seen_threads: list[threading.Thread] = []
        orig_ready = self.kind.mac_editor_ready

        def gated_ready(repo, sup):
            seen_threads.append(threading.current_thread())
            entered.set()
            release.wait(timeout=90)
            return orig_ready(repo, sup)

        self.sup.check_async = True
        with mock.patch.object(self.kind, "mac_editor_ready", side_effect=gated_ready):
            self.sup._rechecks()
            # _rechecks returned immediately on the tick thread while start_stage runs on a check thread.
            self.assertTrue(entered.wait(timeout=60))
            self.assertIsNot(seen_threads[0], threading.current_thread())
            release.set()
            th = self.sup.checkers.get("game/m#1")
            if th is not None:
                th.join(timeout=120)
        with self.hub._lock:
            cur = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#1"))
        self.assertEqual(cur["state"], "running")
        self.assertEqual(cur["integrate"]["device"], "laptop")
        proc = self.sup.procs.pop("game/m#1")
        proc["p"].wait(timeout=60)
        import hub_editors
        hub_editors.release_stage(self.home, "laptop", self.repo, by=hub_git._landing_by(stage), hub=self.hub)

    def test_bundle_uses_laptop_when_mac_is_closed_and_keeps_landed_on_no_unity(self):
        self._mac_status(["EDITOR_NOT_RUNNING"])
        tree, branch = hub_git.tree_of(self.home, self.repo, "game/m", 10)
        self.assertIsNone(hub_git.make_tree(self.repo, tree, branch, self.landed_sha, None, "game/m#10"))
        (Path(tree) / "Assets" / "B1.cs").write_text("class B1 {}\n")
        subprocess.check_call(["git", "-C", str(tree), "add", "Assets/B1.cs"])
        subprocess.check_call(["git", "-C", str(tree), "commit", "-m", "b1\n\nTicket: game/m/010"])
        sha10 = subprocess.check_output(["git", "-C", str(tree), "rev-parse", "HEAD"], text=True).strip()
        (Path(tree) / "Assets" / "B2.cs").write_text("class B2 {}\n")
        subprocess.check_call(["git", "-C", str(tree), "add", "Assets/B2.cs"])
        subprocess.check_call(["git", "-C", str(tree), "commit", "-m", "b2\n\nTicket: game/m/011"])
        sha11 = subprocess.check_output(["git", "-C", str(tree), "rev-parse", "HEAD"], text=True).strip()
        for num in (10, 11):
            (self.folder / f"{num}.md").write_text(
                f"## In plain words\n\nAdded B{num}.\n\n## Play checks\n\n"
                f"1. B{num} works\n- **Command**: `tools/play`\n- **Minutes**: 1\n")
        t10 = {"num": 10, "map": "game/m", "title": "B10", "repo": str(self.repo), "paths": [],
               "done_when": "1. In Play: B10 works", "checks": ["after-landing: python3 .sb/checks-compile.py"]}
        t11 = {"num": 11, "map": "game/m", "title": "B11", "repo": str(self.repo), "paths": [],
               "done_when": "1. In Play: B11 works", "checks": ["after-landing: python3 .sb/checks-compile.py"]}
        self.hub._fresh_tickets = lambda: [t10, t11]
        log_b = self.folder / "10.log"
        log_b.write_text("bundle done\n")
        b = {"name": "b-test", "keys": ["game/m#10", "game/m#11"], "done": []}
        item = {"key": "game/m#10", "kind": "ticket", "repo": str(self.repo), "state": "checking",
                "map": "game/m", "model": "sonnet", "runner": "claude", "base_sha": self.landed_sha,
                "log": str(log_b), "run": str(self.folder), "tree": str(tree), "branch": branch, "bundle": b}
        with self.hub._lock:
            self.hub._data["queue"]["items"].append(item)
        run = {"t": t10, "agent": "claude", "inst": {}, "base": self.landed_sha, "log": str(log_b),
               "folder": str(self.folder), "tree": str(tree), "branch": branch}
        self.kind.land_bundle(self.sup, item, run, b, [t10, t11], {"game/m#10": sha10, "game/m#11": sha11},
                              False, None, False)
        with self.hub._lock:
            cur = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#10"))
        self.assertEqual(cur["state"], "running")
        self.assertEqual(cur["integrate"]["device"], "laptop")
        self.assertIn("editor-run", self.briefs[-1])
        self.assertIn("editor-fetch", self.briefs[-1])
        self.assertIn("laptop", self.briefs[-1])
        self.assertIn("after:" + sha11, self.log_file.read_text().splitlines())
        proc = self.sup.procs.pop("game/m#10")
        proc["p"].wait(timeout=60)

        # If remote integrator reports `no unity`, bundle stays landed (not reverted) and retries without setting unity_down.
        (self.folder / "10-integrate.md").write_text("## In plain words\n\nLost laptop.\n\nVERDICT: no unity\n")
        self.kind.bundle_stage_ended(self.sup, cur, proc, False)
        with self.hub._lock:
            cur2 = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#10"))
            locks_mid = dict(self.hub._data["locks"])
        self.assertEqual(cur2["state"], "recheck")
        self.assertTrue(cur2.get("integrate"))
        self.assertIsNone(self.kind.record(self.hub, self.repo))
        self.assertEqual(self._git("rev-parse", "HEAD"), sha11)  # NOT reverted!
        self.assertNotIn(self.lock + "@laptop", locks_mid)  # laptop lock released

        # Retry the landed bundle stage via retry_bundle_stage; integrator succeeds on laptop and both tickets fan out landed.
        self.kind.retry_bundle_stage(self.sup, cur2, run)
        with self.hub._lock:
            cur3 = dict(next(i for i in self.hub._data["queue"]["items"] if i["key"] == "game/m#10"))
        self.assertEqual(cur3["state"], "running")
        self.assertEqual(cur3["integrate"]["device"], "laptop")
        proc2 = self.sup.procs.pop("game/m#10")
        proc2["p"].wait(timeout=60)
        (self.folder / "10-integrate.md").write_text(
            "## In plain words\n\nPlayed both on laptop.\n\n"
            "## game/m/010\n\nVERDICT: works\n\n## game/m/011\n\nVERDICT: works\n")
        self.kind.bundle_stage_ended(self.sup, cur3, proc2, False)
        with self.hub._lock:
            by_key = {i["key"]: i for i in self.hub._data["queue"]["items"]}
            locks_end = dict(self.hub._data["locks"])
        self.assertEqual(by_key["game/m#10"]["state"], "landed")
        self.assertEqual(by_key["game/m#11"]["state"], "landed")
        self.assertEqual(by_key["game/m#10"]["played"]["device"], "laptop")
        self.assertEqual(by_key["game/m#11"]["played"]["device"], "laptop")
        self.assertEqual(locks_end, {})


if __name__ == "__main__":
    unittest.main()
