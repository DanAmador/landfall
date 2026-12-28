"""The project file contract, real main commits, and queue admission."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from test_hub_runner import RunnerCase, git, make_repo
from helpers import go
import hub_cli
import hub_project
import hub_providers

DRAFT = """version = 1

[tool]
name    = "Unity"                    # the word on the page and in notes
lock    = "unity:sk4te"              # the lock tools/play already takes
reads   = ["Assets/", "Packages/", "ProjectSettings/"]  # a landing outside these needs no turn

[tool.run]                           # each runs in the project's folder
ready   = ".sb/unity/ready"          # may the hub use it now
busy    = ".sb/unity/in-use"         # is the owner working in it
before_git = ".sb/unity/close-scenes"
after_git  = ".sb/unity/open-scenes"
restart = ".sb/unity/restart"

[turn]                               # a ticket's turn in the tool after landing
minutes = 25
each    = 12                         # for each further ticket in a bundle
long    = 75

[texts]                              # added to what an agent is told
worker  = ".sb/unity/worker.md"
turn    = ".sb/unity/turn.md"
review  = ".sb/unity/review.md"

[elsewhere]                          # the same tool on another computer
shell   = "git-bash"
ready   = ".sb/unity/ready"
before_update = ".sb/unity/keep-scene"
after_update  = "tools/compile"
leave   = ["*.meta"]                 # new files the tool makes itself
stays_here = ["saved pictures", "saved physics numbers", "replays", "frame times"]
"""

EXPECTED = {
    "version": 1,
    "tool": {"name": "Unity", "lock": "unity:sk4te", "reads": ["Assets/", "Packages/", "ProjectSettings/"],
             "run": {"ready": ".sb/unity/ready", "busy": ".sb/unity/in-use", "before_git": ".sb/unity/close-scenes",
                     "after_git": ".sb/unity/open-scenes", "restart": ".sb/unity/restart"}},
    "turn": {"minutes": 25, "each": 12, "long": 75},
    "texts": {"worker": ".sb/unity/worker.md", "turn": ".sb/unity/turn.md", "review": ".sb/unity/review.md"},
    "elsewhere": {"shell": "git-bash", "ready": ".sb/unity/ready", "before_update": ".sb/unity/keep-scene",
                  "after_update": "tools/compile", "leave": ["*.meta"],
                  "stays_here": ["saved pictures", "saved physics numbers", "replays", "frame times"]},
}


def commit_file(repo, content):
    file = repo / hub_project.PROJECT_FILE
    file.parent.mkdir(exist_ok=True)
    file.write_text(content)
    git(repo, "add", hub_project.PROJECT_FILE)
    git(repo, "commit", "-qm", "project file")


class ProjectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        make_repo(self.repo)

    def test_draft_and_cli(self):
        self.assertIsNone(hub_project.load_project(self.repo))
        commit_file(self.repo, DRAFT)
        self.assertEqual(hub_project.load_project(self.repo), EXPECTED)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(hub_cli.main(["project", "check", str(self.repo)]), 0)
        self.assertEqual(json.loads(out.getvalue()), EXPECTED)

    def test_unknown_name_and_invalid_values(self):
        for source, line, reason in (
            ('version = 1\n[tool.run]\nraedy = "ready"\n', 3, 'unknown name tool.run.raedy'),
            ('version = true\n', 1, 'version must be 1'),
            ('version = 1\n[turn]\nminutes = -1\n', 3, 'positive integer'),
            ('version = 1\n[tool]\nreads = [true]\n', 3, 'array'),
            ('version = 1\n[tool.run]\nready = "../outside"\n', 3, 'inside the project'),
            ('version = 1\n[tool]\nname = @\n', 3, 'Invalid value'),
            ('version = 1\n"tool" = { "typo" = 1 }\n', 2, 'unknown name tool.typo'),
        ):
            with self.subTest(source=source):
                with self.assertRaises(hub_project.ProjectError) as caught:
                    hub_project.parse_project(self.repo, source)
                self.assertIn(f".sb/project.toml:{line}:", str(caught.exception))
                self.assertIn(reason, str(caught.exception))
        commit_file(self.repo, 'version = 1\nraedy = 2\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(hub_cli.main(["project", "check", str(self.repo)]), 1)
        self.assertIn(".sb/project.toml:2: unknown name raedy", err.getvalue())

    def test_ticket_file_only_counts_on_main(self):
        commit_file(self.repo, DRAFT)
        tree = self.root / "ticket"
        git(self.repo, "worktree", "add", "-qb", "ticket", str(tree))
        commit_file(tree, "version = 1\n[tool]\nname = 'New'\n")
        self.assertEqual(hub_project.load_project(tree), EXPECTED)
        self.assertEqual(hub_project.load_project(self.repo), EXPECTED)
        git(self.repo, "merge", "--ff-only", "ticket")
        self.assertEqual(hub_project.load_project(tree), {"version": 1, "tool": {"name": "New"}})
        (self.repo / hub_project.PROJECT_FILE).write_text("invalid")
        self.assertEqual(hub_project.load_project(self.repo)["tool"]["name"], "New")

    def test_trust_exit_codes_and_timeout(self):
        command = self.repo / "answer"
        home = self.root / "hub"
        command.write_text('#!/bin/sh\ntouch ran\nprintf "first\nlast\n"\nexit 75\n')
        command.chmod(0o755)
        self.assertEqual(hub_project.run_project_command(self.repo, "answer", home).status, "no")
        self.assertFalse((self.repo / "ran").exists())
        hub_providers.set_trusted(home, str(self.repo), True)
        self.assertEqual(hub_project.run_project_command(self.repo, "answer", home), ("not now", "last"))
        self.assertTrue((self.repo / "ran").exists())
        for code, status in ((0, "yes"), (1, "no")):
            command.write_text(f'#!/bin/sh\necho answer >&2\nexit {code}\n')
            self.assertEqual(hub_project.run_project_command(self.repo, "answer", home), (status, "answer"))
        command.write_text('#!/bin/sh\necho waiting\nsleep 30\n')
        self.assertEqual(hub_project.run_project_command(self.repo, "answer", home, timeout=0.1), ("not now", "waiting"))


class QueueProjectTest(RunnerCase):
    MAPS = (("repo/one", "repoA", ("A", "one/")), ("repo/two", "repoB", ("B", "two/")))

    def test_broken_project_waits_while_another_starts(self):
        bad = self.repos["repo/one"]
        commit_file(bad, "version = 1\n[tool]\nnmae = 'typo'\n")
        self.mode = "hang"
        self.tick_all()
        go(self.hub)
        self.until(lambda: bool(self.launched))
        self.assertEqual([x["key"] for x in self.launched], ["repo/two#2"])
        item = self.items()["repo/one#1"]
        self.assertEqual(item["state"], "queued")
        self.assertIn(".sb/project.toml:3: unknown name tool.nmae", item["note"])
        self.assertIn(".sb/project.toml:3: unknown name tool.nmae", item["waits"]["text"])
        commit_file(bad, "version = 1\n")
        self.hub.queue_agents(["main", "spare"], None)
        self.until(lambda: len(self.launched) == 2)
        self.assertEqual(self.launched[-1]["key"], "repo/one#1")


if __name__ == "__main__":
    unittest.main()
