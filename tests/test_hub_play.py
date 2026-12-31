"""The hub's own turn in a Unity stage (hub_play): it compiles, commits Unity's .meta files and plays the worker's plain
Play checks with no agent; one starts only for what failed or cannot be read. Same harness as test_hub_unity_stage."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_hub_runner import TEMPLATES, git
import test_hub_unity_stage as stage_tests
import hub_editors
import hub_events

COMPILE = """#!/bin/sh
echo compile >> "$(git rev-parse --git-dir)/turns"
for f in $(git ls-files 'one/*.txt'); do [ -f "$f.meta" ] || echo guid > "$f.meta"; done
[ ! -f broken.flag ] || { echo "one/a.cs(1,1): error CS1002: ; expected"; exit 1; }
echo clean
"""
PLAY = """#!/bin/sh
echo "play $*" >> "$(git rev-parse --git-dir)/turns"
case "$1" in fail) echo "BAD 3 m"; exit 0;; away) echo "no Editor"; exit 2;; /*) cat "$1"; exit 0;; esac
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
        (self.repo / ".gitignore").write_text("broken.flag\n")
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

    def test_a_check_may_be_another_ones_run_or_a_block(self):
        block = "3. C\n   - **Command**:\n   ```sh\n   tools/play --x \\\n     go\n   ```\n   - **Prints**: `P`"
        got = self.plain(check(1), check(2, "as 1 (same run)."), block, check(4, "the run of check 3."), check(5, "as check 9"))
        self.assertEqual(got, [["tools/play", "go"], ["tools/play", "go"], ["tools/play", "--x", "go"],
                               ["tools/play", "--x", "go"], None])

    def test_it_must_say_what_it_prints(self):
        self.assertEqual(self.plain("1. A\n- **Command**: `tools/play go`"), [None])

    def test_lines_covered(self):
        self.assertEqual(hub_editors.covers(check(1, covers="1, 3 to 5")), {1, 3, 4, 5})
        self.assertEqual(hub_editors.covers(check(1, covers="none")), set())


if __name__ == "__main__":
    unittest.main()
