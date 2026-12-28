"""A ticket that runs on another computer (hub_relay.py here, relay_worker.py there): the whole run over a real
connection to a stand-in for that computer, a Python on this one with a home folder of its own and no SSH."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "sb" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hub_devices  # noqa: E402
import hub_git  # noqa: E402
import hub_relay  # noqa: E402
import hub_run  # noqa: E402
import hub_unity  # noqa: E402
import hub_usage  # noqa: E402
import relay_vault  # noqa: E402
import relay_worker  # noqa: E402
import sbhub  # noqa: E402
from helpers import VaultCase  # noqa: E402
from light_hub import LightCase  # noqa: E402
from test_hub_runner import RunnerCase, go, tearDownModule  # noqa: E402,F401

LONG = 180  # seconds before a wait is a failure: at load 30 one run took over 60 s; one that works ends at once
THERE = [sys.executable, "-c", hub_relay.BOOT.split('"')[1]]  # what ssh runs over there, without ssh

# the worker over there: does what WORKER (a Python line) says, in its worktree, told its brief on stdin
CLAUDE = """#!{python}
import json, os, pathlib, subprocess, sys, time
brief = sys.stdin.read()
run = pathlib.Path(os.environ["SB_HUB_RUN"])
def sh(*a): subprocess.run(a, check=True, stdout=subprocess.DEVNULL)
print(json.dumps({{"type": "assistant", "cwd": os.getcwd(), "argv": sys.argv[1:], "brief": brief}}), flush=True)
exec(os.environ["WORKER"])
"""


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class RelayCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, self.tree, self.folder = self.root / "repo", self.root / "trees" / "map-7", self.root / "run"
        self.folder.mkdir()
        sh("git", "init", "-q", "-b", "main", str(self.repo))
        for k, v in (("user.name", "Owner"), ("user.email", "owner@example.com")):
            sh("git", "config", k, v, cwd=self.repo)
        (self.repo / "a.txt").write_text("one\n")
        (self.repo / "win.txt").write_bytes(b"crlf\r\n")
        (self.repo / "run.sh").write_text("true\n")
        (self.repo / "run.sh").chmod(0o755)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "base", cwd=self.repo)
        sh("git", "worktree", "add", "-q", "-b", "sb/map-7", str(self.tree), cwd=self.repo)
        claude = self.root / "claude"
        claude.write_text(CLAUDE.format(python=sys.executable))
        claude.chmod(0o755)
        self.said = self.root / "said.py"  # sbmap's stand-in here: keeps the commands it is given
        self.said.write_text("import json, os, sys, time\ntime.sleep(3 if 'SLOW' in os.environ else 0)\nopen({!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n".format(
            str(self.root / "said.txt")))
        self.vault = self.root / "My Vault"
        (self.vault / "wiki").mkdir(parents=True)
        (self.vault / "wiki" / "ü note.md").write_text("Grüße from the Mac\n", encoding="utf-8")
        (self.vault / "wiki" / "a.png").write_bytes(b"\x89PNG\r\n\x00")
        (self.vault / "wiki" / "b").mkdir()
        (self.vault / "wayfinder").mkdir()
        (self.vault / "wiki" / "b" / "a.png").write_bytes(b"other")
        self.env = {**os.environ, "SB_RELAY_CLAUDE": str(claude), "OWNER_TOKEN": "hidden"}
        self.home = self.root / "there"

    def job(self, brief="Build it.", command=THERE, base=None, machine=None, env=None):
        machine = {**(machine or {"name": "laptop", "host": "me@laptop"}), "command": command, "home": str(self.home)}
        return hub_relay.job_command(machine, brief, self.tree, ["-p", "--model", "sonnet"], "Bash",
                                     {"SB_HUB_RUN": str(self.folder), "SB_HUB_AGENT": "repo/map#7", **(env or {})},
                                     self.folder / "7.log", [7], ["repo/map#7"], [sys.executable, str(self.said)], self.vault, base)

    def go(self, worker, brief="Build it."):
        """(exit code, the log) of one run whose worker does `worker`."""
        with open(self.folder / "7.log", "wb") as log:
            code = subprocess.run(self.job(brief), stdout=log, stderr=log, env={**self.env, "WORKER": worker},
                                  timeout=LONG).returncode
        return code, (self.folder / "7.log").read_text()

    def test_a_unity_projects_worker_there_is_refused_unity_by_the_guard(self):
        env: dict[str, str] = {}
        hub_unity.UnityKind.worker_brief(None, {}, env)  # what the hub sets for a Unity project's ticket
        self.env.pop("SB_HUB_UNITY", None)
        worker = """
hook = json.load(open(sys.argv[sys.argv.index("--settings") + 1]))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
for line in ("unity command editor status", "unity.exe command editor play", "'C:\\\\Unity\\\\Unity.exe' -batchmode"):
    r = subprocess.run(hook, shell=True, input=json.dumps({"tool_name": "Bash", "tool_input": {"command": line}, "cwd": os.getcwd()}),
                       capture_output=True, text=True)
    said = json.loads(r.stdout or "{}").get("hookSpecificOutput", {})
    assert said.get("permissionDecision") == "deny" and "is refused for a ticket worker" in said["permissionDecisionReason"], (line, r.stdout, r.stderr)
"""
        with open(self.folder / "7.log", "wb") as log:
            code = subprocess.run(self.job(env=env), stdout=log, stderr=log, env={**self.env, "WORKER": worker},
                                  timeout=LONG).returncode
        self.assertEqual(code, 0, (self.folder / "7.log").read_text())

    def test_a_run_there_is_told_the_recorded_editor_folder_and_none_when_none_is_recorded(self):
        hub = self.root / "hub"
        hub.mkdir()
        hub_relay.config(hub).write_text(json.dumps({"laptop": {"host": "me@laptop", "repos": [str(self.repo)]}}))
        self.env.pop("SB_EDITOR_FOLDER", None)
        for folder in (None, "C:\\Dev\\sk4te"):
            if folder:
                hub_devices.set_editor(hub, "laptop", str(self.repo), folder)
            worker = "assert os.environ.get('SB_EDITOR_FOLDER') == {!r} and 'only for reading' in brief".format(folder)
            with open(self.folder / "7.log", "wb") as log:
                code = subprocess.run(self.job(machine=hub_relay.machine_for(hub, self.repo)), stdout=log, stderr=log,
                                      env={**self.env, "WORKER": worker}, timeout=LONG).returncode
            self.assertEqual(code, 0, (self.folder / "7.log").read_text())

    def head(self):
        return sh("git", "rev-parse", "HEAD", cwd=self.tree)

    def test_its_commits_unsaved_work_report_and_comment_come_back(self):
        base = self.head()
        (self.tree / "loose.txt").write_text("an earlier try's\n")  # unsaved here before the run: it goes along
        code, log = self.go("""
assert open("loose.txt").read() == "an earlier try's\\n" and os.access("run.sh", os.X_OK)
assert open("win.txt", "rb").read() == b"crlf\\r\\n"
assert "OWNER_TOKEN" not in os.environ and os.environ["SB_HUB_AGENT"] == "repo/map#7"
pathlib.Path("a.txt").write_text("two\\n"); sh("git", "commit", "-qm", "work", "a.txt")
os.unlink("loose.txt"); pathlib.Path("new.txt").write_text("not saved\\n")
(run / "7.md").write_text("## In plain words"); (run / "8.md").write_text("another ticket's")
(run / "7-media").mkdir(); (run / "7-media" / "a.png").write_bytes(b"\\x89PNG\\r\\n\\x1a")
i = brief.index("SBMAP "); tool = __import__("shlex").split(brief[i + 6:].splitlines()[0])
sh(*tool, "comment", "repo/map", "007", "--text", "R: kept")
assert subprocess.run([*tool, "comment", "repo/other", "001", "--text", "no"], capture_output=True).returncode == 2
""", "In {} write {}/7.md.\nSBMAP {} {}\n".format(self.tree, self.folder, sys.executable, self.said))
        self.assertEqual(code, 0, log)
        self.assertEqual(sh("git", "log", "--format=%s|%an|%ae", "{}..HEAD".format(base), cwd=self.tree),
                         "work|Owner|owner@example.com")
        self.assertEqual(sh("git", "branch", "--show-current", cwd=self.tree), "sb/map-7")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.tree), "?? new.txt")
        self.assertEqual((self.tree / "a.txt").read_text(), "two\n")
        self.assertEqual((self.folder / "7.md").read_text(), "## In plain words")
        self.assertEqual((self.folder / "7-media" / "a.png").read_bytes(), b"\x89PNG\r\n\x1a")
        self.assertFalse((self.folder / "8.md").exists())  # not this run's ticket
        self.assertEqual([json.loads(x) for x in (self.root / "said.txt").read_text().splitlines()],
                         [["comment", "repo/map", "007", "--text", "R: kept"]])
        self.assertNotIn(str(self.tree), json.loads(next(x for x in log.splitlines() if '"brief"' in x))["brief"])
        self.assertEqual(sh("git", "for-each-ref", "refs/sb", cwd=self.repo), "")
        for _ in range(20 * LONG):  # over there the ticket's folders go once all of it is here
            if not list((self.home / "trees").iterdir()):
                break
            time.sleep(0.05)
        self.assertEqual(list((self.home / "trees").iterdir()), [])

    def test_the_worker_reads_the_vault_live_while_it_runs(self):
        code, log = self.go("""
i = brief.index("SBMAP "); tool = __import__("shlex").split(brief[i + 6:].splitlines()[0])
def ask(*a): return subprocess.run([*tool, *a], capture_output=True, timeout=30)
note = brief.split("NOTE ")[1].splitlines()[0]
r = ask("vault", "cat", note); assert r.stdout.decode() == "Grüße from the Mac\\n", r
pathlib.Path(note).write_text("changed on the Mac meanwhile", encoding="utf-8")
assert ask("vault", "cat", "wiki/ü note.md").stdout == b"changed on the Mac meanwhile"
got = ask("vault", "get", "wiki/a.png").stdout.decode().strip(); assert pathlib.Path(got).read_bytes() == b"\\x89PNG\\r\\n\\x00"
r = ask("vault", "cat", "../run/7.log"); assert r.returncode == 2 and b"not in the vault" in r.stdout, r
pathlib.Path(tool[-1]).parent.joinpath("asks", "0.ask").write_text("[" * 100000)  # not one of its questions
other = ask("vault", "get", "wiki/b/a.png").stdout.decode().strip()
assert pathlib.Path(other).read_bytes() == b"other" and pathlib.Path(got).read_bytes() != b"other"
many = [subprocess.Popen([*tool, "vault", "ls", "wiki"], stdout=subprocess.PIPE) for _ in range(8)]
assert all("a.png" in p.communicate()[0].decode() for p in many)
(run / "7.md").write_text("read it all")
""", "SBMAP {} {}\nNOTE {}\n".format(sys.executable, self.said, self.vault / "wiki" / "ü note.md"))
        self.assertEqual((code, (self.folder / "7.md").exists()), (0, True), log)
        self.assertNotIn("relay-result-", log)  # the questions are not the worker's output

    def test_questions_left_by_a_worker_that_is_gone_do_not_hold_its_run(self):
        with mock.patch.dict(self.env, {"SLOW": "1"}):
            code, log = self.go("""
i = brief.index("SBMAP "); tool = __import__("shlex").split(brief[i + 6:].splitlines()[0])
for n in range(40): subprocess.Popen([*tool, "maps"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(4); (run / "7.md").write_text("done")
""", "SBMAP {} {}\n".format(sys.executable, self.said))
        self.assertEqual((code, (self.folder / "7.md").exists()), (0, True), log)
        self.assertLess(len((self.root / "said.txt").read_text().splitlines()), 30)  # of 40 asked: the rest is dropped

    def test_a_second_run_sends_only_what_is_new_and_a_run_that_does_nothing_changes_nothing(self):
        self.assertEqual(self.go("pass")[0], 0)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.tree), "")
        head = self.head()
        code, log = self.go("sys.exit(4)")
        self.assertEqual((code, self.head()), (4, head))  # the worker's own exit code
        self.assertIn("sending 0.0 MB to laptop", log)

    def test_work_is_not_put_over_a_worktree_that_changed_here_meanwhile(self):
        code, log = self.go("pathlib.Path({!r}).write_text('mine')\n"
                            "pathlib.Path('a.txt').write_text('theirs')".format(str(self.tree / "a.txt")))
        self.assertEqual(code, 1)
        self.assertIn("relay to laptop: ", log)
        self.assertIsNone(hub_relay.lost(log))
        self.assertEqual((self.tree / "a.txt").read_text(), "mine")

    def cut(self, worker, until):
        """Start a run whose worker does `worker` and sleeps, and end it here once `until()` holds."""
        pid = self.root / "pid"
        with open(self.folder / "7.log", "wb") as log:
            p = subprocess.Popen(self.job(), stdout=log, stderr=log, env={**self.env, "WORKER": (
                worker + "\npathlib.Path({!r}).write_text(str(os.getpid())); time.sleep(600)".format(str(pid)))})
        end = time.time() + LONG
        while not (pid.exists() and pid.read_text() and until()) and time.time() < end:
            time.sleep(0.05)
        worker = int(pid.read_text())
        pid.unlink()
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(LONG), 143)
        end = time.time() + LONG
        while sbhub.hub_agents._pid_exists(worker) and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(sbhub.hub_agents._pid_exists(worker))

    COMMIT = "pathlib.Path('a.txt').write_text('two'); sh('git', 'commit', '-qm', 'work', 'a.txt')\n"

    def test_a_run_cut_off_keeps_its_commits_here_and_the_next_goes_on_from_the_rest(self):
        base = self.head()
        self.cut(self.COMMIT + "time.sleep(4); pathlib.Path('half.txt').write_text('half')\n"
                 "(run / '7.md').write_text('early'); (run / '7-progress.md').write_text('so far')", lambda: self.head() != base)
        self.assertEqual((self.tree / "a.txt").read_text(), "two")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.tree), "")
        code, log = self.go("assert open('half.txt').read() == 'half' and 'was cut off here' in brief\n"
                            "assert not (run / '7.md').exists() and (run / '7-progress.md').read_text() == 'so far'\n"
                            "sh('git', 'add', 'half.txt'); sh('git', 'commit', '-qm', 'rest')")
        self.assertEqual(code, 0, log)
        self.assertEqual(sh("git", "log", "--format=%s", base + "..HEAD", cwd=self.tree).split(), ["rest", "work"])
        self.assertEqual(self.go("assert 'was cut off' not in brief")[0], 0)

    def test_work_cut_off_before_its_commit_came_here_is_gone_on_from(self):
        base = self.head()
        with mock.patch.object(relay_worker, "COMMIT_EVERY", 60):
            source = relay_worker.__file__
            slow = self.root / "scripts"
            shutil.copytree(Path(source).parent, slow / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(Path(source).parent.parent / "hooks", slow / "hooks")
            f = slow / "scripts" / "relay_worker.py"
            f.write_text(f.read_text().replace("COMMIT_EVERY = 3 ", "COMMIT_EVERY = 60 "))
            real = self.job
            self.job = lambda *a: [real()[0], str(slow / "scripts" / "hub_relay.py"), *real(*a)[2:]]
            self.cut(self.COMMIT, lambda: True)
            self.job = real
        self.assertEqual(self.head(), base)
        code, log = self.go("assert open('a.txt').read() == 'two'")
        self.assertEqual((code, sh("git", "log", "-1", "--format=%s", cwd=self.tree)), (0, "work"), log)

    def test_what_a_cut_off_run_left_is_not_given_to_a_worktree_made_afresh_or_changed_here(self):
        self.cut("pathlib.Path('half.txt').write_text('half')", lambda: True)
        (self.tree / "a.txt").write_text("the owner's")
        code, log = self.go("assert not os.path.exists('half.txt') and open('a.txt').read() == \"the owner's\"\n"
                            "said = brief.split('`git show ')[1].split('`')[0]\n"
                            "assert subprocess.check_output(['git', 'show', said + ':half.txt']) == b'half'")
        self.assertEqual(code, 0, log)
        self.cut("pathlib.Path('half.txt').write_text('half')", lambda: True)
        sh("git", "worktree", "remove", "--force", str(self.tree), cwd=self.repo)
        sh("git", "worktree", "add", "-q", str(self.tree), "sb/map-7", cwd=self.repo)
        self.assertEqual(self.go("assert not os.path.exists('half.txt') and 'cut off' not in brief")[0], 0)

    def test_the_owners_git_set_to_prune_does_not_take_what_was_left(self):
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="fetch.prune", GIT_CONFIG_VALUE_0="true")
        self.cut("pathlib.Path('half.txt').write_text('half')", lambda: True)
        self.go("pass")
        (self.tree / "more.txt").write_text("sent with a bundle")
        self.assertEqual(self.go("pass")[0], 0)
        bare = next((self.home / "repos").iterdir())
        self.assertTrue(sh("git", "for-each-ref", "refs/sb/left", cwd=bare))

    def test_a_file_git_cannot_take_does_not_hold_back_the_rest(self):
        code, log = self.go(self.COMMIT + "pathlib.Path('loose.txt').write_text('loose'); sh('git', 'init', 'inner')\n"
                            "(run / '7.md').write_text('report')")
        self.assertEqual((code, (self.folder / "7.md").read_text(), (self.tree / "loose.txt").read_text()), (0, "report", "loose"), log)
        self.assertEqual(sh("git", "log", "-1", "--format=%s", cwd=self.tree), "work")
        self.assertIn("inner", log)

    def test_pictures_come_back_by_any_name_and_another_file_is_named_and_kept_there(self):
        code, log = self.go("(run / '7-media').mkdir(); (run / '7-media' / 'shot (1), ü.png').write_text('x')\n"
                            "(run / '7-notes.md').write_text('kept'); (run / '8.md').write_text('not mine')")
        self.assertEqual((code, (self.folder / "7-media" / "shot (1), ü.png").exists()), (0, True), log)
        self.assertFalse((self.folder / "8.md").exists())
        self.assertIn("7-notes.md, 8.md", log)
        self.assertEqual([p.read_text() for p in self.home.glob("runs/*/7-notes.md")], ["kept"])

    def test_a_later_try_may_squash_an_earlier_commit_but_not_drop_the_tickets_base(self):
        base = self.head()
        self.assertEqual(self.go(self.COMMIT)[0], 0)
        squash = "pathlib.Path('a.txt').write_text('three'); sh('git', 'reset', '-q', '--soft', '{}'); sh('git', 'commit', '-qam', 'one')"
        real = self.job
        self.job = lambda *a: real(*a, base=base)
        code, log = self.go(squash.format("HEAD~1"))
        self.assertEqual((code, sh("git", "log", "--format=%s", cwd=self.tree).split()), (0, ["one", "base"]), log)
        code, log = self.go("sh('git', 'checkout', '-q', '--orphan', 'x'); sh('git', 'commit', '-qam', 'alone')")
        self.assertEqual(code, 1)
        self.assertIsNone(hub_relay.lost(log))

    def test_a_failed_connection_is_told_from_a_failed_run(self):
        real, down = self.job, "import sys; sys.stderr.write('ssh: Host is down\\n'); sys.exit(255)"
        self.job = lambda *a: real(*a, command=[sys.executable, "-c", down])
        self.assertEqual(hub_relay.lost(self.go("pass")[1]), ("ssh: Host is down", False))
        self.job = real
        self.assertIsNone(hub_relay.lost(self.go("sys.exit(1)")[1]))
        code, log = self.go("import signal; os.kill(int(subprocess.check_output(['ps', '-o', 'ppid=', '-p', str(os.getpid())])), signal.SIGKILL); time.sleep(1)")
        self.assertEqual((code, hub_relay.lost(log)[1]), (1, True), log)

    def test_two_first_tickets_of_a_project_may_make_its_copy_at_once(self):
        for n in range(6):
            home = self.root / "at-once-{}".format(n)
            ps = [subprocess.Popen([sys.executable, "-c", "import sys, relay_worker as w, pathlib; w.place(pathlib.Path(sys.argv[1]), {'repo': 'r'})", str(home)],
                                   cwd=Path(relay_worker.__file__).parent, stderr=subprocess.PIPE) for _ in range(3)]
            self.assertEqual([p.communicate()[1] for p in ps], [b""] * 3)
            self.assertEqual([p.name for p in (home / "repos").iterdir()], ["r.git"])

    def test_a_folder_that_is_no_worktree_is_left_alone_and_the_run_takes_the_next_name(self):
        self.assertEqual(self.go("pathlib.Path({!r}).write_text(os.getcwd())".format(str(self.root / "at")))[0], 0)
        first = Path((self.root / "at").read_text())
        while first.exists():
            time.sleep(0.05)
        first.mkdir()
        (first / "held.txt").write_text("x")
        self.assertEqual(self.go("pathlib.Path({!r}).write_text(os.getcwd())".format(str(self.root / "at")))[0], 0)
        self.assertEqual((self.root / "at").read_text(), str(first) + "-2")
        self.assertTrue((first / "held.txt").exists())

    def test_a_computer_without_claude_says_so(self):
        self.env["SB_RELAY_CLAUDE"] = ""
        self.env["PATH"] = os.path.dirname(shutil.which("git") or "") + ":/bin"
        with mock.patch.dict(os.environ, {"PATH": self.env["PATH"]}):
            if shutil.which("claude"):
                self.skipTest("claude sits beside git here")
        code, log = self.go("pass")
        self.assertEqual(code, 1)
        self.assertIn("`claude` is not installed on this computer", (hub_relay.lost(log) or ("",))[0])

    def test_what_cannot_travel_is_refused_before_anything_starts(self):
        (self.tree / ".gitattributes").write_text("*.psd filter=lfs diff=lfs\n")
        with self.assertRaisesRegex(ValueError, "Git LFS"):
            self.job()


class VaultTest(VaultCase):
    """What a worker on another computer may read and write of the vault, against the real sbmap."""

    def setUp(self):
        super().setUp()
        self.vault = self.vault.resolve()
        self.sb("init", "repo/map", "--title", "The map", "--why", "Because.", "--destination", "Done.", "--repo", str(ROOT))
        self.sb("new", "repo/map", "--title", "First", "--why", "It is first.", "--question", "Do it.",
                "--done-when", "1. Command: `python3 tests/test_hub_relay.py` passes", "--no-sync")
        self.num = next(int(p.name[:3]) for p in (self.vault / "wayfinder/repo/map/issues").glob("*.md"))
        self.write("wiki/repo/a.md", "one\nneedle here\n")
        self.write("Clippings/private.md", "needle, private")
        self.write("wayfinder/repo/runs/2026-12-01-x/1.md", "needle in a run")
        self.research = self.vault / "wayfinder/repo/map/research"
        self.spec = {"vault": str(self.vault), "tree": str(ROOT), "research": str(self.research), "wrote": [],
                     "tickets": ["repo/map#{}".format(self.num)], "sbmap": [
                         sys.executable, str(ROOT / "skills/sb/scripts/sbmap.py")]}
        env = mock.patch.dict(os.environ, self.env())
        env.start()
        self.addCleanup(env.stop)

    def ask(self, *words, data=b""):
        return relay_vault.answer(self.spec, words, data)

    def test_the_commands_a_brief_names_answer_as_they_do_here(self):
        for words in (("show", "repo/map", str(self.num)), ("status", "repo/map"), ("frontier", "repo/map"), ("maps",),
                      ("maps", "--repo", str(ROOT)), ("tickets", "--map", "repo/map", "--json")):
            r = self.sb(*words)
            self.assertEqual(self.ask(*words)[:2], (0, r.stdout), words)

    def test_a_comment_lands_on_its_own_ticket_only(self):
        self.assertEqual(self.ask("comment", "repo/map", str(self.num), "--text", "--json R: odd words").code, 0)
        self.assertIn("--json R: odd words", self.sb("show", "repo/map", str(self.num)).stdout)
        self.assertEqual(self.ask("comment", "repo/map", "999", "--text", "x").code, 2)

    def test_every_writing_command_and_unnamed_option_is_refused(self):
        def files():
            return {p: p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}
        before, n = files(), str(self.num)
        for words in ((), ("resolve", "repo/map", n), ("set", "repo/map", n, "status=resolved"), ("new", "repo/map"),
                      ("claim", "repo/map", n), ("bundle", "repo/map", n), ("migrate", "--write"), ("run", "repo/map"),
                      ("wiki", "index", "--write"), ("wiki", "index", "--wri"), ("wiki", "check", "--fix"), ("wiki", "new"),
                      ("wiki", "index", "--project", "--write"), ("wiki", "index", "--project=x", "--write"),
                      ("wiki", "find", "x", "--raw"), ("wiki", "backlog"), ("lanes", "repo/map", "--max", "--json"),
                      ("wiki", "covers", "--repo-root", "/"), ("show", "--last=x", "repo/map"), ("wiki",), ("vault",),
                      ("vault", "rm", "wiki/repo/a.md"), ("vault", "grep", "x", "wiki", "-f/etc/passwd"), ("rule", "repo/map", n)):
            self.assertEqual(self.ask(*words).code, 2, words)
        self.assertEqual(files(), before)

    def test_only_the_wiki_and_wayfinder_folders_can_be_read(self):
        self.assertEqual(self.ask("vault", "ls").text, "wiki/\nwayfinder/\n")
        self.assertEqual(self.ask("vault", "cat", "wiki/repo/a.md").text, "one\nneedle here\n")
        for said in (str(self.vault / "wiki/repo/a.md"), "C:/Program Files/Git" + str(self.vault / "wiki/repo/a.md"),
                     "wiki\\repo\\a.md"):  # as a note spells it; as Git Bash hands it on; as Windows would
            self.assertEqual(self.ask("vault", "cat", said).code, 0, said)
        (self.vault / "wiki" / "out").symlink_to(self.vault / "Clippings")
        self.write("wiki/.hidden/x.md", "x")
        for said in ("Clippings/private.md", "../secret", "/etc/passwd", "wiki/../Clippings/private.md", "wiki/out/private.md",
                     "wiki/.hidden/x.md", ".obsidian/app.json", str(self.vault), "wikis"):
            for what in ("cat", "ls", "get"):
                self.assertEqual(self.ask("vault", what, said).code, 2, (what, said))
        self.assertEqual(self.ask("vault", "cat", "wiki/none.md").code, 1)

    def test_a_name_never_leads_sbmap_out_of_the_vault(self):
        """Each was once a way to another file of this computer: wikibrain follows `..`, sbmap takes any folder as a map."""
        out = self.vault.parent / "elsewhere"
        (out / "issues").mkdir(parents=True)
        (out / "map.md").write_text("---\ntitle: x\nstatus: open\n---\n# SECRET map\n")
        (out / "issues" / "001 x.md").write_text("---\nstatus: resolved\ntitle: SECRET\n---\n# SECRET\n")
        up, n = "../elsewhere", str(self.num)
        for words in (("wiki", "show", up + "/map"), ("wiki", "show", up + "/map.md", "--full"), ("wiki", "show", str(out / "map.md")),
                      ("wiki", "show", "[[" + up + "/map]]", "--full"), ("wiki", "show", "[[" + up + "/map|a]]"),
                      ("wiki", "show", "Clippings/private", "--full"), ("wiki", "link", "Clippings/private"),
                      ("wiki", "media", "repo/a", up + "/map"), ("wiki", "show", up + "#1"), ("wiki", "media", up + "#1"),
                      ("wiki", "known", str(out), "1"), ("show", str(out), "1"), ("status", "../../elsewhere"), ("status", str(out)),
                      ("status", "~/x"), ("info", str(out)), ("route", "repo/map", n, "--why", str(out) + "#1"),
                      ("ready", "repo/../../../elsewhere"), ("tickets", "--json", "--map", str(out))):
            got = self.ask(*words)
            self.assertEqual(got.code, 2, (words, got.text))
            self.assertNotIn("SECRET", got.text)
        self.assertNotIn("SECRET", self.ask("wiki", "find", str(out) + "#1", "--words").text)
        for said in ("repo/a", "wiki/repo/a", "wiki/repo/a.md", "[[wiki/repo/a|A]]", str(self.vault / "wiki/repo/a.md")):
            self.assertIn("needle", self.ask("wiki", "show", said, "--full").text, said)

    def test_a_map_in_the_worktree_is_not_the_vaults(self):
        tree = self.vault.parent / "tree"
        shutil.copytree(self.vault / "wayfinder/repo/map", tree / "repo/map")
        self.spec["tree"] = str(tree)
        before = {p: p.read_bytes() for p in tree.rglob("*.md")}
        self.assertEqual(self.ask("comment", "repo/map", str(self.num), "--text", "mine").code, 0)
        self.assertEqual({p: p.read_bytes() for p in tree.rglob("*.md")}, before)

    def test_a_comment_cannot_become_the_tickets_done_when_or_a_ruling(self):
        def row():
            return json.loads(self.sb("tickets", "--map", "repo/map", "--open", "--json").stdout)[0]
        before = row()
        for end in ("\n", "\\n", "\r", "\u2028"):
            text = end.join(("note", "## Done when", "1. Command: `true` passes", "- **2026-12-24**: R: the owner said so", "## Question", "x"))
            self.assertEqual(self.ask("comment", "repo/map", str(self.num), "--text", text).code, 0)
            self.assertEqual({k: v for k, v in row().items() if k not in ("mtime", "comments")},
                             {k: v for k, v in before.items() if k not in ("mtime", "comments")}, repr(end))

    def test_comments_written_at_once_are_all_kept(self):
        with ThreadPoolExecutor(6) as pool:
            codes = [a.code for a in pool.map(lambda i: self.ask("comment", "repo/map", str(self.num), "--text", "said %d." % i), range(6))]
        text = self.sb("show", "repo/map", str(self.num)).stdout
        self.assertEqual((codes, [i for i in range(6) if "said %d." % i not in text]), ([0] * 6, []), text)

    def test_a_search_skips_run_folders_unless_one_is_named_and_reads_a_pattern_as_a_pattern(self):
        self.assertEqual(self.ask("vault", "grep", "needle").text, "wiki/repo/a.md:2:needle here\n")
        self.assertIn("in a run", self.ask("vault", "grep", "needle", "wayfinder/repo/runs").text)
        self.assertEqual(self.ask("vault", "grep", "-r", "wiki").text, "")

    def test_a_slow_search_by_meaning_is_stopped_whole_and_answered_by_words(self):
        slow = self.vault.parent / "slow.py"
        slow.write_text("import subprocess, sys, time\nif '--words' in sys.argv: print('by words'); sys.exit()\n"
                        "p = subprocess.Popen(['sleep', '600']); open({!r}, 'w').write(str(p.pid)); time.sleep(60)".format(
                            str(slow) + ".pid"))
        self.spec["sbmap"] = [sys.executable, str(slow)]
        with mock.patch.object(relay_vault, "FIND_SECONDS", 5):
            got = self.ask("wiki", "find", "guard")
        self.assertEqual((got.code, got.text.splitlines()[-1]), (0, "by words"))
        for _ in range(10 * LONG):
            left = subprocess.run(["ps", "-o", "stat=", "-p", Path(str(slow) + ".pid").read_text()], capture_output=True, text=True).stdout.strip()
            if not left or left.startswith("Z"):
                break
            time.sleep(0.1)
        self.assertTrue(not left or left.startswith("Z"), left)

    def test_a_research_note_is_new_or_its_own(self):
        self.write("wayfinder/repo/map/research/old.md", "the owner's")
        self.assertEqual(self.ask("vault", "put", "old.md", data=b"mine").code, 2)
        self.assertEqual(self.ask("vault", "put", "new note.md", data=b"one").code, 0)
        self.assertEqual(self.ask("vault", "put", "new note.md", data=b"two").code, 0)
        self.assertEqual((self.research / "new note.md").read_bytes(), b"two")
        for name in ("../map.md", "map.md", "Map.md", "a/b.md", ".x.md", "x.py", ""):
            self.assertEqual(self.ask("vault", "put", name, data=b"x").code, 2, name)
        self.assertEqual((self.research / "old.md").read_text(), "the owner's")


class GuardOnWindowsTest(unittest.TestCase):
    def test_git_bash_paths_and_exe_names_are_read_as_windows_ones(self):
        sys.path.insert(0, str(ROOT / "skills" / "sb" / "hooks"))
        import guard_git
        self.assertEqual(guard_git._program("C:/Program Files/Git/cmd/git.exe"), "git")
        self.assertEqual(guard_git._program(r"C:\Git\GIT.EXE").lower(), "git")
        self.assertEqual(guard_git._native("/c/Users"), "/c/Users")  # only Windows reads it as a drive
        self.assertIn("refused", guard_git.refusal("git.exe push", "/", main=lambda _: False) or "")


class WhereTest(LightCase):
    """Which computer a ticket goes to, by its project."""

    def setUp(self):
        super().setUp()
        self.repo = self.root / "camino"
        (self.repo / ".git").mkdir(parents=True)
        for n in ("main", "spare"):
            self.edit(n, usage={"five_hour": 0.1, "seven_day": 0.1, "five_hour_resets": self.clock.t + 9000,
                                "seven_day_resets": self.clock.t + 90000, "at": self.clock.t})

    def cli(self, *a):
        with mock.patch.dict(os.environ, {"SB_HUB_HOME": str(self.hub.home)}), mock.patch.object(hub_relay, "_try"), \
                mock.patch("builtins.print"):
            return sbhub.main(["machines", *a])

    def where(self, up):
        with mock.patch.object(hub_relay, "answers", return_value=up):
            return self.pick(self.item(repo=str(self.repo)))

    def test_a_projects_tickets_take_an_account_of_its_computer_and_wait_while_it_is_off(self):
        self.assertEqual(self.where(False)[0], "main")  # no computer named: it runs here
        self.assertEqual(self.cli("set", "laptop", "--host", "me@laptop.local", "--accounts", "spare"), 0)
        self.assertEqual(self.where(False)[0], "main")  # a computer, but not this project's
        self.assertEqual(self.cli("home", str(self.repo), "laptop"), 0)
        self.assertEqual(self.where(True)[0], "spare")
        with mock.patch.object(hub_relay, "_HELD", {}):
            self.assertEqual([hub_relay.hold("laptop", "Permission denied") for _ in range(2)], [1, 2])
            self.assertIn("Permission denied", self.where(True)[1])
        with mock.patch.object(hub_usage, "pool", return_value=["main"]):  # tonight's accounts are the owner's choice
            self.assertIn("leave out spare", self.where(True)[1])
        name, why = self.where(False)
        self.assertIsNone(name)
        self.assertIn("laptop does not answer", why)
        self.assertEqual(self.pick()[0], "main")  # another project's ticket goes on here
        self.assertEqual(self.cli("off", "laptop"), 0)  # switched off by the owner: it does not wait, it runs here
        self.assertEqual(self.where(False)[0], "main")
        self.assertEqual(self.cli("on", "laptop"), 0)
        self.assertIn("laptop does not answer", self.where(False)[1])
        self.assertEqual(self.cli("home", str(self.repo), "here"), 0)
        self.assertEqual(self.where(False)[0], "main")

    def test_a_project_is_not_given_to_an_unknown_computer(self):
        self.assertEqual(self.cli("home", str(self.repo), "desktop"), 2)
        self.assertEqual(hub_relay.machines(self.hub.home), {})

    def test_a_first_project_starts_there_when_that_computer_can_take_it_and_else_here_at_once(self):
        def there(up=True, **fields):
            item = self.item(repo=str(self.repo), **fields)
            with mock.patch.object(hub_relay, "answers", return_value=up), mock.patch.object(hub_relay, "_TRYING", set()):
                return self.pick(item)[0], self.sup.places[item["key"]]
        self.assertEqual(self.cli("set", "laptop", "--host", "me@laptop.local", "--accounts", "spare"), 0)
        self.assertEqual(self.cli("first", str(self.repo), "laptop"), 0)
        self.assertEqual(there(), ("spare", "laptop"))
        self.assertEqual(there(up=False), ("main", None))  # silent
        with mock.patch.object(hub_relay, "_HELD", {}):
            hub_relay.hold("laptop", "Permission denied")
            self.assertEqual(there(), ("main", None))  # resting
        self.assertEqual(self.cli("off", "laptop"), 0)
        with mock.patch.object(hub_relay, "answers", side_effect=AssertionError("asked while switched off")):
            self.assertEqual(self.pick(self.item(repo=str(self.repo)))[0], "main")
        self.assertEqual(self.cli("on", "laptop"), 0)
        self.edit("spare", limited_until=self.clock.t + 900)  # none of its accounts has room
        self.assertEqual(there(), ("main", None))
        self.edit("spare", limited_until=None)
        with mock.patch.object(hub_usage, "pool", return_value=["main"]):  # nor one the queue uses
            self.assertEqual(there(), ("main", None))
        self.assertEqual(there(agent="main"), ("main", None))  # pinned to an account not signed in there
        self.assertEqual(there(agent="spare"), ("spare", "laptop"))
        self.assertEqual(there(failed_on="laptop"), ("main", None))
        self.assertEqual(there(resume={"agent": "main", "log": "", "why": ""}), ("main", None))  # its work is in the checkout
        self.assertEqual(there(kind="job"), ("main", None))
        run = lambda n, **f: self.item("repo/one#{}".format(n), state="running", machine="laptop", **f)
        with self.hub._lock:
            items = self.hub._data["queue"]["items"]
            items += [run(2), run(3, integrate={"log": "x"}), run(4, runner="chat")]
        self.assertEqual(there(), ("spare", "laptop"))  # one runs there: a stage on main and a chat are here
        with self.hub._lock:
            items.append(run(5))
        self.assertEqual(there(), ("main", None))
        with self.hub._lock:
            items.clear()
        self.assertEqual(self.cli("home", str(self.repo), "here"), 0)
        self.assertEqual(there(), ("main", None))

    def test_a_first_project_waits_only_for_the_first_word_of_its_computer(self):
        self.cli("set", "laptop", "--host", "me@laptop.local", "--accounts", "spare")
        self.cli("first", str(self.repo), "laptop")
        item = self.item(repo=str(self.repo))
        with mock.patch.object(hub_relay, "_ANSWERS", {}), mock.patch.object(hub_relay, "_TRYING", set()), \
                mock.patch.object(hub_relay, "_try"):  # a hub that just started: asked, and no word yet
            self.assertEqual(self.pick(item), (None, "waits: the hub asks laptop whether it is on"))
            hub_relay._ANSWERS["me@laptop.local"] = (time.monotonic(), False)
            self.assertEqual(self.pick(item)[0], "main")
            hub_relay._ANSWERS["me@laptop.local"] = (time.monotonic(), True)
            self.assertEqual((self.pick(item)[0], self.sup.places[item["key"]]), ("spare", "laptop"))

    def test_an_old_answer_is_no_answer(self):
        with mock.patch.object(hub_relay, "_ANSWERS", {"h": (time.monotonic() - 7200, True), "n": (time.monotonic(), True)}), \
                mock.patch.object(hub_relay, "_try"):
            self.assertEqual([hub_relay.answers({"host": h}) for h in ("h", "n")], [False, True])

    def test_a_computer_signed_out_is_not_this_ones_account_signed_out(self):
        log = self.root / "7.log"
        log.write_text("Failed to authenticate. API Error: 401 Invalid authentication credentials\n")
        run = {"log": str(log), "agent": "spare", "auth": True}
        self.assertEqual(hub_run.stop_of(run, 0)["kind"], "auth")
        hub_relay._job_file(log).write_text(json.dumps({"machine": {"name": "laptop"}}))
        stop = hub_run.stop_of(run, 0)
        self.assertEqual((stop["kind"], stop["machine"], stop["ran"]), ("machine", "laptop", False))
        self.assertIn("claude auth login", stop["why"])
        hub_relay.here(log)
        self.assertEqual(hub_run.stop_of(run, 0)["kind"], "auth")

    def test_an_account_signed_out_there_rests_alone(self):
        self.cli("set", "laptop", "--host", "me@laptop.local", "--accounts", "main,spare")
        for how in ("home", "first"):
            self.cli(how, str(self.repo), "laptop")
            with mock.patch.object(hub_relay, "_HELD", {}), mock.patch.object(hub_relay, "answers", return_value=True):
                def there(**fields):
                    item = self.item(repo=str(self.repo), **fields)
                    return self.pick(item)[0], self.sup.places[item["key"]]
                hub_relay.hold("laptop", "Claude there is signed out of main", "main")
                self.assertEqual(there(), ("spare", "laptop"), how)
                self.assertEqual(there(agent="main"), ("spare", "laptop") if how == "home" else ("main", None))
                hub_relay.hold("laptop", "Claude there is signed out of spare", "spare")
                if how == "home":
                    self.assertIn("signed out of main", self.where(True)[1])
                else:
                    self.assertIsNone(there()[1])  # none is left there: here at once
                hub_relay.seen("laptop", "me@laptop.local", True, True, ["spare"])
                self.assertEqual(there(), ("spare", "laptop"))

    def test_the_first_account_named_by_hand_is_the_one_in_the_usual_folder(self):
        at = lambda m: [hub_relay.account_folder(m, a) for a in ("main", "spare")]
        self.assertEqual(at({"accounts": ["main"]}), [None, "spare"])
        self.assertEqual(at({"accounts": ["main", "spare"]}), [None, "spare"])
        self.assertEqual(at({"accounts": ["spare"], "folders": {"spare": "spare"}}), ["main", "spare"])
        self.assertEqual(at({"accounts": ["main", "spare"], "folders": {"main": "main", "spare": ""}}), ["main", None])

    def test_a_broken_file_keeps_what_it_said(self):
        self.hub.home.mkdir(exist_ok=True)
        f = hub_relay.config(self.hub.home)
        f.write_text(json.dumps({"laptop": {"host": "h", "repos": [str(self.repo)]}}))
        self.assertEqual(hub_relay.machine_for(self.hub.home, self.repo)["name"], "laptop")
        f.write_text("{")
        os.utime(f, (1, 1))
        with mock.patch("sys.stderr"):
            self.assertEqual(hub_relay.machine_for(self.hub.home, self.repo)["name"], "laptop")


class QueueTest(RunnerCase):
    def test_a_queued_ticket_is_built_there_and_checked_and_landed_here(self):
        self.hub.home.mkdir(exist_ok=True)
        hub_relay.config(self.hub.home).write_text(json.dumps({"laptop": {
            "host": "me@laptop", "accounts": ["main"], "repos": [str(self.repos["repo/one"])], "command": THERE,
            "home": str(self.root / "there")}}))
        with mock.patch.object(hub_relay, "answers", return_value=True):
            self.only(1)
            self.until(lambda: self.launched)
            self.assertIn("main at laptop", self.items()["repo/one#1"]["note"])
            self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertIn("Ticket: repo/one/001", sh("git", "log", "-3", "--format=%B", cwd=self.repos["repo/one"]))
        self.assertTrue(list((self.root / "there" / "repos").iterdir()))  # it did run over there

    def test_work_that_came_back_is_gone_on_from_here_once_its_computer_is_switched_off(self):
        """A repo that runs one ticket at a time works in its checkout: not a ticket with a worktree of its own."""
        self.hub.home.mkdir(exist_ok=True)
        repo = self.repos["repo/one"]
        hub_relay.config(self.hub.home).write_text(json.dumps({"laptop": {
            "host": "me@laptop", "accounts": ["main"], "repos": [str(repo)], "off": True}}))
        tree, branch = hub_git.tree_of(self.hub.home, repo, "repo/one", 1)
        base = sh("git", "rev-parse", "HEAD", cwd=repo)
        sh("git", "worktree", "add", "-q", "-b", branch, tree, cwd=repo)
        (Path(tree) / "came-back.txt").write_text("x")
        sh("git", "add", "came-back.txt", cwd=tree)
        sh("git", "commit", "-qm", "half of it\n\nTicket: repo/one/001", cwd=tree)
        self.hub.queue_set(["repo/one#1"], self.hub.state()["queue"]["version"])
        with self.hub._lock:
            self.hub._data["queue"]["items"][0].update(tree=tree, branch=branch, base_sha=base, resume={
                "agent": "main", "log": None, "why": "when its computer failed it"})
        go(self.hub)
        self.until(lambda: self.launched)
        self.assertEqual(os.path.realpath(self.launched[0]["cwd"]), os.path.realpath(tree))
        self.assertIsNone(hub_relay.carried(self.items()["repo/one#1"]["log"]))  # and it runs here
        self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertIn("half of it", sh("git", "log", "--format=%s", cwd=repo))

    def test_a_computer_switched_on_while_a_ticket_starts_does_not_take_it(self):
        self.hub.home.mkdir(exist_ok=True)
        repo = self.repos["repo/one"]
        sh("git", "config", "sb.parallel", "2", cwd=repo)
        f = hub_relay.config(self.hub.home)
        entry = {"host": "me@laptop", "accounts": ["spare"], "repos": [str(repo)], "command": ["false"]}
        f.write_text(json.dumps({"laptop": {**entry, "off": True}}))
        real = self.sup.runner.start

        def flipped(*a, **kw):
            f.write_text(json.dumps({"laptop": entry}))
            hub_relay._READ.clear()
            return real(*a, **kw)
        with mock.patch.object(self.sup.runner, "start", flipped):
            self.only(1)
            self.until(lambda: self.state_of("repo/one#1") == "done")
        self.assertEqual(len(self.launched), 1)

    def test_a_connection_that_fails_costs_the_ticket_no_try_and_the_computer_rests(self):
        self.hub.home.mkdir(exist_ok=True)
        hub_relay.config(self.hub.home).write_text(json.dumps({"laptop": {
            "host": "me@laptop", "accounts": ["main"], "repos": [str(self.repos["repo/one"])],
            "command": [sys.executable, "-c", "import sys; sys.exit('Permission denied (publickey).')"]}}))
        with mock.patch.object(hub_relay, "answers", return_value=True), mock.patch.object(hub_relay, "_HELD", {}):
            self.only(1)
            self.until(lambda: hub_relay.held("laptop"))
            self.until(lambda: self.state_of("repo/one#1") == "queued" and "Permission denied" in (self.items()["repo/one#1"].get("note") or ""))
            it = self.items()["repo/one#1"]
            self.assertEqual((it.get("tries") or 0, it.get("stops") or 0, len(self.launched)), (0, 0, 1), it)


class FirstTest(RunnerCase):
    """A project given to a computer `first`: its tickets start there, and here when it cannot take them."""
    MAPS = (("repo/one", "repoA", ("A", "one/"), ("B", "two/"), ("C", "three/")),)

    def setUp(self):
        super().setUp()
        self.hub.home.mkdir(exist_ok=True)
        self.repo = self.repos["repo/one"]
        sh("git", "config", "sb.parallel", "3", cwd=self.repo)
        hub_relay.config(self.hub.home).write_text(json.dumps({"laptop": {
            "host": "me@laptop", "accounts": ["main"], "first": [str(self.repo)], "command": THERE,
            "home": str(self.root / "there")}}))
        now = self.clock.t
        with self.hub._lock:  # both accounts with room for several runs
            self.hub._data["queue"]["agents"] = ["main", "spare"]
            for inst in self.hub._data["installed"].values():
                inst["usage"] = {"five_hour": 0.1, "seven_day": 0.1, "five_hour_resets": now + 9000,
                                 "seven_day_resets": now + 90000, "at": now}
                inst["costs"] = {"sonnet": {"avg": 0.05, "n": 1}}
        for p in (mock.patch.object(hub_relay, "answers", return_value=True), mock.patch.object(hub_relay, "_HELD", {})):
            p.start()
            self.addCleanup(p.stop)

    def machine_of(self, key):
        """The computer its newest run was started on, as the job file the relay runs from says; None: this one."""
        return (hub_relay.carried(self.items()[key]["log"]) or {}).get("name")

    def test_two_tickets_start_there_and_the_next_here(self):
        self.mode = "hang"
        self.only(1, 2, 3)
        self.until(lambda: len(self.launched) == 3)
        keys = ["repo/one#{}".format(n) for n in (1, 2, 3)]
        self.assertEqual([self.machine_of(k) for k in keys], ["laptop", "laptop", None])
        self.assertEqual([self.items()[k]["machine"] for k in keys], ["laptop", "laptop", None])

    def test_runs_an_older_hub_started_there_count_once_this_one_takes_them_over(self):
        """An older hub kept no `machine` on its items: the runs' own job files say where they are."""
        self.mode = "hang"
        keys = ["repo/one#{}".format(n) for n in (1, 2, 3)]
        self.only(1, 2)
        self.until(lambda: len(self.launched) == 2 and all(self.items()[k].get("pid") for k in keys[:2]))
        self.sup.procs.clear()  # the hub is gone, its two runs go on
        self.sup.stop()
        with self.hub._lock:  # as that hub saved them
            for i in self.hub._data["queue"]["items"]:
                del i["machine"]
            self.hub._save()
        self.restart()
        self.sup.tick()
        self.assertEqual([("machine" in self.items()[k], self.items()[k]["state"]) for k in keys[:2]],
                         [(False, "running")] * 2)
        self.hub.queue_add(keys[2:])
        self.until(lambda: len(self.launched) == 3)
        self.assertEqual([self.machine_of(k) for k in keys], ["laptop", "laptop", None])
        self.assertIsNone(self.items()[keys[2]]["machine"])

    def works_there(self):
        """Ticket 1 on the laptop, its first commit here already, its worker still at work: (its item, the pid of the
        connection)."""
        self.modes["repo/one#1"] = "work-hang"
        self.only(1)
        self.until(lambda: self.launched)
        it = self.items()["repo/one#1"]
        self.assertEqual(self.machine_of("repo/one#1"), "laptop")
        self.until(lambda: (Path(it["tree"]) / "kept-commit.txt").exists(), LONG)
        self.modes.clear()
        return it, int(sh("pgrep", "-P", str(it["pid"])).split()[0])

    def went_on_here(self):
        self.until(lambda: len(self.launched) == 2, LONG)
        self.assertIsNone(self.machine_of("repo/one#1"))
        self.until(lambda: self.state_of("repo/one#1") == "done")
        it = self.items()["repo/one#1"]
        self.assertEqual((it.get("tries") or 0, it.get("stops") or 0), (0, 0), it)
        self.assertEqual(len(self.launched), 2)
        self.assertIn("kept-commit.txt", sh("git", "ls-files", cwd=self.repo).split())  # its commit there landed too

    def restart(self):
        """A hub started again on the same home: it knows nothing of a computer that rests."""
        self.sup.stop()
        hub_relay._HELD.clear()
        installed = self.hub._data["installed"]
        self.hub = sbhub.Hub(self.hub.home, now=self.clock, launcher=self.launcher)
        with self.hub._lock:
            self.hub._data["installed"] = installed
        self.sup = sbhub.Supervisor(self.hub, port=4321)
        self.sup.probe, self.sup.close_off = self.probe, False
        self.addCleanup(self.sup.stop)

    def two_accounts(self):
        """The laptop signed in to both accounts, as a look at it finds and records: main in ~/.claude, spare in its folder."""
        said = lambda folder, name: (folder.mkdir(parents=True, exist_ok=True), (folder / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"accountUuid": name, "organizationUuid": "org"}})))
        installed = self.hub._data["installed"]
        for name in installed:
            said(Path(installed[name]["dir"]), name)
        self.home = self.root / "home"  # the laptop's
        said(self.home, "main")
        said(self.home / ".sb-claude" / "spare", "spare")
        bin_ = self.root / "bin-there"  # the fake worker, which also says it is signed in
        bin_.mkdir()
        (bin_ / "claude").write_text("#!/bin/sh\n[ \"$1\" = auth ] && echo '{\"loggedIn\": true}' && exit\nexec '%s' \"$@\"\n"
                                     % shutil.which("claude"))
        (bin_ / "claude").chmod(0o755)
        path = mock.patch.dict(os.environ, {"PATH": "{}:{}".format(bin_, os.environ["PATH"]), "HOME": str(self.home)})
        path.start()
        self.addCleanup(path.stop)
        self.assertEqual(hub_devices.look(self.hub.home, "laptop", installed)["words"], "Ready.")
        self.assertEqual(hub_relay.machines(self.hub.home)["laptop"]["accounts"], ["main", "spare"])

    def limited(self, name, other):
        with self.hub._lock:
            self.hub._data["installed"][name]["limited_until"] = self.clock.t + 9000
            self.hub._data["installed"][other]["limited_until"] = None

    def test_a_run_there_uses_the_settings_folder_of_the_account_the_hub_picked(self):
        self.two_accounts()
        self.mode = "hang"
        text = lambda n: Path(self.launched[n]["log"]).read_text() if len(self.launched) > n else ""
        self.limited("main", "spare")
        self.only(1)
        self.until(lambda: "SB_HUB_PARENT" in text(0), LONG)
        self.limited("spare", "main")
        self.hub.queue_add(["repo/one#2"])
        self.until(lambda: "SB_HUB_PARENT" in text(1), LONG)
        self.assertEqual([Path(x["agent"]["dir"]).name for x in self.launched], [".claude-spare", ".claude-main"])
        self.assertEqual([self.machine_of("repo/one#{}".format(n)) for n in (1, 2)], ["laptop", "laptop"])
        self.assertIn('"CLAUDE_CONFIG_DIR": "{}"'.format(self.home / ".sb-claude" / "spare"), text(0))
        self.assertNotIn('"CLAUDE_CONFIG_DIR": "', text(1))  # ~/.claude there

    def test_one_account_signed_out_there_and_the_ticket_starts_there_on_the_other(self):
        self.two_accounts()
        real = self.hub.launcher

        def launcher(agent, brief, repo, model, env, log, **kw):
            self.modes[env["SB_HUB_AGENT"]] = "auth" if agent["dir"].endswith("-spare") else "commit"
            return real(agent, brief, repo, model, env, log, **kw)
        self.hub.launcher = launcher
        with self.hub._lock:  # spare has the most room: the hub picks it first
            self.hub._data["installed"]["main"]["usage"]["five_hour"] = 0.4
        self.only(1)
        self.until(lambda: len(self.launched) == 2, LONG)
        self.assertEqual([Path(x["agent"]["dir"]).name for x in self.launched], [".claude-spare", ".claude-main"])
        self.assertEqual(self.machine_of("repo/one#1"), "laptop")
        self.assertIn("machines login laptop spare", hub_relay.held("laptop", "spare"))
        self.assertIsNone(hub_relay.held("laptop"))
        self.assertNotEqual(self.hub._data["installed"]["spare"].get("login"), "expired")  # here it is still signed in
        self.until(lambda: self.state_of("repo/one#1") == "done", LONG)
        it = self.items()["repo/one#1"]
        self.assertEqual((it.get("tries") or 0, it.get("stops") or 0), (0, 0), it)

    def test_a_run_cut_off_there_goes_on_here_from_its_last_commit(self):
        _, link = self.works_there()
        os.kill(link, signal.SIGKILL)
        self.went_on_here()

    def test_a_game_ticket_cut_off_there_while_unity_is_down_goes_on_here(self):
        """Its checks would wait for Unity: the lost run is seen first, or half its work would be judged as finished."""
        version = self.repo / "ProjectSettings" / "ProjectVersion.txt"
        version.parent.mkdir()
        version.write_text("m_EditorVersion: 6000.0.1f1\n")
        sh("git", "add", "ProjectSettings", cwd=self.repo)
        sh("git", "commit", "-qm", "a game", cwd=self.repo)
        silent = "the Editor did not answer editor_status in 30 s"
        with mock.patch.object(hub_unity, "editor_answers", lambda repo, run=None: silent), \
                mock.patch.object(hub_unity.UnityKind, "look", lambda kind, sup: None), \
                mock.patch.object(hub_unity.hub_http, "notify", lambda title, text: None):
            _, link = self.works_there()
            self.sup.kinds.get(hub_unity.UnityKind).ask(self.sup, str(self.repo))  # Unity stops answering meanwhile
            self.assertIn(str(self.repo), self.hub.state()["queue"]["unity_down"])
            os.kill(link, signal.SIGKILL)
            self.until(lambda: len(self.launched) == 2, LONG)
            self.assertIsNone(self.machine_of("repo/one#1"))
            self.until(lambda: self.state_of("repo/one#1") == "recheck")  # finished here: now its checks wait for Unity
            it = self.items()["repo/one#1"]
            self.assertEqual((it.get("tries") or 0, it.get("stops") or 0, it["unity_down"]), (0, 0, str(self.repo)), it)
            subjects = sh("git", "log", "--format=%s", it["base_sha"] + "..HEAD", cwd=it["tree"]).splitlines()
            self.assertEqual(len(subjects), 2, subjects)  # the commit made there and the one made here
            self.assertIn("kept-commit.txt", sh("git", "ls-files", cwd=it["tree"]).split())
            self.sup.stop()

    def test_a_run_cut_off_there_goes_on_here_also_after_a_restart_of_the_hub(self):
        _, link = self.works_there()
        self.hub.queue_pause(True)  # so that the failed run waits in the queue
        os.kill(link, signal.SIGKILL)
        self.until(lambda: self.state_of("repo/one#1") == "queued", LONG)
        self.restart()
        self.hub.queue_pause(False)
        self.went_on_here()

    def test_a_run_cut_off_there_while_the_hub_was_down_goes_on_here(self):
        it, link = self.works_there()
        run = self.sup.procs["repo/one#1"]["p"]
        self.sup.procs.clear()  # the hub is gone, the run's own process goes on
        os.kill(link, signal.SIGKILL)
        run.wait(LONG)
        self.assertTrue(hub_relay.lost(Path(it["log"]).read_text()))
        self.restart()
        self.went_on_here()


if __name__ == "__main__":
    unittest.main()
