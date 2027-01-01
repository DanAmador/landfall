"""The daily clearing of the caches agents' tools fill (hub_caches): a deleted folder's sem index and an npx tool nobody
runs go; whatever a folder, a process or a recent write still needs stays."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "sb" / "scripts"))
import hub_caches  # noqa: E402
import sbqueue  # noqa: E402
from sbhub import Hub, Supervisor  # noqa: E402

DAY = 86400


class FindSem(unittest.TestCase):
    def test_gnu_parallels_sem_is_not_taken_for_the_one_that_finds_code(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("sem-cli", "parallel"):
                Path(d, name).write_text("#!/bin/sh\n")
                Path(d, name).chmod(0o755)
            with mock.patch.dict(os.environ, PATH=d):
                self.assertIsNone(hub_caches.find_sem())
                Path(d, "sem").symlink_to("parallel")
                self.assertIsNone(hub_caches.find_sem())
                Path(d, "sem").unlink()
                Path(d, "sem").symlink_to("sem-cli")
                self.assertEqual(hub_caches.find_sem(), str(Path(d, "sem")))


class Caches(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sem, self.npx, self.now = self.root / "sem", self.root / "npx", time.time()
        self.lines = []

    def index(self, n, folder, age=2 * DAY):
        d = self.sem / "{:016x}".format(n)
        d.mkdir(parents=True)
        con = sqlite3.connect(d / "cache.db")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE cache_metadata (key TEXT, value TEXT)")
        if folder:
            con.execute("INSERT INTO cache_metadata VALUES ('repo_root', ?)", (str(folder),))
        con.commit()
        con.close()
        os.utime(d / "cache.db", (self.now - age,) * 2)
        return d

    def tool(self, n, age):
        d = self.npx / "{:016x}".format(n)
        d.mkdir(parents=True)
        (d / "package.json").write_text("{}")
        os.utime(d / "package.json", (self.now - 90 * DAY,) * 2)  # installed long ago
        os.utime(d, (self.now - age,) * 2)  # last run
        return d

    def clean(self, delete=True, commands=""):
        with mock.patch("hub_caches.running", return_value=commands):
            return hub_caches.clean(self.now, delete, self.lines.append, self.sem, self.npx)

    def test_only_a_deleted_folders_index_goes(self):
        gone, live = self.index(1, self.root / "deleted"), self.index(2, self.root)
        fresh, unplugged = self.index(3, self.root / "deleted", age=60), self.index(4, "/Volumes/no-such-disk/repo")
        self.clean()
        self.assertEqual([p.exists() for p in (gone, live, fresh, unplugged)], [False, True, True, True])

    def test_an_index_that_names_no_folder_waits_a_week(self):
        old, new = self.index(1, None, age=8 * DAY), self.index(2, None, age=6 * DAY)
        self.clean()
        self.assertEqual([old.exists(), new.exists()], [False, True])

    def test_an_index_that_cannot_be_read_stays(self):
        d = self.index(1, self.root / "deleted")
        with mock.patch("sqlite3.connect", side_effect=sqlite3.OperationalError("database is locked")):
            self.clean()
        self.assertTrue(d.exists())

    def test_a_listing_removes_nothing_and_does_not_make_an_index_look_new(self):
        d = self.index(1, self.root / "deleted")
        self.assertEqual(self.clean(delete=False), self.clean(delete=False))
        self.assertTrue(d.exists())
        self.assertIn("would remove 1 cache folders", self.lines[-1])

    def test_an_npx_tool_goes_when_unused_and_not_running(self):
        old, new, runs = self.tool(1, 15 * DAY), self.tool(2, 13 * DAY), self.tool(3, 15 * DAY)
        self.clean(commands="node /h/.npm/_npx/{}/node_modules/.bin/x".format(runs.name))
        self.assertEqual([p.exists() for p in (old, new, runs)], [False, True, True])

    def test_no_npx_tool_goes_when_processes_cannot_be_listed(self):
        old = self.tool(1, 15 * DAY)
        self.clean(commands=None)
        self.assertTrue(old.exists())

    def test_nothing_else_beside_them_is_touched(self):
        for d in (self.sem / "notes", self.npx / "notes"):
            d.mkdir(parents=True)
            os.utime(d, (0, 0))
        (self.sem / ("a" * 16)).symlink_to(self.root)
        self.clean()
        self.assertTrue((self.sem / "notes").is_dir() and (self.npx / "notes").is_dir() and self.root.is_dir())

    def test_the_hub_cleans_once_a_day_and_a_restart_does_not_repeat_it(self):
        clock = [self.now]
        with mock.patch("hub_caches.clean") as clean:
            for _ in range(2):  # the second is the hub started again
                sup = Supervisor(Hub(self.root / "home", now=lambda: clock[0], run=lambda: "[]"), port=4321)
                sup.tidy_on = sup.caches_on = True
                sup._tidy()
            self.assertEqual(clean.call_count, 1)
            self.assertTrue(clean.call_args.args[1])
            clock[0] += DAY + 1
            sup._tidy()
            self.assertEqual(clean.call_count, 2)

    def test_a_hub_that_is_not_served_never_cleans(self):
        """The tidy's own tests run the hub's tidy step: with no switch of its own the cleaning emptied real caches."""
        sup = Supervisor(Hub(self.root / "home", now=lambda: self.now, run=lambda: "[]"), port=4321)
        sup.tidy_on = True
        with mock.patch("hub_caches.clean") as clean:
            sup._tidy()
        clean.assert_not_called()

    def test_the_briefs_lookup_keeps_a_worktrees_index_in_its_git_folder(self):
        """It ran sem in the new worktree with the shared cache, so each run left an index there."""
        main, tree = self.root / "main", self.root / "tree"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["init", "-q", str(main)], check=True)
        subprocess.run(git + ["-C", str(main), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        subprocess.run(git + ["-C", str(main), "worktree", "add", "-q", "-b", "t", str(tree)], check=True)
        done = subprocess.CompletedProcess([], 0, json.dumps([]), "")
        with mock.patch("sbqueue.shutil.which", return_value="/no/such/bin/sem"), \
                mock.patch("sbqueue.subprocess.run", return_value=done) as run:
            sbqueue._where({"names": ["x"]}, str(tree), time.monotonic() + 60)
        self.assertEqual(run.call_args.kwargs["env"]["SEM_CACHE_DIR"], str(main / ".git/worktrees/tree/sem-cache"))


if __name__ == "__main__":
    unittest.main()
