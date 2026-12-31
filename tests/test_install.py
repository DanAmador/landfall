"""install.sh as someone new meets it: what it needs, what `--yes` sets up without asking, and a second run."""
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_landfall import GIT_STUB, REPO

# the programs install.sh runs besides python3, git and claude
TOOLS = ("bash", "cat", "chmod", "cp", "dirname", "grep", "ln", "mkdir", "mktemp", "readlink", "rm")
CLAUDE_STUB = """#!{python}
import os, sys
with open({log!r}, "a") as f:
    print(*sys.argv[1:], file=f)
if sys.argv[1:4] == ["plugin", "marketplace", "list"]:
    if " marketplace add " in open({log!r}).read():
        print("sb-workflow")
"""


def tree(home):
    """Every path under home with what it is: a link's target, a file's bytes, or a folder."""
    out = {}
    for folder, dirs, files in os.walk(home):
        for name in dirs + files:
            p = Path(folder) / name
            out[str(p.relative_to(home))] = (os.readlink(p) if p.is_symlink()
                                             else p.read_bytes() if p.is_file() else None)
    return out


class InstallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name).resolve()
        self.home, self.stubs, self.log = self.d / "home", self.d / "stubs", self.d / "claude.log"
        self.home.mkdir()
        self.stubs.mkdir()
        # only these are on PATH, so this machine's own claude, python3 and git are never found
        for tool in TOOLS:
            (self.stubs / tool).symlink_to(shutil.which(tool))
        (self.stubs / "python3").symlink_to(sys.executable)
        self.stub("git", GIT_STUB.format(python=sys.executable, lock=str(REPO / "skills-lock.json")))
        self.stub("claude", CLAUDE_STUB.format(python=sys.executable, log=str(self.log)))

    def stub(self, name, text):
        (self.stubs / name).unlink(missing_ok=True)
        (self.stubs / name).write_text(text)
        (self.stubs / name).chmod(0o755)

    def install(self, *args):
        """Run it with a terminal on stdin, where a prompt would wait for an answer until the timeout."""
        master, terminal = pty.openpty()
        try:
            return subprocess.run(["/bin/bash", str(REPO / "install.sh"), *args], capture_output=True, text=True,
                                  stdin=terminal, timeout=120,
                                  env={"HOME": str(self.home), "PATH": str(self.stubs)})
        finally:
            os.close(master)
            os.close(terminal)

    def test_yes_sets_up_the_recommended_parts_and_asks_nothing(self):
        r = self.install("--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("[y/N]", r.stdout + r.stderr)
        for agent in ("implementer", "scout"):
            self.assertTrue((self.home / ".claude" / "agents" / f"{agent}.md").is_symlink(), agent)
        installed = [line.split()[-1] for line in self.log.read_text().splitlines()
                     if line.startswith("plugin install")]
        self.assertEqual(installed, [m + "@sb-workflow" for m in
                                     ("obsidian-links", "vault-link-check", "hub-report", "hub-board")])
        self.assertFalse((self.home / ".claude" / "output-styles").exists())
        for name in ("claude (found)", "Obsidian (", "node 24 or later, with pnpm (not found)"):
            self.assertIn(name, r.stdout)
        last = r.stdout.split("Three commands to try next:\n")[1].splitlines()
        self.assertEqual(len(last), 3, last)
        self.assertIn("~/.local/bin/landfall map maps", last[0])
        self.assertIn("landfall service install --ts", last[1])
        self.assertIn("first install node 24 or later, and pnpm", last[1])
        self.assertIn("/landfall chart", last[2])
        # the first of them, as install.sh left it
        first = subprocess.run([str(self.home / ".local" / "bin" / "landfall"), "map", "maps"], capture_output=True,
                               text=True, env={"HOME": str(self.home), "PATH": str(self.stubs)}, timeout=60)
        self.assertEqual(first.returncode, 0, first.stderr)

    def test_the_board_command_starts_the_hub_that_has_the_page(self):
        self.stub("node", "#!/bin/sh\nexit 0\n")
        self.stub("pnpm", "#!/bin/sh\nexit 0\n")
        for tool in ("id", "sed", "uname"):  # what the service script runs besides
            (self.stubs / tool).symlink_to(shutil.which(tool))
        r = self.install("--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("node 24 or later, with pnpm (found)", r.stdout)
        board = r.stdout.split("Three commands to try next:\n")[1].splitlines()[1]
        self.assertNotIn("first install", board)
        command = board.split("#")[0].split()
        self.assertEqual(command[1:3], ["service", "install"])
        # `plist` prints the service `install` would start, with the same options, and starts nothing
        service = subprocess.run([str(self.home / ".local" / "bin" / "landfall"), "service", "plist", *command[3:]],
                                 capture_output=True, text=True, timeout=60,
                                 env={"HOME": str(self.home), "PATH": str(self.stubs)})
        self.assertEqual(service.returncode, 0, service.stderr)
        self.assertIn("packages/server/src/index.ts", service.stdout)
        self.assertNotIn("sbhub.py", service.stdout)

    def test_an_old_node_counts_as_missing(self):
        self.stub("node", "#!/bin/sh\nexit 1\n")  # what the version test answers on one older than 24
        self.stub("pnpm", "#!/bin/sh\nexit 0\n")
        r = self.install("--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("node 24 or later, with pnpm (not found)", r.stdout)
        self.assertIn("first install node 24 or later", r.stdout)

    def test_without_claude_it_still_ends_with_what_to_try(self):
        (self.stubs / "claude").unlink()
        r = self.install("--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("claude (not found)", r.stdout)
        self.assertIn("claude not found", r.stderr)
        self.assertIn("again, once Claude Code is installed", r.stdout)

    def assert_stops_naming(self, word):
        r = self.install("--yes")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("needs " + word, r.stderr)
        self.assertIn("nothing was changed", r.stderr)
        self.assertEqual(tree(self.home), {})

    def test_no_python3_stops_before_anything_changes(self):
        (self.stubs / "python3").unlink()
        self.assert_stops_naming("python3")

    def test_an_old_python3_stops_the_same_way(self):
        # exit 1 is what the version test answers on one older than 3.11
        self.stub("python3", '#!/bin/sh\n[ "$1" != --version ] || { echo "Python 3.9.6"; exit 0; }\nexit 1\n')
        self.assert_stops_naming("python3 3.11")

    def test_no_git_stops_before_anything_changes(self):
        (self.stubs / "git").unlink()
        self.assert_stops_naming("git")

    def test_a_second_run_leaves_the_same_links_and_files(self):
        # with a vault and a second Claude Code config, so their parts run twice too
        (self.home / "Documents" / "Second Brain" / ".obsidian").mkdir(parents=True)
        (self.home / ".claude-work" / "plugins").mkdir(parents=True)
        first = self.install("--yes")
        self.assertEqual(first.returncode, 0, first.stderr)
        before = tree(self.home)
        second = self.install("--yes")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(tree(self.home), before)


if __name__ == "__main__":
    unittest.main()
