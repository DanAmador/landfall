"""The hub's own turn in a Unity stage (hub_play): it compiles, commits Unity's .meta files and plays the worker's plain
Play checks with no agent; one starts only for what failed or cannot be read. Same harness as test_hub_unity_stage."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_hub_runner import TEMPLATES, git
import test_hub_unity_stage as stage_tests
import hub_editors
import hub_events
import hub_play

COMPILE = """#!/bin/sh
echo compile >> "$(git rev-parse --git-dir)/turns"
for f in $(git ls-files 'one/*.txt'); do [ -f "$f.meta" ] || echo guid > "$f.meta"; done
[ ! -f broken.flag ] || { echo "one/a.cs(1,1): error CS1002: ; expected"; exit 1; }
echo clean
"""
PLAY = """#!/bin/sh
echo "play $*" >> "$(git rev-parse --git-dir)/turns"
for a in "$@"; do case "$a" in "capture game_view"*) [ "$1" = blind ] || { mkdir -p Logs; echo png > "${a##* }"; };; esac; done
case "$1" in fail) echo "BAD 3 m"; exit 0;; away) echo "no Editor"; exit 2;;
  bake) echo new > baked.txt;; /*) cat "$1"; exit 0;; esac
echo "$1 PASS-A 2.5 m"; echo "PASS-B"
"""


def tearDownModule():
    for t in TEMPLATES.values():
        t.cleanup()
    TEMPLATES.clear()


def check(n, command="`tools/play go`", prints="PASS-A", covers="1", minutes=1):
    return ("{}. Check {}.\n   - **Command**: {}\n   - **Expect**: 2 to 3 m\n   - **Prints**: `{}`\n   - **Covers**: {}\n"
            "   - **Minutes**: {}".format(n, n, command, prints, covers, minutes))


class Turns(stage_tests.UnityStageTest):
    """A ticket of a Unity repo that has `tools/compile`, from its worker to its end, through the real processes."""

    def setUp(self):
        super().setUp()
        (self.repo / "tools").mkdir()
        for name, text in (("compile", COMPILE), ("play", PLAY)):
            (self.repo / "tools" / name).write_text(text)
            (self.repo / "tools" / name).chmod(0o755)
        (self.repo / ".gitignore").write_text("broken.flag\nLogs/\n")
        git(self.repo, "add", "tools", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "tools")
        self.sb("set", "repo/one", "001", "done_when=1. In Play: it jumps.", "--no-sync")

    def lands(self, *checks, state="done"):
        os.environ["FAKE_REPORT"] = "## In plain words\n\nIt jumps.\n\n## Play checks\n\n{}\n\n## Files\n\nnone\n".format(
            "\n\n".join(checks))
        self.only(1)
        self.until(lambda: self.state_of("repo/one#1") == state)
        self.assertEqual(self.hub.state()["locks"], {})
        return self.items()["repo/one#1"]

    def turns(self):
        f = self.repo / ".git" / "turns"
        return f.read_text().splitlines() if f.exists() else []

    def folder(self):
        return Path(self.items()["repo/one#1"]["run"])


for name in [n for n in dir(Turns) if n.startswith("test")]:  # the base class's own tests run in its own file
    setattr(Turns, name, None)


class HubPlaysTest(Turns):
    def test_plain_checks_need_no_agent(self):
        before = git(self.repo, "rev-parse", "HEAD")
        item = self.lands(check(1), check(2, "as check 1", "PASS-B"))
        self.assertEqual(self.stages(), [])  # no integrator ran
        self.assertEqual(self.turns(), ["compile", "play go"])  # one compile, and the shared run played once
        self.assertEqual(self.compiles(), [])  # the hub trusts that compile, the .meta commit on top included
        self.assertEqual(item["played"]["by"], "hub")
        self.assertEqual(item["played"]["sha"], git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(git(self.repo, "log", "--format=%s", before + "..HEAD").splitlines(),
                         ["fix(integrate): add the meta files Unity made", "feat: work"])
        self.assertIn("Ticket: repo/one/001", git(self.repo, "log", "-1", "--format=%B"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        report = (self.folder() / "1-integrate.md").read_text()
        self.assertIn("PASS-A 2.5 m", report)
        self.assertEqual(hub_undo_verdict(report), "works")
        self.assertEqual([s["kind"] for s in item["sessions"] if s["kind"] == "integrator"], [])
        self.assertIn("hub play ended", [e["step"] for e in hub_events.read(self.hub.home, "repo/one#1")])

    def test_the_owners_unsaved_work_in_the_main_folder_asks_for_no_agent(self):  # sk4te/play-notes#2632
        mat = self.repo / "Packages" / "x" / "stone.mat"
        mat.parent.mkdir(parents=True)
        mat.write_text("a\n")
        git(self.repo, "add", "Packages")
        git(self.repo, "commit", "-q", "-m", "a material")
        mat.write_text("the owner's edit\n")
        item = self.lands(check(1))
        self.assertEqual((self.stages(), self.turns()), ([], ["compile", "play go"]))
        self.assertEqual(item["played"]["by"], "hub")
        self.assertEqual(len(self.compiles()), 1)  # that compile is not kept for the commit: the hub's own runs after it
        self.assertEqual(mat.read_text(), "the owner's edit\n")

    def test_a_picture_a_check_takes_is_kept_for_the_review_and_needs_no_agent(self):
        shot = "`tools/play {} --command 'capture game_view --output-path Logs/menu.png'`"
        (self.repo / "Logs").mkdir()
        (self.repo / "Logs" / "old.png").write_text("last week's")
        os.utime(self.repo / "Logs" / "old.png", (1, 1))
        item = self.lands(check(1, shot.format("go")) + "\n   - **Probe**: see `Logs/old.png`")
        self.assertEqual((self.stages(), item["played"]["by"]), ([], "hub"))
        kept = self.folder() / "1-media" / "menu.png"
        self.assertEqual(kept.read_text(), "png\n")
        self.assertFalse((self.folder() / "1-media" / "old.png").exists())  # this run did not take it
        self.assertIn("- {}".format(kept), (self.folder() / "1-integrate.md").read_text())
        self.assertIn("nobody has looked at them, so open each", (self.folder() / "1.md").read_text())  # what the review reads

    def test_a_picture_that_was_not_saved_fails_its_check(self):
        self.lands(check(1, "`tools/play blind --command 'capture game_view --output-path Logs/menu.png'`"))
        self.assertEqual(len(self.stages()), 1)
        brief = [l["brief"] for l in self.launched if l["brief"].startswith("# Bring ")][0]
        self.assertIn("it saved no picture as menu.png", brief)

    def test_a_compile_that_judged_nothing_is_an_agents(self):
        compile_ = self.repo / "tools" / "compile"
        compile_.write_text(COMPILE.replace("echo clean", "echo 'NOT JUDGED: the Editor was busy'"))
        git(self.repo, "commit", "-qam", "busy")
        self.lands(check(1))
        self.assertEqual(len(self.stages()), 1)

    def test_an_agent_gets_only_what_failed_with_what_it_printed(self):
        item = self.lands(check(1), check(2, "`tools/play fail`", "PASS-C", covers=""))
        [stage] = self.stages()
        brief = [l["brief"] for l in self.launched if l["brief"].startswith("# Bring ")][0]
        did = brief.split("### What the hub already did in this Editor")[1]
        self.assertIn("so skip step 1's compile", did)
        self.assertIn("- 1. Check 1.", did)
        self.assertIn("This check failed (exit 0): **2. Check 2.**", did)
        self.assertIn("BAD 3 m", did)
        self.assertEqual(stage["locks"][self.lock]["by"], "sb-hub landing repo/one#1")
        self.assertEqual(item["played"]["by"], "integrator")

    def test_code_that_does_not_compile_goes_to_an_agent_with_the_errors(self):
        (self.repo / "broken.flag").write_text("")
        self.lands(check(1))
        self.assertEqual(self.turns(), ["compile"])  # nothing is played on code that does not build
        brief = [l["brief"] for l in self.launched if l["brief"].startswith("# Bring ")][0]
        self.assertIn("error CS1002: ; expected", brief.split("### What the hub already did")[1])

    def test_a_line_no_check_covers_is_an_agents(self):
        self.lands(check(1, covers=""))
        self.assertEqual(len(self.stages()), 1)
        brief = [l["brief"] for l in self.launched if l["brief"].startswith("# Bring ")][0]
        self.assertIn("No passed check says it covers In Play line 1", brief)

    def test_a_file_a_check_makes_is_an_agents_to_look_at(self):
        self.lands(check(1, "`tools/play bake`"))
        self.assertEqual(len(self.stages()), 1)
        brief = [l["brief"] for l in self.launched if l["brief"].startswith("# Bring ")][0]
        self.assertIn("leave the rest as it is: baked.txt", brief)

    def test_what_the_worker_asks_beside_its_checks_is_an_agents(self):
        self.lands(check(1), "By eye: the shield looks round.")
        self.assertEqual((len(self.stages()), self.turns()[:2]), (1, ["compile", "play go"]))

    def test_with_nothing_the_hub_can_play_an_agent_starts_at_once(self):
        self.lands(check(1, "`tools/play a && tools/play b`"))
        self.assertEqual((len(self.stages()), self.turns()), (1, []))

    def test_an_editor_that_takes_nothing_is_asked_twice_and_left_to_an_agent(self):
        with mock.patch.dict(os.environ, SB_HUB_PLAY_AGAIN="0.01"):
            self.lands(check(1, "`tools/play away`"), check(2, minutes=3))
        self.assertEqual(self.turns(), ["compile", "play away", "play away"])  # and nothing more is sent to it
        self.assertEqual(len(self.stages()), 1)

    def test_a_stop_during_its_turn_backs_the_work_out(self):
        play = self.repo / "tools" / "play"
        play.write_text("#!/bin/sh\nsleep 30\n")
        git(self.repo, "commit", "-qam", "slow")
        before = git(self.repo, "rev-parse", "HEAD")
        os.environ["FAKE_REPORT"] = "## Play checks\n\n" + check(1) + "\n"
        self.only(1)
        self.until(lambda: str(self.items()["repo/one#1"].get("note")).startswith(hub_events.HUB_PLAYS))
        pid = self.items()["repo/one#1"]["pid"]
        self.hub.stop_item("repo/one#1") if hasattr(self.hub, "stop_item") else self.sup._update(
            "repo/one#1", stop_asked={"at": self.hub.now(), "reason": "not now", "by": "owner"})
        self.until(lambda: self.state_of("repo/one#1") in ("skipped", "failed"))
        self.assertEqual(git(self.repo, "diff", "--stat", before, "HEAD"), "")
        self.assertEqual(self.hub.state()["locks"], {})
        self.assertRaises(ProcessLookupError, os.kill, pid, 0)


class PassTest(stage_tests.SupCase):
    def test_a_pass_an_agent_takes_over_is_still_a_pass_and_keeps_its_tickets_commit(self):
        own, head = "a" * 40, "b" * 40
        stage = {"key": "game/m#1", "repo": str(self.repo), "before": head, "sha": head, "only": True, "hub_plays": True,
                 "tree": None, "branch": "", "folder": str(self.root), "log": str(self.root / "l")}
        item = {**self.hub._item("game/m#1"), "state": "running", "repo": str(self.repo), "integrate": stage, "commit": own,
                "integrate_only": True, "run": str(self.root), "base_sha": head}
        self.hub._data["queue"]["items"].append(item)
        run = {"t": {"map": "game/m", "num": 1, "repo": str(self.repo), "title": "x"}, "base": head, "log": str(self.root / "l"), "start": 0,
               "agent": "a", "p": mock.Mock(returncode=3)}
        with mock.patch.object(self.sup, "_apply") as applied, mock.patch.object(self.sup, "_add_spend"), \
                mock.patch("hub_undo.tidy_stage"):
            self.sup._finish(dict(item), run, False)
        res = applied.call_args[0][1]
        self.assertEqual((res["state"], res["commit"], res["integrate"]["hub_played"]), ("integrate", own, True))
        now = self.hub._data["queue"]["items"][0]
        self.assertEqual((now.get("integrate"), now.get("integrate_only")), (None, True))


class RunTest(unittest.TestCase):
    def test_a_command_past_its_time_leaves_play_first_and_nothing_it_started_is_left(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "p").write_text("#!/bin/bash\ntrap 'echo left Play >> done' EXIT\nsleep 60\n")
            (Path(d) / "p").chmod(0o755)
            began = time.monotonic()
            code, out = hub_play.run([str(Path(d) / "p")], d, 1)
            self.assertLess(time.monotonic() - began, 10)
            self.assertEqual((code, (Path(d) / "done").read_text()), (hub_play.TIMED_OUT, "left Play\n"))
            self.assertIn("stopped after 1 s", out)


def hub_undo_verdict(text):
    import hub_undo
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "r.md"
        f.write_text(text)
        return hub_undo.stage_verdict(f)


class ReadTest(unittest.TestCase):
    """Which checks are plain, and what travels with them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.runs = self.root / "game", self.root / "Second Brain" / "runs"
        (self.repo / "tools").mkdir(parents=True)
        self.runs.mkdir(parents=True)
        (self.repo / "tools" / "play").write_text(PLAY)
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "-m", "x")
        self.probe = self.runs / "1-probe.cs"
        self.probe.write_text("return 1;")

    def plain(self, *checks, here=True, stays=()):
        return [c and c.args for _, c in hub_editors.plain_checks(
            str(self.repo), "HEAD", "\n\n".join(checks), stays, str(self.runs), here=here)]

    def test_a_probe_in_the_run_folder_may_be_named_in_full(self):
        one = check(1, '`tools/play --settle 2 "{}"`'.format(self.probe))
        want = [["tools/play", "--settle", "2", str(self.probe)]]
        self.assertEqual(self.plain(one), want)
        self.assertEqual(self.plain(one, here=False), want)
        self.assertEqual(list(hub_editors.probes_of(want[0])), ["3"])
        self.probe.write_text('File.ReadAllText("/Users/me/x")')
        self.assertEqual((self.plain(one, here=False), self.plain(one)), ([None], want))  # it reads a file of this Mac
        outside = self.root / "secret.cs"
        outside.write_text("x")
        (self.runs / "link.cs").symlink_to(outside)
        for bad in (outside, self.runs / "link.cs", self.runs / "missing.cs", self.runs / ".." / ".." / "secret.cs"):
            self.assertEqual(self.plain(check(1, '`tools/play "{}"`'.format(bad))), [None], bad)

    def test_the_projects_own_unity_commands_play_here_only(self):
        self.assertEqual(self.plain(check(1, "`unity command sk4te_rope_check --timeout 60`")),
                         [["unity", "command", "sk4te_rope_check", "--timeout", "60"]])
        self.assertEqual(self.plain(check(1, "`unity command sk4te_rope_check`"), here=False), [None])
        for bad in ("unity command test run", "unity command eval x", "unity test", "rm -rf x", "bash x.sh"):
            self.assertEqual(self.plain(check(1, "`{}`".format(bad))), [None], bad)

    def test_a_check_may_begin_with_its_command_on_the_numbers_own_line(self):  # sk4te/play-notes#2637
        rest = "\n   - **Expect**: lines\n   - **Prints**: `P`"
        for head in ("1. - **Command**: `tools/play go`", "1. **Command:** `tools/play go`", "1) **Command** `tools/play go`"):
            self.assertEqual(self.plain(head + rest), [["tools/play", "go"]], head)
        self.assertEqual(self.plain("1. - **Command**: `tools/play go`" + rest, "2. - **Command**: as check 1" + rest),
                         [["tools/play", "go"]] * 2)
        self.assertEqual(self.plain("1. Not 2. **Command**: `tools/play go`" + rest), [None])  # a number inside the words

    def test_a_check_may_be_another_ones_run_or_a_block(self):
        block = "3. C\n   - **Command**:\n   ```sh\n   tools/play --x \\\n     go\n   ```\n   - **Prints**: `P`"
        got = self.plain(check(1), check(2, "as 1 (same run)."), block, check(4, "the run of check 3."), check(5, "as check 9"))
        self.assertEqual(got, [["tools/play", "go"], ["tools/play", "go"], ["tools/play", "--x", "go"],
                               ["tools/play", "--x", "go"], None])

    def test_it_must_say_what_it_prints(self):
        self.assertEqual(self.plain("1. A\n- **Command**: `tools/play go`"), [None])

    def test_only_playing_and_looking_runs_with_nobody_watching(self):
        for name in ("itch", "level"):
            (self.repo / "tools" / name).write_text(PLAY)
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "-m", "more")
        for bad in ("tools/itch --demo judges --no-build", "tools/level --op write", "unity command sk4te_build --demo x",
                    "unity command sb_tests --filter x", "unity command sk4te_level_bakes --op keep",
                    "tools/play --command 'sk4te_build --profile Mac'", "tools/play --command=sb_tests", "tools/play --ignore-lock go",
                    "tools/play -o/Users/me/x"):
            for here in (True, False):
                self.assertEqual(self.plain(check(1, "`{}`".format(bad)), here=here), [None], bad)
        self.assertEqual(self.plain(check(1, "`tools/play --command 'sk4te_look_check --all'`")),
                         [["tools/play", "--command", "sk4te_look_check --all"]])

    def test_a_play_session_may_wait_for_a_moment_but_not_act_on_it(self):
        when = 'job wait --condition {"member":"UnityEngine.Time.time","op":"greaterThan","value":265}'
        for inner in (when, when + " --timeout 60"):
            for here in (True, False):
                self.assertEqual(self.plain(check(1, "`tools/play go --command '{}'`".format(inner)), here=here),
                                 [["tools/play", "go", "--command", inner]])
        for bad in (when + ' --on-met {"pause":true}', when + ' --on-met={"pause":true}', when + " --async true", "job batch --condition x",
                    "job wait_cancel --condition x", "job", "job\twait --condition x --on-met y"):
            self.assertEqual(self.plain(check(1, "`tools/play go --command '{}'`".format(bad))), [None], bad)
        self.assertEqual(self.plain(check(1, "`tools/play go --command '{}' --command sk4te_build`".format(when))), [None])
        self.assertEqual(self.plain(check(1, "`unity command {}`".format(when.split(" {")[0] + " x"))), [None])  # only in its own Play

    def test_another_ones_run_with_a_difference_is_not_its_run(self):
        self.assertEqual(self.plain(check(1), check(2, "as check 1, but with a Bat in hand"), check(3, "same as 1 with two players"),
                                    check(4, "as check 1, same run"))[1:], [None, None, ["tools/play", "go"]])

    def test_a_shared_run_has_the_time_of_its_longest_check(self):
        got = hub_editors.plain_checks(str(self.repo), "HEAD", check(1, minutes=5) + "\n\n" + check(2, "as check 1", minutes=0), ())
        self.assertEqual([c.timeout for _, c in got], [630, 630])

    def test_what_a_run_prints_is_read_as_whole_words_and_a_fail_beside_it_counts(self):
        def says(out, expected="PASS-12"):
            return hub_editors.prints_in_output(out, ["tools/play"], expected)
        self.assertTrue(says("x: PASS-12, 3 m"))
        self.assertFalse(says("PASS-12B 3 m"))
        self.assertFalse(says("PASS-12 3 m\n  FAIL B 9 m"))
        self.assertTrue(says("hits: 0 FAIL", "0 FAIL"))
        self.assertTrue(says("ok   A. 3", "ok   A."))

    def test_what_a_probe_returned_is_json_with_its_line_breaks_written_out(self):  # sk4te/play-notes#2651
        def says(out):
            return hub_editors.prints_in_output(out, ["tools/play"], '51 "all" OK')
        self.assertTrue(says('{"result": "a 3 m\\n51 \\"all\\" OK"}'))
        self.assertFalse(says('{"result": "51 \\"all\\" OK\\nFAIL b 9 m"}'))  # the line break hid this one too

    def test_words_behind_the_text_it_prints_are_no_second_text(self):  # sk4te/play-notes#2633, #2642, #2645
        def prints(said):
            return hub_editors.prints_of("1. A\n   - **Command**: `tools/play go`\n   - **Prints**: {}\n   - **Covers**: 1".format(said))
        for said in ("`REST OK`", "`REST OK` when all three hold, `REST FAIL` otherwise", "`REST OK` (then the numbers)",
                     "`REST OK`, and `FAIL: why` when one is out"):
            self.assertEqual(prints(said), "REST OK", said)
        for said in ("`A` or `B`", "`A`, then `B`", "`A` and the picture shows a rope", "`A` and the rope holds", "`A`, judged by eye", "`FAIL` when wrong",
                     "0 failures", "`A`; `B` too"):
            self.assertEqual(prints(said), "", said)

    def test_a_picture_of_the_game_may_be_taken_here_and_nothing_else_written(self):
        shot = "capture game_view --source camera --width 1920 --height 1080 --output-path /tmp/2641-menu.png"
        go = "`tools/play go --command '{}'`"
        self.assertEqual(self.plain(check(1, go.format(shot))), [["tools/play", "go", "--command", shot]])
        self.assertEqual(self.plain(check(1, go.format(shot)), here=False), [None])  # the picture would stay there
        for bad in ("capture game_view --output-path /tmp/../Users/x.png", "capture game_view --output-path Assets/x.png",
                    "capture game_view --output-path /tmp/x.cs", "capture game_view --output-path /tmp/a.png --exec y", "capture scene_view"):
            self.assertEqual(self.plain(check(1, go.format(bad))), [None], bad)

    def test_only_the_run_folders_files_travel_with_a_stages_command(self):  # sk4te/play-notes#2646
        args = ["tools/play", str(self.probe), str(self.repo / "tools" / "play"), "/etc/hosts"]
        self.assertEqual(list(hub_editors.probes_of(args, str(self.runs))), ["1"])
        self.assertEqual(hub_editors.probes_of(args, ""), {})

    def test_a_worker_who_says_more_than_numbers_covers_nothing(self):
        for said in ("1, 2 (3 is by eye)", "1, not 2", "1 (at least 8 of 10 tries)"):
            self.assertEqual(hub_editors.covers(check(1, covers=said)), set(), said)
        for said, want in (("1 and 2", {1, 2}), ("lines 1, 2 and 4.", {1, 2, 4}), ("In Play 2", {2})):
            self.assertEqual(hub_editors.covers(check(1, covers=said)), want, said)

    def test_what_stands_beside_the_checks_and_asks_for_more(self):
        self.assertEqual(hub_editors.asks_more("Two probes, both compiled.\n\n" + check(1) + "\n\nAlso run `unity command a_check`: 0."),
                         ["Also run `unity command a_check`: 0."])
        note = "Both probes were compiled inside a throwaway class with `tools/compile-here` (exit 0). They have not been run."
        self.assertEqual(hub_editors.asks_more(note + "\n\n" + check(1)), [])  # sk4te/play-notes#2639: it tells, it asks nothing
        for asks in ("Then run `tools/compile-maps`.", "By hand: open the menu; every row shows.", "Compile, then `tools/play go`."):
            self.assertEqual(hub_editors.asks_more(check(1) + "\n\n" + asks), [asks])

    def test_lines_covered(self):
        self.assertEqual(hub_editors.covers(check(1, covers="1, 3 to 5")), {1, 3, 4, 5})
        self.assertEqual(hub_editors.covers(check(1, covers="none")), set())


if __name__ == "__main__":
    unittest.main()
